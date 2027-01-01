"""Offline unit tests for SQLite WAL offer chat persistence and CV history store."""

from __future__ import annotations

from pathlib import Path

from app.backend.ai.chat_schemas import ChatQaViolation
from app.backend.ai.chat_store import (
    append_chat_message,
    clear_chat_messages,
    extract_latest_draft,
    get_cv_history_item,
    list_chat_messages,
    list_cv_history,
    save_cv_history_version,
    set_primary_cv_version,
)
from app.shared.contracts import (
    TailoredCvDraft,
    TailoredExperienceItem,
    TailoredTextClaim,
)
from app.shared.db import init_db, write_transaction


def _seed_jobs(db_path: Path) -> tuple[int, int]:
    conn = init_db(db_path)
    try:
        with write_transaction(conn):
            cur1 = conn.execute(
                """
                INSERT INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    description_raw, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "mock",
                    "ext-1",
                    "hash-1",
                    "Backend Engineer",
                    "Northstar",
                    "https://example.invalid/job/1",
                    "Build REST APIs with FastAPI and SQLite.",
                    "2026-12-31T10:00:00Z",
                ),
            )
            cur2 = conn.execute(
                """
                INSERT INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    description_raw, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "mock",
                    "ext-2",
                    "hash-2",
                    "Platform Engineer",
                    "Harbor",
                    "https://example.invalid/job/2",
                    "Distributed systems role.",
                    "2026-12-31T10:05:00Z",
                ),
            )
            return int(cur1.lastrowid or 0), int(cur2.lastrowid or 0)
    finally:
        conn.close()


def _sample_draft(track_id: str, headline: str) -> TailoredCvDraft:
    return TailoredCvDraft(
        track_id=track_id,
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
    )


