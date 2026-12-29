"""Offline RenderCV v2 + Typst PDF runner with fail-closed QA gate and CLI-only PII injection."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from rendercv.schema.models.design.built_in_design import available_themes
from rendercv.schema.models.locale.locale import available_locales

from app.backend.cv_engine.qa_cv_gate import assert_tailored_cv_valid, load_draft_facts_and_track
from app.backend.llm.hermes_client import HermesClient, row_to_job_offer
from app.shared.config import PiiSettings, RuntimeBundle, load_pii_for_user
from app.shared.contracts import (
    ApplicationStatus,
    MasterFacts,
    TailoredCertificationItem,
    TailoredCvDraft,
    TrackProfile,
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


class RenderCvExecutionError(RuntimeError):
    """Raised when RenderCV locale/theme config is invalid or offline Typst compile fails."""


@dataclass(frozen=True)
class RenderedCvArtifact:
    track_id: str
    pdf_path: Path
    form_answers: dict[str, str]
    evidence_ids_used: list[str]


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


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
    cleaned = raw_theme.strip().lower() or "classic"
    if cleaned not in _VALID_THEMES:
        msg = f"Unsupported RenderCV theme {raw_theme!r}. Supported: {sorted(_VALID_THEMES)}."
        raise RenderCvExecutionError(msg)
    return cleaned


def _format_certification_bullet(item: TailoredCertificationItem) -> str:
    parts = [item.name.strip()]
    if item.issuer.strip():
        parts.append(f"— {item.issuer.strip()}")
    if item.date.strip():
        parts.append(f"({item.date.strip()})")
    return " ".join(parts)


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


def build_rendercv_yaml_dict(
    draft: TailoredCvDraft,
    track: TrackProfile,
    *,
    default_locale: str = "",
) -> dict[str, Any]:
    """Build a 100% PII-free RenderCV v2 YAML mapping from a validated TailoredCvDraft."""
    sections: dict[str, Any] = {}

    if draft.summary:
        sections["summary"] = [claim.text for claim in draft.summary]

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
        sections["experience"] = exp_entries

    if draft.projects:
        proj_entries: list[dict[str, Any]] = []
        for proj in draft.projects:
            p_entry: dict[str, Any] = {"name": proj.name}
            summary_parts = [s for s in (proj.summary.strip(), proj.url.strip()) if s]
            if summary_parts:
                p_entry["summary"] = " — ".join(summary_parts)
            if proj.highlights:
                p_entry["highlights"] = [hl.text for hl in proj.highlights]
            proj_entries.append(p_entry)
        sections["projects"] = proj_entries

    if draft.education:
        edu_entries: list[dict[str, Any]] = []
        for edu in draft.education:
            e_entry: dict[str, Any] = {
                "institution": edu.institution,
                "degree": edu.degree,
            }
            if edu.area.strip():
                e_entry["area"] = edu.area.strip()
            if edu.start_date.strip():
                e_entry["start_date"] = edu.start_date.strip()
            if edu.end_date.strip():
                e_entry["end_date"] = edu.end_date.strip()
            edu_entries.append(e_entry)
        sections["education"] = edu_entries

    skill_lines = [
        {"label": grp.category, "details": ", ".join(grp.items)}
        for grp in draft.skills
        if grp.items
    ]
    if skill_lines:
        sections["skills"] = skill_lines

    if draft.certifications:
        sections["certifications"] = [
            {"bullet": _format_certification_bullet(cert)} for cert in draft.certifications
        ]

    if draft.languages:
        sections["languages"] = [
            {"label": lang.language, "details": lang.proficiency.strip() or "—"}
            for lang in draft.languages
        ]

    cv_block: dict[str, Any] = {
        "name": "Candidate",
        "sections": sections,
    }
    if draft.headline.strip():
        cv_block["headline"] = draft.headline.strip()

    payload: dict[str, Any] = {
        "cv": cv_block,
        "design": {"theme": resolve_rendercv_theme(track.cv_settings.theme)},
    }
    resolved_locale = normalize_rendercv_locale(track.cv_settings.locale or default_locale)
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


def render_validated_cv_pdf(
    draft: TailoredCvDraft,
    *,
    master_facts: MasterFacts,
    track: TrackProfile,
    output_pdf_path: Path,
    pii: PiiSettings | None = None,
    default_locale: str = "",
    yaml_audit_path: Path | None = None,
    timeout_seconds: int = 120,
) -> RenderedCvArtifact:
    """Enforce qa_cv_gate fail-closed, then render PDF offline via RenderCV+Typst with CLI PII."""
    # Mandatory fail-closed gate: raises CvHallucinationError BEFORE touching disk or RenderCV
    assert_tailored_cv_valid(draft, master_facts, track)

    yaml_dict = build_rendercv_yaml_dict(draft, track, default_locale=default_locale)
    serialized_yaml = yaml.safe_dump(yaml_dict, sort_keys=False, allow_unicode=True)

    if yaml_audit_path is not None:
        yaml_audit_path.parent.mkdir(parents=True, exist_ok=True)
        yaml_audit_path.write_text(serialized_yaml, encoding="utf-8")

    resolved_pdf = output_pdf_path.resolve()
    resolved_pdf.parent.mkdir(parents=True, exist_ok=True)
    resolved_pii = pii if pii is not None else PiiSettings()

    with tempfile.TemporaryDirectory(prefix="jobhunter-rcv-") as temp_dir:
        td_path = Path(temp_dir)
        input_yaml_path = td_path / "cv_input_no_pii.yaml"
        temp_typst_path = td_path / "work.typ"
        input_yaml_path.write_text(serialized_yaml, encoding="utf-8")

        argv = [
            _resolve_rendercv_binary(),
            "render",
            str(input_yaml_path),
            "--pdf-path",
            str(resolved_pdf),
            "--typst-path",
            str(temp_typst_path),
            "--dont-generate-markdown",
            "--dont-generate-html",
            "--dont-generate-png",
            "--quiet",
            *resolved_pii.to_rendercv_cli_args(),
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

    if not resolved_pdf.is_file() or resolved_pdf.read_bytes()[:5] != b"%PDF-":
        msg = f"RenderCV completed without producing a valid PDF at {resolved_pdf}"
        raise RenderCvExecutionError(msg)

    return RenderedCvArtifact(
        track_id=track.track_id,
        pdf_path=output_pdf_path,
        form_answers=dict(draft.form_answers),
        evidence_ids_used=_collect_draft_evidence_ids(draft),
    )


def prepare_tailored_cv_for_job(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
    pii: PiiSettings | None = None,
    client: HermesClient | None = None,
    output_dir: Path | None = None,
) -> RenderedCvArtifact:
    """Tailor CV via Hermes (outside DB tx), pass fail-closed QA gate, render PDF, save state."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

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

        # Invariant: no SQLite transaction open during Hermes LLM tailoring or Typst PDF build
        assert not conn.in_transaction
        active_client = client or HermesClient.from_bundle(bundle)
        draft = active_client.tailor_cv(offer, track, bundle.master_facts)

        user_id = bundle.user.user_id
        default_cv_dir = (
            bundle.env.jobhunter_data_dir / "cvs" / user_id / track.track_id
            if bundle.user_dir is not None
            else bundle.env.jobhunter_data_dir / "cvs" / track.track_id
        )
        base_cv_dir = output_dir or default_cv_dir
        pdf_path = base_cv_dir / f"job_{job_id}_{track.track_id}.pdf"
        resolved_pii = pii if pii is not None else load_pii_for_user(user_id)
        artifact = render_validated_cv_pdf(
            draft,
            master_facts=bundle.master_facts,
            track=track,
            output_pdf_path=pdf_path,
            pii=resolved_pii,
            default_locale=bundle.config.app.default_locale,
        )

        now = _utc_iso_now()
        answers_json = json.dumps(artifact.form_answers, ensure_ascii=False)
        with write_transaction(conn):
            existing = conn.execute(
                "SELECT status FROM applications "
                "WHERE user_id = ? AND job_id = ? AND track_id = ?;",
                (user_id, job_id, track.track_id),
            ).fetchone()
            next_status = (
                existing["status"]
                if existing and existing["status"] in _PRESERVED_ADVANCED_STATUSES
                else ApplicationStatus.PREPARED.value
            )
            conn.execute(
                """
                INSERT INTO applications (
                    user_id, job_id, track_id, status, cv_pdf_path, form_answers_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, job_id, track_id) DO UPDATE SET
                    status = excluded.status,
                    cv_pdf_path = excluded.cv_pdf_path,
                    form_answers_json = excluded.form_answers_json,
                    updated_at = excluded.updated_at;
                """,
                (
                    user_id,
                    job_id,
                    track.track_id,
                    next_status,
                    str(artifact.pdf_path),
                    answers_json,
                    now,
                ),
            )
        return artifact
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render validated CV draft to offline PDF")
    parser.add_argument("--draft", type=Path, required=True)
    parser.add_argument("--master-facts", type=Path, required=True)
    parser.add_argument("--track", type=Path, required=True)
    parser.add_argument("--output-pdf", type=Path, required=True)
    args = parser.parse_args(argv)

    draft, master_facts, track = load_draft_facts_and_track(
        args.draft, args.master_facts, args.track
    )
    artifact = render_validated_cv_pdf(
        draft,
        master_facts=master_facts,
        track=track,
        output_pdf_path=args.output_pdf,
    )
    print(
        json.dumps(
            {
                "passed_qa": True,
                "track_id": artifact.track_id,
                "pdf_path": str(artifact.pdf_path),
                "evidence_count": len(artifact.evidence_ids_used),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
