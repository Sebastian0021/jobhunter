"""Offline RenderCV v2 + Typst PDF runner with fail-closed QA gate and CLI-only PII injection."""

from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse

import yaml
from pydantic import ValidationError
from rendercv.schema.models.cv.custom_connection import CustomConnection
from rendercv.schema.models.cv.cv import Cv
from rendercv.schema.models.cv.social_network import SocialNetwork, available_social_networks
from rendercv.schema.models.design.built_in_design import available_themes
from rendercv.schema.models.locale.locale import available_locales

from app.backend.cv_engine.qa_cv_gate import (
    HARD_BLOCK_VIOLATION_CODES,
    CvHallucinationError,
    QaViolation,
    assert_tailored_cv_valid,
    load_draft_facts_and_track,
    validate_tailored_cv,
)
from app.backend.llm.hermes_client import (
    HermesClient,
    _mock_tailor_cv,
    filter_facts_for_track,
    row_to_job_offer,
)
from app.shared.config import (
    EnvSettings,
    PiiSettings,
    RuntimeBundle,
    load_pii_for_user,
    load_user_contact,
)
from app.shared.contracts import (
    ApplicationStatus,
    CvLanguageOption,
    JobOffer,
    MasterFacts,
    SocialNetworkEntry,
    TailoredCertificationItem,
    TailoredCvDraft,
    TrackProfile,
    UserContactProfile,
)
from app.shared.db import init_db, write_transaction

_ISO_TO_RENDERCV_LOCALE: dict[str, str] = {
    "ar": "arabic",
    "da": "danish",
    "de": "german",
    "en": "english",
    "es": "spanish",
    "fa": "persian",
    "fr": "french",
    "he": "hebrew",
    "hi": "hindi",
    "hu": "hungarian",
    "id": "indonesian",
    "it": "italian",
    "ja": "japanese",
    "ko": "korean",
    "nb": "norwegian_bokmål",
    "nl": "dutch",
    "nn": "norwegian_nynorsk",
    "no": "norwegian_bokmål",
    "pt": "portuguese",
    "ru": "russian",
    "tr": "turkish",
    "vi": "vietnamese",
    "zh": "mandarin_chinese",
}
_VALID_LOCALES = frozenset(available_locales)
_VALID_THEMES = frozenset(available_themes)
_SOCIAL_NETWORK_CANONICAL: dict[str, str] = {
    name.lower(): name for name in available_social_networks
}
_SOCIAL_NETWORK_CANONICAL.update(
    {
        "twitter": "X",
        "x (twitter)": "X",
        "stack overflow": "StackOverflow",
        "google scholar": "Google Scholar",
        "leet code": "Leetcode",
        "research gate": "ResearchGate",
    }
)
_PRESERVED_ADVANCED_STATUSES = frozenset(
    {
        ApplicationStatus.APPLIED.value,
        ApplicationStatus.REPLIED.value,
        ApplicationStatus.INTERVIEW.value,
        ApplicationStatus.OFFER.value,
        ApplicationStatus.REJECTED.value,
        ApplicationStatus.ARCHIVED.value,
    }
)
_PDF_PAGES_DICT_RE = re.compile(
    rb"<<(?:(?!<<|>>).)*?/Type\s*/Pages\b(?:(?!<<|>>).)*?>>",
    re.DOTALL,
)
_PDF_COUNT_RE = re.compile(rb"/Count\s+(\d+)")
_PDF_PAGE_OBJ_RE = re.compile(rb"/Type\s*/Page(?![A-Za-z0-9_])")

_SPANISH_SECTION_TITLES: dict[str, str] = {
    "summary": "Perfil",
    "experience": "Experiencia",
    "projects": "Proyectos",
    "education": "Educación",
    "skills": "Habilidades",
    "certifications": "Certificaciones",
    "languages": "Idiomas",
}

_DEFAULT_THEME = "engineeringresumes"
_DEGREE_COLUMN_THEMES = frozenset({"classic", "harvard"})
_MAX_DEGREE_COLUMN_CHARS = 6

# Gentle compaction preset: preserves readable typography (>= 9.5pt) and clean margins (>= 0.5in).
# We intentionally never crush body text down to 8pt; if a CV still spans 2+ pages after a gentle
# fit, keeping clean multi-page pagination is strictly preferable to breaking layout readability.
_GENTLE_COMPACT_PRESET: dict[str, Any] = {
    "page": {
        "top_margin": "0.5in",
        "bottom_margin": "0.5in",
        "left_margin": "0.55in",
        "right_margin": "0.55in",
        "show_footer": False,
        "show_top_note": False,
    },
    "typography": {
        "line_spacing": "0.55em",
        "font_size": {
            "body": "9.5pt",
            "name": "24pt",
            "headline": "9.5pt",
            "connections": "9pt",
            "section_titles": "1.25em",
        },
    },
    "header": {
        "space_below_name": "0.35cm",
        "space_below_headline": "0.2cm",
        "space_below_connections": "0.35cm",
    },
    "section_titles": {
        "space_above": "0.35cm",
        "space_below": "0.2cm",
    },
    "sections": {
        "space_between_regular_entries": "0.75em",
        "space_between_text_based_entries": "0.2em",
        "show_time_spans_in": [],
    },
}