def test_chat_messages_isolated_by_user_job_and_track(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.sqlite"
    job1, job2 = _seed_jobs(db_path)

    append_chat_message(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        role="user",
        content={"text": "Hola oferta 1 alice backend"},
    )
    append_chat_message(
        db_path,
        user_id="bob",
        job_id=job1,
        track_id="backend-systems",
        role="user",
        content={"text": "Hola oferta 1 bob backend"},
    )
    append_chat_message(
        db_path,
        user_id="alice",
        job_id=job2,
        track_id="backend-systems",
        role="user",
        content={"text": "Hola oferta 2 alice backend"},
    )
    append_chat_message(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="hospitality-frontdesk",
        role="user",
        content={"text": "Hola oferta 1 alice hosp"},
    )

    alice_j1_t1 = list_chat_messages(
        db_path, user_id="alice", job_id=job1, track_id="backend-systems"
    )
    bob_j1_t1 = list_chat_messages(db_path, user_id="bob", job_id=job1, track_id="backend-systems")
    alice_j2_t1 = list_chat_messages(
        db_path, user_id="alice", job_id=job2, track_id="backend-systems"
    )
    alice_j1_t2 = list_chat_messages(
        db_path, user_id="alice", job_id=job1, track_id="hospitality-frontdesk"
    )

    assert [m.content["text"] for m in alice_j1_t1] == ["Hola oferta 1 alice backend"]
    assert [m.content["text"] for m in bob_j1_t1] == ["Hola oferta 1 bob backend"]
    assert [m.content["text"] for m in alice_j2_t1] == ["Hola oferta 2 alice backend"]
    assert [m.content["text"] for m in alice_j1_t2] == ["Hola oferta 1 alice hosp"]


def test_clear_chat_messages_preserves_cv_history(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.sqlite"
    job1, _ = _seed_jobs(db_path)
    pdf_file = tmp_path / "v1.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n%fake\n")

    append_chat_message(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        role="user",
        content={"text": "Armá un CV"},
    )
    saved = save_cv_history_version(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        language="es",
        pdf_path=pdf_file,
        draft=_sample_draft("backend-systems", "Backend Engineer"),
        qa_warnings=[],
        url_prefix=f"/api/users/alice/jobs/{job1}/tracks/backend-systems/cv-history",
    )

    deleted = clear_chat_messages(db_path, user_id="alice", job_id=job1, track_id="backend-systems")
    assert deleted == 1
    assert (
        list_chat_messages(db_path, user_id="alice", job_id=job1, track_id="backend-systems") == []
    )
    history = list_cv_history(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        url_prefix=f"/api/users/alice/jobs/{job1}/tracks/backend-systems/cv-history",
    )
    assert [item.id for item in history] == [saved.id]


def test_cv_history_enforces_single_primary_per_language_and_switches_primary(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobs.sqlite"
    job1, _ = _seed_jobs(db_path)
    prefix = f"/api/users/alice/jobs/{job1}/tracks/backend-systems/cv-history"

    p_es1 = tmp_path / "es1.pdf"
    p_es2 = tmp_path / "es2.pdf"
    p_en1 = tmp_path / "en1.pdf"
    for p in (p_es1, p_es2, p_en1):
        p.write_bytes(b"%PDF-1.4\n%fake\n")

    v_es1 = save_cv_history_version(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        language="es",
        pdf_path=p_es1,
        draft=_sample_draft("backend-systems", "ES v1"),
        qa_warnings=[
            ChatQaViolation(code="MISSING_KEYWORD", field_path="summary", message="Aviso menor")
        ],
        url_prefix=prefix,
    )
    v_en1 = save_cv_history_version(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        language="en",
        pdf_path=p_en1,
        draft=_sample_draft("backend-systems", "EN v1"),
        qa_warnings=[],
        url_prefix=prefix,
    )
    v_es2 = save_cv_history_version(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        language="es",
        pdf_path=p_es2,
        draft=_sample_draft("backend-systems", "ES v2"),
        qa_warnings=[],
        url_prefix=prefix,
    )

    assert (
        get_cv_history_item(
            db_path,
            user_id="alice",
            job_id=job1,
            track_id="backend-systems",
            version_id=v_es1.id,
            url_prefix=prefix,
        ).is_primary
        is False
    )
    assert (
        get_cv_history_item(
            db_path,
            user_id="alice",
            job_id=job1,
            track_id="backend-systems",
            version_id=v_es2.id,
            url_prefix=prefix,
        ).is_primary
        is True
    )
    assert (
        get_cv_history_item(
            db_path,
            user_id="alice",
            job_id=job1,
            track_id="backend-systems",
            version_id=v_en1.id,
            url_prefix=prefix,
        ).is_primary
        is True
    )

    switched = set_primary_cv_version(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        version_id=v_es1.id,
        url_prefix=prefix,
    )
    assert switched.is_primary is True
    assert (
        get_cv_history_item(
            db_path,
            user_id="alice",
            job_id=job1,
            track_id="backend-systems",
            version_id=v_es2.id,
            url_prefix=prefix,
        ).is_primary
        is False
    )
    assert (
        get_cv_history_item(
            db_path,
            user_id="alice",
            job_id=job1,
            track_id="backend-systems",
            version_id=v_en1.id,
            url_prefix=prefix,
        ).is_primary
        is True
    )


def test_extract_latest_draft_returns_newest_draft_payload(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.sqlite"
    job1, _ = _seed_jobs(db_path)

    draft1 = _sample_draft("backend-systems", "Draft 1")
    draft2 = _sample_draft("backend-systems", "Draft 2")

    append_chat_message(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        role="assistant",
        content={"draft": draft1.model_dump(mode="json")},
    )
    append_chat_message(
        db_path,
        user_id="alice",
        job_id=job1,
        track_id="backend-systems",
        role="assistant",
        content={
            "parts": [
                {
                    "type": "tool-propose_cv_draft",
                    "output": {"draft": draft2.model_dump(mode="json")},
                }
            ]
        },
    )

    messages = list_chat_messages(db_path, user_id="alice", job_id=job1, track_id="backend-systems")
    latest = extract_latest_draft(messages)
    assert latest is not None
    assert latest.headline == "Draft 2"
