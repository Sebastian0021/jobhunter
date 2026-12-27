"""Read-only IMAP .eml alert ingestor (ToS-compliant LinkedIn and email job alerts)."""

from __future__ import annotations

import contextlib
import email
import imaplib
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.header import decode_header
from email.message import Message
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, JobOffer

_JOB_LINK_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_LINKEDIN_JOB_ID_RE = re.compile(r"/jobs/view/(\d+)")
_IGNORED_LINK_TOKENS = (
    "unsubscribe",
    "help",
    "privacy",
    "settings",
    "preferences",
    "login",
    "signup",
    "logo",
)


def _decode_header_value(raw: str | None) -> str:
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _is_candidate_job_url(url: str) -> bool:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    lowered = url.lower()
    if any(token in lowered for token in _IGNORED_LINK_TOKENS):
        return False
    return any(
        token in lowered
        for token in (
            "/jobs/",
            "/job/",
            "/empleo",
            "/oferta",
            "/vacancy",
            "/vacante",
            "/positions/",
        )
    )


def _extract_links_from_html(html: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    results: list[tuple[str, str]] = []
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        if not _is_candidate_job_url(href):
            continue
        label = " ".join(anchor.get_text(" ", strip=True).split())
        results.append((label, href))
    return results


def _extract_links_from_text(text: str) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    for line in text.splitlines():
        for match in _JOB_LINK_RE.findall(line):
            url = match.rstrip(").,;")
            if _is_candidate_job_url(url):
                label = line.replace(match, "").strip(" -:|")
                results.append((label, url))
    return results


def _extract_body_parts(msg: Message) -> tuple[str, str]:
    plain_chunks: list[str] = []
    html_chunks: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/html":
                html_chunks.append(decoded)
            elif ctype == "text/plain":
                plain_chunks.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if isinstance(payload, bytes):
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_chunks.append(decoded)
            else:
                plain_chunks.append(decoded)
    return "\n".join(plain_chunks), "\n".join(html_chunks)


def parse_eml_message(raw_eml: bytes, source_id: str) -> list[JobOffer]:
    """Parse an RFC822 job-alert email (.eml) into normalized JobOffer objects."""
    msg = email.message_from_bytes(raw_eml)
    subject = _decode_header_value(msg.get("Subject"))
    sender = _decode_header_value(msg.get("From"))
    plain_body, html_body = _extract_body_parts(msg)

    candidates = _extract_links_from_html(html_body) if html_body else []
    if not candidates and plain_body:
        candidates = _extract_links_from_text(plain_body)

    description_fallback = (
        BeautifulSoup(html_body, "html.parser").get_text(" ", strip=True)
        if html_body
        else plain_body.strip()
    ) or subject

    offers: list[JobOffer] = []
    seen_urls: set[str] = set()
    for label, url in candidates:
        if url in seen_urls:
            continue
        seen_urls.add(url)

        title = label
        company = "Email Alert"
        if " - " in label:
            parts = [p.strip() for p in label.split(" - ", 1)]
            if parts[0]:
                title = parts[0]
            if len(parts) > 1 and parts[1]:
                company = parts[1]
        elif " at " in label:
            parts = [p.strip() for p in label.split(" at ", 1)]
            if parts[0]:
                title = parts[0]
            if len(parts) > 1 and parts[1]:
                company = parts[1]
        if not title:
            title = subject or "Job Alert"

        li_match = _LINKEDIN_JOB_ID_RE.search(url)
        external_id = f"linkedin-{li_match.group(1)}" if li_match else url

        offers.append(
            JobOffer(
                source_id=source_id,
                external_id=external_id,
                dedup_hash=compute_dedup_hash(source_id, title, company, url),
                title=title,
                company=company,
                url=url,
                description_raw=description_fallback[:4000],
                raw_payload={"subject": subject, "sender": sender, "url": url},
            )
        )
    return offers


class ImapEmlIngestor(BaseIngestor):
    """Read-only IMAP alert reader (never marks/modifies mailbox; zero web scraping)."""

    def __init__(
        self,
        config: IngestorConfig,
        env: EnvSettings,
        *,
        imap_factory: Callable[[str, int], Any] | None = None,
    ) -> None:
        super().__init__(config=config, env=env)
        self._imap_factory = imap_factory or imaplib.IMAP4_SSL

    def _matches_filters(self, raw_eml: bytes) -> bool:
        msg = email.message_from_bytes(raw_eml)
        sender = _decode_header_value(msg.get("From")).lower()
        subject = _decode_header_value(msg.get("Subject")).lower()

        allowed_senders = [
            str(s).strip().lower()
            for s in (self.config.params.get("allowed_senders") or [])
            if str(s).strip()
        ]
        if allowed_senders and not any(allowed in sender for allowed in allowed_senders):
            return False

        subject_keywords = [
            str(k).strip().lower()
            for k in (self.config.params.get("subject_keywords") or [])
            if str(k).strip()
        ]
        return not (subject_keywords and not any(kw in subject for kw in subject_keywords))

    def fetch(self) -> list[JobOffer]:
        host = self.env.imap_host.strip()
        user = self.env.imap_user.strip()
        password = self.env.imap_password.strip()
        if not (host and user and password):
            return []

        lookback_hours = int(self.config.params.get("lookback_hours", 48))
        since_date = (datetime.now(UTC) - timedelta(hours=lookback_hours)).strftime("%d-%b-%Y")

        client = self._imap_factory(host, self.env.imap_port)
        offers: list[JobOffer] = []
        try:
            client.login(user, password)
            client.select(self.env.imap_folder, readonly=True)
            status, data = client.search(None, f'(SINCE "{since_date}")')
            if status != "OK" or not data or not data[0]:
                return []

            for msg_id in data[0].split():
                fetch_status, msg_data = client.fetch(msg_id, "(RFC822)")
                if fetch_status != "OK" or not msg_data:
                    continue
                for item in msg_data:
                    if isinstance(item, tuple) and isinstance(item[1], bytes):
                        raw_eml = item[1]
                        if self._matches_filters(raw_eml):
                            offers.extend(parse_eml_message(raw_eml, self.ingestor_id))
        finally:
            with contextlib.suppress(Exception):
                client.logout()
        return offers