class RenderCvExecutionError(RuntimeError):
    """Raised when RenderCV locale/theme config is invalid or offline Typst compile fails."""


@dataclass(frozen=True)
class RenderedCvArtifact:
    track_id: str
    pdf_path: Path
    form_answers: dict[str, str]
    evidence_ids_used: list[str]
    page_count: int = 1
    qa_warnings: list[QaViolation] = field(default_factory=list)


@dataclass(frozen=True)
class PreparedCvBundle:
    track_id: str
    pdf_path: Path
    form_answers: dict[str, str]
    evidence_ids_used: list[str]
    page_count: int = 1
    variants: dict[str, RenderedCvArtifact] = field(default_factory=dict)
    qa_warnings: list[QaViolation] = field(default_factory=list)

    @property
    def page_counts(self) -> dict[str, int]:
        return {lang: art.page_count for lang, art in self.variants.items()}

    @property
    def cv_variants(self) -> dict[str, str]:
        return {lang: str(art.pdf_path) for lang, art in self.variants.items()}


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def count_pdf_pages(pdf_path: Path) -> int:
    """Count pages of a generated PDF file without heavyweight external PDF dependencies."""
    if not pdf_path.is_file():
        msg = f"PDF file not found for page counting: {pdf_path}"
        raise RenderCvExecutionError(msg)
    data = pdf_path.read_bytes()
    if data[:5] != b"%PDF-":
        msg = f"Invalid PDF header in {pdf_path}"
        raise RenderCvExecutionError(msg)

    pages_counts: list[int] = []
    for block in _PDF_PAGES_DICT_RE.findall(data):
        match = _PDF_COUNT_RE.search(block)
        if match:
            pages_counts.append(int(match.group(1)))
    if pages_counts:
        return max(pages_counts)

    direct_pages = len(_PDF_PAGE_OBJ_RE.findall(data))
    return direct_pages if direct_pages > 0 else 1


def normalize_rendercv_locale(raw_locale: str) -> str | None:
    """Normalize an optional ISO-639 / BCP-47 / RenderCV language code (None when blank)."""
    cleaned = raw_locale.strip().lower()
    if not cleaned:
        return None
    if cleaned in _VALID_LOCALES:
        return cleaned
    primary = cleaned.replace("_", "-").split("-", 1)[0]
    mapped = _ISO_TO_RENDERCV_LOCALE.get(primary)
    if mapped and mapped in _VALID_LOCALES:
        return mapped
    msg = (
        f"Unsupported RenderCV locale {raw_locale!r}. "
        f"Supported codes: {sorted(_ISO_TO_RENDERCV_LOCALE)} or {sorted(_VALID_LOCALES)}."
    )
    raise RenderCvExecutionError(msg)


def resolve_rendercv_theme(raw_theme: str) -> str:
    """Validate and return a built-in RenderCV v2 theme name."""
    cleaned = raw_theme.strip().lower() or _DEFAULT_THEME
    if cleaned not in _VALID_THEMES:
        msg = f"Unsupported RenderCV theme {raw_theme!r}. Supported: {sorted(_VALID_THEMES)}."
        raise RenderCvExecutionError(msg)
    return cleaned


def _fold_accents_lower(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).strip().lower()


def _format_education_entry(edu: Any) -> dict[str, Any]:
    """Build a RenderCV EducationEntry dict without repeating degree/area or breaking columns."""
    clean_degree = edu.degree.strip()
    clean_area = edu.area.strip()
    e_entry: dict[str, Any] = {"institution": edu.institution}

    if not clean_area:
        e_entry["area"] = clean_degree
    else:
        norm_deg = _fold_accents_lower(clean_degree)
        norm_area = _fold_accents_lower(clean_area)
        if not norm_deg or norm_deg == norm_area or norm_deg in norm_area:
            e_entry["area"] = clean_area
        elif norm_area in norm_deg:
            e_entry["area"] = clean_degree
        else:
            e_entry["degree"] = clean_degree
            e_entry["area"] = clean_area

    if edu.start_date.strip():
        e_entry["start_date"] = edu.start_date.strip()
    if edu.end_date.strip():
        e_entry["end_date"] = edu.end_date.strip()
    return e_entry


def _format_certification_bullet(item: TailoredCertificationItem) -> str:
    clean_name = item.name.strip()
    clean_url = item.url.strip()
    title_part = f"[{clean_name}]({clean_url})" if clean_url else clean_name
    parts = [title_part]
    if item.issuer.strip():
        parts.append(f"— {item.issuer.strip()}")
    if item.date.strip():
        parts.append(f"({item.date.strip()})")
    return " ".join(parts)


