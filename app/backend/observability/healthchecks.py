"""Non-blocking Healthchecks.io ping client that never exposes the secret ping URL."""

from __future__ import annotations

import logging
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

_MAX_BODY_CHARS = 500


def _normalize_ping_url(raw_url: str | None) -> str | None:
    if not raw_url:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return cleaned.rstrip("/")


class HealthchecksClient:
    """Dead-man's switch HTTP client (/start, success, /fail) with secret-free logging."""

    def __init__(
        self,
        ping_url: str | None,
        *,
        timeout_seconds: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = _normalize_ping_url(ping_url)
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return self._base_url is not None

    def _send(self, suffix: str, *, method: str = "GET", body: str | None = None) -> bool:
        if self._base_url is None:
            return False

        target_url = f"{self._base_url}{suffix}" if suffix else self._base_url
        stage = suffix.lstrip("/") or "success"
        payload = body.strip()[:_MAX_BODY_CHARS] if body else None
        effective_method = "POST" if payload is not None else method

        try:
            with httpx.Client(
                timeout=self._timeout_seconds,
                transport=self._transport,
                follow_redirects=True,
            ) as client:
                if effective_method == "POST":
                    response = client.post(
                        target_url,
                        content=(payload or "").encode("utf-8"),
                        headers={"Content-Type": "text/plain; charset=utf-8"},
                    )
                else:
                    response = client.get(target_url)
            if response.is_success:
                return True
            logger.warning(
                "Healthchecks.io ping (%s) returned HTTP %d.",
                stage,
                response.status_code,
            )
            return False
        except (httpx.HTTPError, OSError) as exc:
            # Never log `exc` message verbatim because httpx errors may include the secret URL.
            logger.warning(
                "Healthchecks.io ping (%s) failed with %s.",
                stage,
                type(exc).__name__,
            )
            return False

    def ping_start(self) -> bool:
        """Signal that a scheduled job started."""
        return self._send("/start", method="GET")

    def ping_success(self, summary: str | None = None) -> bool:
        """Signal that a scheduled job succeeded."""
        return self._send("", method="GET", body=summary)

    def ping_fail(self, reason: str | None = None) -> bool:
        """Signal that a scheduled job failed."""
        return self._send("/fail", method="POST", body=reason or "failed")
