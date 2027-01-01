"""Offline API tests for /api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/chat* endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.backend.cv_engine.qa_cv_gate import CvHallucinationError, QaViolation
from app.backend.cv_engine.rendercv_runner import RenderedCvArtifact
from app.shared.contracts import (
    MasterFacts,
    TailoredCvDraft,
    TailoredExperienceItem,
    TailoredTextClaim,
    TrackProfile,
)
from app.shared.db import init_db, write_transaction
from app.tests.api_env import build_api_test_env


def _insert_job(db_path: Path, external_id: str = "ext-chat-1") -> int:
    conn = init_db(db_path)
    try:
        with write_transaction(conn):
            cur = conn.execute(
                """
                INSERT INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    description_raw, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "mock",
                    external_id,
                    f"hash-{external_id}",
                    "Senior Backend Engineer",
                    "Northstar",
                    f"https://example.invalid/jobs/{external_id}",
                    "FastAPI, SQLite, REST APIs.",
                    "2026-12-31T10:00:00Z",
                ),
            )
            return int(cur.lastrowid or 0)
    finally:
        conn.close()


def _valid_draft(headline: str = "Backend Engineer") -> dict[str, object]:
    return TailoredCvDraft(
        track_id="backend-systems",
        headline=headline,
        summary=[
            TailoredTextClaim(
                evidence_id="EVIDENCE:SUMMARY-TECH-01",
                text="Built and maintained REST APIs and background workers.",
            )
        ],
        experience=[
            TailoredExperienceItem(
                evidence_id="EVIDENCE:EXP-TECH-01",
                organization="Northstar Ledger Labs",
                role="Backend Engineer",
                start_date="2022-03",
                end_date="2025-01",
                highlights=[
                    TailoredTextClaim(
                        evidence_id="EVIDENCE:EXP-TECH-01-H1",
                        text="Reduced API p95 latency by 35% through query indexing and caching.",
                    )
                ],
            )
        ],
    ).model_dump(mode="json")


def _make_fake_compiler(warnings: list[QaViolation] | None = None):
    def _compile(
        draft: TailoredCvDraft,
        *,
        master_facts: MasterFacts,
        track: TrackProfile,
        output_pdf_path: Path,
        target_language: Literal["es", "en"],
        allow_translation: bool,
    ) -> RenderedCvArtifact:
        del master_facts, allow_translation
        output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
        output_pdf_path.write_bytes(f"%PDF-1.4\n%{draft.headline}-{target_language}\n".encode())
        return RenderedCvArtifact(
            track_id=track.track_id,
            pdf_path=output_pdf_path,
            form_answers={},
            evidence_ids_used=["EVIDENCE:EXP-TECH-01"],
            page_count=1,
            qa_warnings=list(warnings or []),
        )

    return _compile


def test_get_delete_chat_and_cv_history_api_isolation_and_404(tmp_path: Path) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    job_id = _insert_job(env.jobhunter_db_path)
    client = TestClient(create_app(env, offer_cv_compiler=_make_fake_compiler()))

    base = f"/api/users/default/jobs/{job_id}/tracks/backend-systems"
    res_get = client.get(f"{base}/chat")
    assert res_get.status_code == 200
    body = res_get.json()
    assert body["session_id"] == f"jh-default-job-{job_id}-backend-systems"
    assert body["messages"] == []
    assert body["cv_history"] == []
    assert body["latest_draft"] is None

    res_hist = client.get(f"{base}/cv-history")
    assert res_hist.status_code == 200
    assert res_hist.json()["items"] == []

    res_del = client.delete(f"{base}/chat")
    assert res_del.status_code == 200
    assert res_del.json()["deleted_messages"] == 0

    # Unknown job / track / user return 404
    assert (
        client.get("/api/users/default/jobs/99999/tracks/backend-systems/chat").status_code == 404
    )
    assert (
        client.get(f"/api/users/default/jobs/{job_id}/tracks/nonexistent/chat").status_code == 404
    )
    assert (
        client.get(f"/api/users/nobody/jobs/{job_id}/tracks/backend-systems/chat").status_code
        == 404
    )


def test_cv_compile_endpoint_uses_injected_compiler_records_warnings_and_serves_pdf(
    tmp_path: Path,
) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    job_id = _insert_job(env.jobhunter_db_path)
    warnings = [
        QaViolation(
            code="UNVERIFIED_METRIC",
            field_path="summary[0].text",
            message="Revisá este número contra tu carrera.",
        )
    ]
    client = TestClient(create_app(env, offer_cv_compiler=_make_fake_compiler(warnings)))
    base = f"/api/users/default/jobs/{job_id}/tracks/backend-systems"

    res1 = client.post(
        f"{base}/cv-compile",
        json={"draft": _valid_draft("V1 Headline"), "language": "es"},
    )
    assert res1.status_code == 200
    item1 = res1.json()
    assert item1["language"] == "es"
    assert item1["is_primary"] is True
    assert len(item1["qa_warnings"]) == 1
    assert item1["qa_warnings"][0]["code"] == "UNVERIFIED_METRIC"

    res_pdf = client.get(item1["pdf_url"])
    assert res_pdf.status_code == 200
    assert res_pdf.headers["content-type"].startswith("application/pdf")
    assert b"V1 Headline-es" in res_pdf.content

    # Second compile marks v2 primary while preserving v1 download
    res2 = client.post(
        f"{base}/cv-compile",
        json={"draft": _valid_draft("V2 Headline"), "language": "es"},
    )
    assert res2.status_code == 200
    item2 = res2.json()
    assert item2["id"] != item1["id"]
    assert item2["is_primary"] is True

    history = client.get(f"{base}/cv-history").json()["items"]
    by_id = {it["id"]: it for it in history}
    assert by_id[item1["id"]]["is_primary"] is False
    assert by_id[item2["id"]]["is_primary"] is True
    assert client.get(item1["pdf_url"]).status_code == 200

    # Switch primary back to v1
    res_primary = client.post(f"{base}/cv-history/{item1['id']}/primary")
    assert res_primary.status_code == 200
    assert res_primary.json()["is_primary"] is True

    # Cross-track access to version_id must return 404
    other_base = f"/api/users/default/jobs/{job_id}/tracks/hospitality-frontdesk"
    assert client.get(f"{other_base}/cv-history/{item1['id']}/pdf").status_code == 404
    assert client.post(f"{other_base}/cv-history/{item1['id']}/primary").status_code == 404


def test_cv_compile_rejects_pii_hard_block_with_422(tmp_path: Path) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    job_id = _insert_job(env.jobhunter_db_path)

    def _pii_failing_compiler(*args, **kwargs):
        del args, kwargs
        raise CvHallucinationError(
            [
                QaViolation(
                    code="PII_LEAK_DETECTED",
                    field_path="summary[0].text",
                    message="Se detectó un email personal en el borrador.",
                )
            ]
        )

    client = TestClient(create_app(env, offer_cv_compiler=_pii_failing_compiler))
    base = f"/api/users/default/jobs/{job_id}/tracks/backend-systems"
    res = client.post(
        f"{base}/cv-compile",
        json={"draft": _valid_draft("PII Draft"), "language": "es"},
    )
    assert res.status_code == 422
    assert res.json()["violations"][0]["code"] == "PII_LEAK_DETECTED"