def _extract_social_username(canonical_network: str, raw_value: str) -> str:
    cleaned = raw_value.strip()
    if not cleaned:
        return ""
    if "://" in cleaned or cleaned.lower().startswith("www."):
        parsed = urlparse(cleaned if "://" in cleaned else f"https://{cleaned}")
        if canonical_network == "Google Scholar":
            user_param = parse_qs(parsed.query).get("user", [])
            if user_param:
                return user_param[0].strip()
        if canonical_network == "Mastodon" and parsed.netloc:
            path_user = parsed.path.strip("/").lstrip("@")
            if path_user:
                return f"@{path_user}@{parsed.netloc}"
        path = parsed.path.strip("/")
        if canonical_network == "StackOverflow":
            if path.lower().startswith("users/"):
                return path[6:].strip("/")
            return path
        if canonical_network == "LinkedIn":
            for prefix in ("in/", "pub/"):
                if path.lower().startswith(prefix):
                    return path[len(prefix) :].strip("/")
            return path
        for prefix in ("u/", "user/", "users/", "profile/", "name/"):
            if path.lower().startswith(prefix):
                path = path[len(prefix) :].strip("/")
                break
        cleaned = path

    if canonical_network != "Mastodon":
        cleaned = cleaned.lstrip("@")
    return cleaned.strip("/")


def _normalize_custom_connection(network: str, raw_value: str) -> dict[str, Any] | None:
    label = network.strip()
    value = raw_value.strip()
    if not label or not value:
        return None
    candidate_url: str | None = None
    if value.startswith(("http://", "https://")):
        candidate_url = value
    elif "." in value and " " not in value:
        candidate_url = f"https://{value}"

    if candidate_url is not None:
        try:
            validated = CustomConnection.model_validate(
                {
                    "fontawesome_icon": "globe",
                    "placeholder": label,
                    "url": candidate_url,
                }
            )
            return {
                "fontawesome_icon": validated.fontawesome_icon,
                "placeholder": validated.placeholder,
                "url": str(validated.url).rstrip("/")
                if candidate_url.endswith("/") is False
                else str(validated.url),
            }
        except ValidationError:
            pass

    fallback = CustomConnection.model_validate(
        {
            "fontawesome_icon": "globe",
            "placeholder": f"{label}: {value}",
            "url": None,
        }
    )
    return {
        "fontawesome_icon": fallback.fontawesome_icon,
        "placeholder": fallback.placeholder,
        "url": None,
    }


def _build_contact_connections(
    entries: list[SocialNetworkEntry],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    valid_socials: list[dict[str, str]] = []
    custom_connections: list[dict[str, Any]] = []
    for entry in entries:
        net_key = entry.network.strip().lower()
        canonical = _SOCIAL_NETWORK_CANONICAL.get(net_key)
        if canonical is not None:
            username = _extract_social_username(canonical, entry.url_or_handle)
            try:
                validated = SocialNetwork.model_validate(
                    {"network": canonical, "username": username}
                )
                valid_socials.append({"network": validated.network, "username": validated.username})
                continue
            except ValidationError:
                pass
        custom = _normalize_custom_connection(entry.network, entry.url_or_handle)
        if custom is not None:
            custom_connections.append(custom)
    return valid_socials, custom_connections


def _collect_draft_evidence_ids(draft: TailoredCvDraft) -> list[str]:
    ids: list[str] = []
    ids.extend(item.evidence_id for item in draft.summary)
    for exp in draft.experience:
        ids.append(exp.evidence_id)
        ids.extend(hl.evidence_id for hl in exp.highlights)
    for proj in draft.projects:
        ids.append(proj.evidence_id)
        ids.extend(hl.evidence_id for hl in proj.highlights)
    ids.extend(item.evidence_id for item in draft.education)
    ids.extend(item.evidence_id for item in draft.skills)
    ids.extend(item.evidence_id for item in draft.certifications)
    ids.extend(item.evidence_id for item in draft.languages)
    return ids


def _section_title(canonical_key: str, resolved_locale: str | None) -> str:
    if resolved_locale == "spanish":
        return _SPANISH_SECTION_TITLES.get(canonical_key, canonical_key)
    return canonical_key


def _make_text_custom_connection(fontawesome_icon: str, placeholder: str) -> dict[str, Any]:
    validated = CustomConnection.model_validate(
        {
            "fontawesome_icon": fontawesome_icon,
            "placeholder": placeholder,
            "url": None,
        }
    )
    return {
        "fontawesome_icon": validated.fontawesome_icon,
        "placeholder": validated.placeholder,
        "url": None,
    }


def _prepare_safe_rendercv_pii(pii: PiiSettings) -> tuple[list[str], list[dict[str, Any]]]:
    """Validate/normalize PII against RenderCV Cv; degrade invalid fields to CustomConnection."""
    cli_args: list[str] = []
    fallback_connections: list[dict[str, Any]] = []

    if pii.candidate_full_name.strip():
        cli_args.extend(["--cv.name", pii.candidate_full_name.strip()])
    if pii.candidate_location.strip():
        cli_args.extend(["--cv.location", pii.candidate_location.strip()])

    email = pii.candidate_email.strip()
    if email:
        try:
            Cv.model_validate({"name": "Candidate", "email": email})
            cli_args.extend(["--cv.email", email])
        except ValidationError:
            fallback_connections.append(_make_text_custom_connection("envelope", email))

    phone = pii.candidate_phone.strip()
    if phone:
        try:
            Cv.model_validate({"name": "Candidate", "phone": phone})
            cli_args.extend(["--cv.phone", phone])
        except ValidationError:
            fallback_connections.append(_make_text_custom_connection("phone", phone))

    website = pii.candidate_website.strip()
    if website:
        candidate_url: str | None = None
        if website.startswith(("http://", "https://")):
            candidate_url = website
        elif "." in website and " " not in website:
            candidate_url = f"https://{website}"

        validated_website: str | None = None
        if candidate_url is not None:
            try:
                Cv.model_validate({"name": "Candidate", "website": candidate_url})
                validated_website = candidate_url
            except ValidationError:
                validated_website = None

        if validated_website is not None:
            cli_args.extend(["--cv.website", validated_website])
        else:
            fallback_connections.append(_make_text_custom_connection("globe", website))

    return cli_args, fallback_connections


def _hydrate_draft_urls_from_facts(
    draft: TailoredCvDraft,
    master_facts: MasterFacts | None,
) -> TailoredCvDraft:
    """Deterministically fill blank certification/project URLs from master_facts by evidence_id."""
    if master_facts is None:
        return draft
    cert_urls = {c.evidence_id: c.url.strip() for c in master_facts.certifications if c.url.strip()}
    proj_urls = {p.evidence_id: p.url.strip() for p in master_facts.projects if p.url.strip()}

    changed = False
    hydrated_certs = []
    for cert in draft.certifications:
        if not cert.url.strip() and cert.evidence_id in cert_urls:
            hydrated_certs.append(cert.model_copy(update={"url": cert_urls[cert.evidence_id]}))
            changed = True
        else:
            hydrated_certs.append(cert)

    hydrated_projs = []
    for proj in draft.projects:
        if not proj.url.strip() and proj.evidence_id in proj_urls:
            hydrated_projs.append(proj.model_copy(update={"url": proj_urls[proj.evidence_id]}))
            changed = True
        else:
            hydrated_projs.append(proj)

    if not changed:
        return draft
    return draft.model_copy(update={"certifications": hydrated_certs, "projects": hydrated_projs})


def build_rendercv_yaml_dict(
    draft: TailoredCvDraft,
    track: TrackProfile,
    *,
    master_facts: MasterFacts | None = None,
    default_locale: str = "",
    target_language: Literal["es", "en"] | None = None,
    contact: UserContactProfile | None = None,
    extra_custom_connections: list[dict[str, Any]] | None = None,
    compact_level: int = 0,
) -> dict[str, Any]:
    """Build a RenderCV v2 YAML mapping from a validated TailoredCvDraft."""
    draft = _hydrate_draft_urls_from_facts(draft, master_facts)
    resolved_locale = normalize_rendercv_locale(
        target_language or track.cv_settings.locale or default_locale
    )
    sections: dict[str, Any] = {}

    if draft.summary:
        sections[_section_title("summary", resolved_locale)] = [
            claim.text for claim in draft.summary
        ]

    if draft.experience:
        exp_entries: list[dict[str, Any]] = []
        for exp in draft.experience:
            entry: dict[str, Any] = {
                "company": exp.organization,
                "position": exp.role,
                "start_date": exp.start_date,
                "end_date": exp.end_date,
            }
            if exp.location.strip():
                entry["location"] = exp.location.strip()
            if exp.highlights:
                entry["highlights"] = [hl.text for hl in exp.highlights]
            exp_entries.append(entry)
        sections[_section_title("experience", resolved_locale)] = exp_entries

    if draft.projects:
        proj_entries: list[dict[str, Any]] = []
        for proj in draft.projects:
            clean_name = proj.name.strip()
            clean_url = proj.url.strip()
            p_entry: dict[str, Any] = {
                "name": f"[{clean_name}]({clean_url})" if clean_url else clean_name
            }
            if proj.summary.strip():
                p_entry["summary"] = proj.summary.strip()
            if proj.highlights:
                p_entry["highlights"] = [hl.text for hl in proj.highlights]
            proj_entries.append(p_entry)
        sections[_section_title("projects", resolved_locale)] = proj_entries

    edu_entries: list[dict[str, Any]] = []
    if draft.education:
        edu_entries = [_format_education_entry(edu) for edu in draft.education]
        sections[_section_title("education", resolved_locale)] = edu_entries

    skill_lines = [
        {"label": grp.category, "details": ", ".join(grp.items)}
        for grp in draft.skills
        if grp.items
    ]
    if skill_lines:
        sections[_section_title("skills", resolved_locale)] = skill_lines

    if draft.certifications:
        sections[_section_title("certifications", resolved_locale)] = [
            {"bullet": _format_certification_bullet(cert)} for cert in draft.certifications
        ]

    if draft.languages:
        sections[_section_title("languages", resolved_locale)] = [
            {"label": lang.language, "details": lang.proficiency.strip() or "—"}
            for lang in draft.languages
        ]

    cv_block: dict[str, Any] = {
        "name": "Candidate",
        "sections": sections,
    }
    if draft.headline.strip():
        cv_block["headline"] = draft.headline.strip()

    all_custom_connections: list[dict[str, Any]] = list(extra_custom_connections or [])
    if contact is not None and contact.social_networks:
        valid_socials, custom_connections = _build_contact_connections(contact.social_networks)
        if valid_socials:
            cv_block["social_networks"] = valid_socials
        all_custom_connections.extend(custom_connections)
    if all_custom_connections:
        cv_block["custom_connections"] = all_custom_connections

    resolved_theme = resolve_rendercv_theme(track.cv_settings.theme)
    design_block: dict[str, Any] = {
        "theme": resolved_theme,
        "header": {"connections": {"phone_number_format": "international"}},
        "links": {"underline": bool(track.cv_settings.underline_links)},
        "page": {
            "show_footer": False,
            "show_top_note": False,
        },
        "sections": {
            "show_time_spans_in": [],
        },
    }
    if resolved_theme in _DEGREE_COLUMN_THEMES and (
        not edu_entries
        or any(
            not str(entry.get("degree", "")).strip()
            or len(str(entry.get("degree", "")).strip()) > _MAX_DEGREE_COLUMN_CHARS
            for entry in edu_entries
        )
    ):
        design_block["templates"] = {
            "education_entry": {
                "degree_column": None,
                "main_column": "**INSTITUTION**, DEGREE_WITH_AREA -- LOCATION\nSUMMARY\nHIGHLIGHTS",
            }
        }
    if compact_level > 0:
        for key, value in _GENTLE_COMPACT_PRESET.items():
            existing = design_block.get(key)
            if isinstance(existing, dict) and isinstance(value, dict):
                design_block[key] = {**existing, **value}
            else:
                design_block[key] = dict(value) if isinstance(value, dict) else value

    payload: dict[str, Any] = {
        "cv": cv_block,
        "design": design_block,
    }
    if resolved_locale is not None:
        payload["locale"] = {"language": resolved_locale}
    return payload


def _resolve_rendercv_binary() -> str:
    venv_candidate = Path(sys.prefix) / "bin" / "rendercv"
    if venv_candidate.is_file():
        return str(venv_candidate)
    return "rendercv"


def _build_rendercv_env() -> dict[str, str]:
    env = dict(os.environ)
    isolated_typst_cache = Path(sys.prefix) / "share" / "typst-cache"
    if (isolated_typst_cache / "typst" / "packages").is_dir():
        env["XDG_CACHE_HOME"] = str(isolated_typst_cache)
    return env


def _resolve_pii_and_contact(
    pii: PiiSettings | None,
    contact: UserContactProfile | None,
) -> tuple[PiiSettings, UserContactProfile | None]:
    if contact is not None:
        if pii is None:
            resolved_pii = PiiSettings(
                _env_file=None,
                candidate_full_name=contact.full_name,
                candidate_email=contact.email,
                candidate_phone=contact.phone,
                candidate_location=contact.location,
                candidate_website=contact.website,
                social_networks=[
                    (entry.network, entry.url_or_handle) for entry in contact.social_networks
                ],
            )
            return resolved_pii, contact
        return pii, contact

    resolved_pii = pii if pii is not None else PiiSettings()
    if resolved_pii.social_networks:
        derived_contact = UserContactProfile(
            social_networks=[
                SocialNetworkEntry(network=net, url_or_handle=val)
                for net, val in resolved_pii.social_networks
                if net.strip() and val.strip()
            ]
        )
        return resolved_pii, derived_contact
    return resolved_pii, None


def _write_bytes_atomic(target_path: Path, data: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=target_path.parent,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _run_rendercv_compile(
    serialized_yaml: str,
    cli_pii_args: list[str],
    timeout_seconds: int,
) -> tuple[int, bytes]:
    with tempfile.TemporaryDirectory(prefix="jobhunter-rcv-") as temp_dir:
        td_path = Path(temp_dir)
        input_yaml_path = td_path / "cv_input.yaml"
        temp_pdf_path = td_path / "compiled.pdf"
        temp_typst_path = td_path / "work.typ"
        input_yaml_path.write_text(serialized_yaml, encoding="utf-8")

        argv = [
            _resolve_rendercv_binary(),
            "render",
            str(input_yaml_path),
            "--pdf-path",
            str(temp_pdf_path),
            "--typst-path",
            str(temp_typst_path),
            "--dont-generate-markdown",
            "--dont-generate-html",
            "--dont-generate-png",
            "--quiet",
            *cli_pii_args,
        ]
        completed = subprocess.run(
            argv,
            cwd=td_path,
            env=_build_rendercv_env(),
            timeout=timeout_seconds,
            capture_output=True,
            text=True,
            check=False,
        )

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[:500]
            msg = f"RenderCV failed with exit code {completed.returncode}: {detail}"
            raise RenderCvExecutionError(msg)

        if not temp_pdf_path.is_file():
            msg = f"RenderCV completed without producing a valid PDF at {temp_pdf_path}"
            raise RenderCvExecutionError(msg)
        pdf_bytes = temp_pdf_path.read_bytes()
        if pdf_bytes[:5] != b"%PDF-":
            msg = f"RenderCV produced an invalid PDF header at {temp_pdf_path}"
            raise RenderCvExecutionError(msg)
        page_count = count_pdf_pages(temp_pdf_path)

    return page_count, pdf_bytes


def render_validated_cv_pdf(
    draft: TailoredCvDraft,
    *,
    master_facts: MasterFacts,
    track: TrackProfile,
    output_pdf_path: Path,
    pii: PiiSettings | None = None,
    contact: UserContactProfile | None = None,
    default_locale: str = "",
    target_language: Literal["es", "en"] | None = None,
    allow_translation: bool = False,
    strict_qa: bool = True,
    yaml_audit_path: Path | None = None,
    timeout_seconds: int = 120,
) -> RenderedCvArtifact:
    """Enforce qa_cv_gate (strict fail-closed or non-blocking warnings), then render PDF offline."""
    qa_warnings: list[QaViolation] = []
    if strict_qa:
        # Mandatory fail-closed gate: raises CvHallucinationError BEFORE touching disk or RenderCV
        assert_tailored_cv_valid(
            draft,
            master_facts,
            track,
            allow_translation=allow_translation,
        )
    else:
        report = validate_tailored_cv(
            draft,
            master_facts,
            track,
            allow_translation=allow_translation,
        )
        hard_blocks = [v for v in report.violations if v.code in HARD_BLOCK_VIOLATION_CODES]
        if hard_blocks:
            raise CvHallucinationError(hard_blocks)
        qa_warnings = [v for v in report.violations if v.code not in HARD_BLOCK_VIOLATION_CODES]

    resolved_pii, effective_contact = _resolve_pii_and_contact(pii, contact)
    cli_pii_args, fallback_custom_connections = _prepare_safe_rendercv_pii(resolved_pii)
    resolved_pdf = output_pdf_path.resolve()

    final_compact_level = 0
    page_count = 1
    final_pdf_bytes = b""
    for compact_level in (0, 1):
        final_compact_level = compact_level
        yaml_dict = build_rendercv_yaml_dict(
            draft,
            track,
            master_facts=master_facts,
            default_locale=default_locale,
            target_language=target_language,
            contact=effective_contact,
            extra_custom_connections=fallback_custom_connections,
            compact_level=compact_level,
        )
        serialized_yaml = yaml.safe_dump(yaml_dict, sort_keys=False, allow_unicode=True)
        page_count, final_pdf_bytes = _run_rendercv_compile(
            serialized_yaml,
            cli_pii_args,
            timeout_seconds,
        )
        if page_count <= track.cv_settings.max_pages:
            break

    _write_bytes_atomic(resolved_pdf, final_pdf_bytes)

    if yaml_audit_path is not None:
        # Audit YAML written to disk stays 100% free of candidate PII
        audit_dict = build_rendercv_yaml_dict(
            draft,
            track,
            master_facts=master_facts,
            default_locale=default_locale,
            target_language=target_language,
            contact=None,
            extra_custom_connections=None,
            compact_level=final_compact_level,
        )
        yaml_audit_path.parent.mkdir(parents=True, exist_ok=True)
        yaml_audit_path.write_text(
            yaml.safe_dump(audit_dict, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )

    return RenderedCvArtifact(
        track_id=track.track_id,
        pdf_path=output_pdf_path,
        form_answers=dict(draft.form_answers),
        evidence_ids_used=_collect_draft_evidence_ids(draft),
        page_count=page_count,
        qa_warnings=qa_warnings,
    )


def render_template_preview_pdf(
    bundle: RuntimeBundle,
    *,
    track_id: str,
    output_pdf_path: Path,
    language: Literal["es", "en"] = "es",
    contact: UserContactProfile | None = None,
) -> RenderedCvArtifact:
    """Compile a $0 offline template preview PDF using master_facts + contact without AI."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    scoped_facts = filter_facts_for_track(bundle.master_facts, track)
    preview_offer = JobOffer(
        source_id="preview",
        external_id=f"preview-{track.track_id}",
        dedup_hash=f"preview-{track.track_id}",
        title=track.target_roles[0] if track.target_roles else track.display_name or track.track_id,
        company="Preview",
        url="https://example.invalid/preview",
        description_raw=track.purpose or track.display_name or track.track_id,
    )
    draft = _mock_tailor_cv(
        preview_offer,
        track,
        scoped_facts,
        target_language=language,
    )
    resolved_contact = (
        contact if contact is not None else load_user_contact(bundle.env, bundle.user.user_id)
    )
    return render_validated_cv_pdf(
        draft,
        master_facts=bundle.master_facts,
        track=track,
        output_pdf_path=output_pdf_path,
        contact=resolved_contact,
        default_locale=bundle.config.app.default_locale,
        target_language=language,
        allow_translation=False,
    )


def _infer_source_language(track: TrackProfile, default_locale: str = "") -> Literal["es", "en"]:
    resolved = normalize_rendercv_locale(track.cv_settings.locale or default_locale)
    return "en" if resolved == "english" else "es"


def _invoke_tailor_cv(
    client: HermesClient,
    offer: JobOffer,
    track: TrackProfile,
    master_facts: MasterFacts,
    *,
    target_language: Literal["es", "en"],
) -> TailoredCvDraft:
    sig = inspect.signature(client.tailor_cv)
    accepts_lang = "target_language" in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_lang:
        return client.tailor_cv(offer, track, master_facts, target_language=target_language)
    return client.tailor_cv(offer, track, master_facts)


def prepare_tailored_cv_for_job(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
    language: CvLanguageOption | None = None,
    pii: PiiSettings | None = None,
    contact: UserContactProfile | None = None,
    client: HermesClient | None = None,
    output_dir: Path | None = None,
    allow_translation: bool | None = None,
    strict_qa: bool = False,
) -> PreparedCvBundle:
    """Tailor CV via Hermes (outside DB tx), pass QA gate, render ES/EN PDFs, save state."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    source_lang = _infer_source_language(track, bundle.config.app.default_locale)
    target_languages: list[Literal["es", "en"]]
    if language is None:
        target_languages = [source_lang]
    elif language == "both":
        target_languages = ["es", "en"]
    else:
        target_languages = [language]

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        row = conn.execute(
            """
            SELECT source_id, external_id, dedup_hash, title, company, url,
                   location, work_mode, salary_min, salary_max, currency, description_raw
            FROM jobs
            WHERE id = ?;
            """,
            (job_id,),
        ).fetchone()
        if row is None:
            msg = f"Job id {job_id} not found in SQLite"
            raise KeyError(msg)
        offer = row_to_job_offer(row)

        user_id = bundle.user.user_id
        active_client = client or HermesClient.from_bundle(bundle)
        default_cv_dir = (
            bundle.env.jobhunter_data_dir / "cvs" / user_id / track.track_id
            if bundle.user_dir is not None
            else bundle.env.jobhunter_data_dir / "cvs" / track.track_id
        )
        base_cv_dir = output_dir or default_cv_dir

        resolved_pii = pii
        resolved_contact = contact
        if resolved_pii is None and resolved_contact is None:
            resolved_pii = load_pii_for_user(user_id, env=bundle.env)

        variants: dict[str, RenderedCvArtifact] = {}
        for lang in target_languages:
            # Invariant: no SQLite transaction open during Hermes LLM tailoring or Typst PDF build
            assert not conn.in_transaction
            draft = _invoke_tailor_cv(
                active_client,
                offer,
                track,
                bundle.master_facts,
                target_language=lang,
            )
            pdf_path = base_cv_dir / f"job_{job_id}_{track.track_id}_{lang}.pdf"
            effective_allow_translation = (
                allow_translation if allow_translation is not None else (lang != source_lang)
            )
            variants[lang] = render_validated_cv_pdf(
                draft,
                master_facts=bundle.master_facts,
                track=track,
                output_pdf_path=pdf_path,
                pii=resolved_pii,
                contact=resolved_contact,
                default_locale=bundle.config.app.default_locale,
                target_language=lang,
                allow_translation=effective_allow_translation,
                strict_qa=strict_qa,
            )

        primary_lang = target_languages[0]
        primary_artifact = variants[primary_lang]
        now = _utc_iso_now()
        answers_json = json.dumps(primary_artifact.form_answers, ensure_ascii=False)
        with write_transaction(conn):
            existing = conn.execute(
                "SELECT status, cv_variants_json, cv_qa_warnings_json FROM applications "
                "WHERE user_id = ? AND job_id = ? AND track_id = ?;",
                (user_id, job_id, track.track_id),
            ).fetchone()
            next_status = (
                existing["status"]
                if existing and existing["status"] in _PRESERVED_ADVANCED_STATUSES
                else ApplicationStatus.PREPARED.value
            )
            merged_variants: dict[str, str] = {}
            if existing and existing["cv_variants_json"]:
                try:
                    loaded = json.loads(existing["cv_variants_json"])
                    if isinstance(loaded, dict):
                        merged_variants.update(
                            {str(k): str(v) for k, v in loaded.items() if str(v).strip()}
                        )
                except json.JSONDecodeError:
                    pass
            for lang, art in variants.items():
                merged_variants[lang] = str(art.pdf_path)

            merged_qa_warnings: dict[str, list[dict[str, str]]] = {}
            if existing and existing["cv_qa_warnings_json"]:
                try:
                    loaded_warnings = json.loads(existing["cv_qa_warnings_json"])
                    if isinstance(loaded_warnings, dict):
                        for raw_lang, raw_items in loaded_warnings.items():
                            if isinstance(raw_items, list):
                                parsed_items = [
                                    {
                                        "code": str(item["code"]),
                                        "field_path": str(item["field_path"]),
                                        "message": str(item["message"]),
                                    }
                                    for item in raw_items
                                    if isinstance(item, dict)
                                    and "code" in item
                                    and "field_path" in item
                                    and "message" in item
                                ]
                                if parsed_items:
                                    merged_qa_warnings[str(raw_lang)] = parsed_items
                except json.JSONDecodeError:
                    pass
            for lang, art in variants.items():
                if art.qa_warnings:
                    merged_qa_warnings[lang] = [
                        {
                            "code": w.code,
                            "field_path": w.field_path,
                            "message": w.message,
                        }
                        for w in art.qa_warnings
                    ]
                else:
                    merged_qa_warnings.pop(lang, None)

            conn.execute(
                """
                INSERT INTO applications (
                    user_id, job_id, track_id, status, cv_pdf_path, cv_variants_json,
                    cv_qa_warnings_json, form_answers_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, job_id, track_id) DO UPDATE SET
                    status = excluded.status,
                    cv_pdf_path = excluded.cv_pdf_path,
                    cv_variants_json = excluded.cv_variants_json,
                    cv_qa_warnings_json = excluded.cv_qa_warnings_json,
                    form_answers_json = excluded.form_answers_json,
                    updated_at = excluded.updated_at;
                """,
                (
                    user_id,
                    job_id,
                    track.track_id,
                    next_status,
                    str(primary_artifact.pdf_path),
                    json.dumps(merged_variants, ensure_ascii=False),
                    json.dumps(merged_qa_warnings, ensure_ascii=False),
                    answers_json,
                    now,
                ),
            )
        dedup_warnings_map: dict[tuple[str, str, str], QaViolation] = {}
        for art in variants.values():
            for warn in art.qa_warnings:
                dedup_warnings_map.setdefault((warn.code, warn.field_path, warn.message), warn)
        merged_warnings = [dedup_warnings_map[key] for key in sorted(dedup_warnings_map.keys())]

        return PreparedCvBundle(
            track_id=track.track_id,
            pdf_path=primary_artifact.pdf_path,
            form_answers=dict(primary_artifact.form_answers),
            evidence_ids_used=list(primary_artifact.evidence_ids_used),
            page_count=primary_artifact.page_count,
            variants=variants,
            qa_warnings=merged_warnings,
        )
    finally:
        conn.close()


def _resolve_cli_pii_and_contact(
    master_facts_path: Path,
    user_id: str | None,
) -> tuple[PiiSettings | None, UserContactProfile | None]:
    env = EnvSettings()
    resolved_facts = master_facts_path.resolve()
    inferred_user_dir = (
        resolved_facts.parent.parent.parent
        if resolved_facts.parent.parent.name == "users"
        else None
    )

    if user_id and user_id.strip():
        clean_uid = user_id.strip()
        target_env = env
        if (
            not (env.jobhunter_data_dir / "users" / clean_uid / "contact.yaml").is_file()
            and inferred_user_dir is not None
            and (inferred_user_dir / "users" / clean_uid / "contact.yaml").is_file()
        ):
            target_env = env.model_copy(update={"jobhunter_data_dir": inferred_user_dir})
        return (
            load_pii_for_user(clean_uid, env=target_env),
            load_user_contact(target_env, clean_uid),
        )

    sibling_contact = resolved_facts.parent / "contact.yaml"
    if sibling_contact.is_file():
        raw_contact = yaml.safe_load(sibling_contact.read_text(encoding="utf-8"))
        parsed_contact = UserContactProfile.model_validate(raw_contact or {})
        return None, parsed_contact

    if inferred_user_dir is not None:
        derived_uid = resolved_facts.parent.name
        target_env = env.model_copy(update={"jobhunter_data_dir": inferred_user_dir})
        return (
            load_pii_for_user(derived_uid, env=target_env),
            load_user_contact(target_env, derived_uid),
        )

    return None, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render validated CV draft to offline PDF")
    parser.add_argument("--draft", type=Path, required=True)
    parser.add_argument("--master-facts", type=Path, required=True)
    parser.add_argument("--track", type=Path, required=True)
    parser.add_argument("--output-pdf", type=Path, required=True)
    parser.add_argument("--user-id", type=str, default=None)
    parser.add_argument("--target-language", choices=("es", "en"), default=None)
    parser.add_argument("--allow-translation", action="store_true")
    args = parser.parse_args(argv)

    draft, master_facts, track = load_draft_facts_and_track(
        args.draft, args.master_facts, args.track
    )
    resolved_pii, resolved_contact = _resolve_cli_pii_and_contact(
        args.master_facts,
        args.user_id,
    )
    artifact = render_validated_cv_pdf(
        draft,
        master_facts=master_facts,
        track=track,
        output_pdf_path=args.output_pdf,
        pii=resolved_pii,
        contact=resolved_contact,
        target_language=args.target_language,
        allow_translation=args.allow_translation,
    )
    print(
        json.dumps(
            {
                "passed_qa": True,
                "track_id": artifact.track_id,
                "pdf_path": str(artifact.pdf_path),
                "page_count": artifact.page_count,
                "evidence_count": len(artifact.evidence_ids_used),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
