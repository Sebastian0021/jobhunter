"""Short-transaction SQLite WAL store for per-offer chat threads and CV version history."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.backend.ai.chat_schemas import (
    ChatQaViolation,
    CompiledCvHistoryItem,
    OfferChatMessageView,
    OfferChatRole,
    OfferCvLanguage,
)
from app.backend.llm.hermes_client import row_to_job_offer
from app.shared.contracts import JobOffer, TailoredCvDraft
from app.shared.db import init_db, write_transaction


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _row_to_message(row: sqlite3.Row) -> OfferChatMessageView:
    raw_content = json.loads(str(row["content_json"]))
    content = raw_content if isinstance(raw_content, dict) else {"value": raw_content}
    return OfferChatMessageView(
        id=int(row["id"]),
        role=row["role"],
        content=content,
        created_at=str(row["created_at"]),
    )


def _row_to_cv_item(row: sqlite3.Row, *, url_prefix: str) -> CompiledCvHistoryItem:
    version_id = int(row["id"])
    raw_draft = json.loads(str(row["draft_json"]))
    raw_warnings = json.loads(str(row["qa_warnings_json"] or "[]"))
    warnings = [ChatQaViolation.model_validate(item) for item in raw_warnings]
    base_prefix = url_prefix.rstrip("/")
    return CompiledCvHistoryItem(
        id=version_id,
        language=row["language"],
        pdf_url=f"{base_prefix}/{version_id}/pdf",
        draft=TailoredCvDraft.model_validate(raw_draft),
        qa_warnings=warnings,
        is_primary=bool(row["is_primary"]),
        created_at=str(row["created_at"]),
    )


def load_offer_for_chat(db_path: Path, *, job_id: int) -> JobOffer:
    """Read a single JobOffer row outside write transactions or raise KeyError."""
    conn = init_db(db_path)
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
    finally:
        conn.close()
    if row is None:
        msg = f"No se encontró la oferta #{job_id}."
        raise KeyError(msg)
    return row_to_job_offer(row)


def append_chat_message(
    db_path: Path,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
    role: OfferChatRole,
    content: dict[str, Any],
) -> OfferChatMessageView:
    """Persist one chat message inside a short BEGIN IMMEDIATE transaction."""
    created_at = _utc_iso_now()
    serialized = json.dumps(content, ensure_ascii=False)
    conn = init_db(db_path)
    try:
        with write_transaction(conn):
            cursor = conn.execute(
                """
                INSERT INTO offer_chat_messages (
                    user_id, job_id, track_id, role, content_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                (user_id, job_id, track_id, role, serialized, created_at),
            )
            message_id = int(cursor.lastrowid or 0)
    finally:
        conn.close()
    return OfferChatMessageView(
        id=message_id,
        role=role,
        content=content,
        created_at=created_at,
    )


def list_chat_messages(
    db_path: Path,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
) -> list[OfferChatMessageView]:
    """Return ordered messages isolated to (user_id, job_id, track_id)."""
    conn = init_db(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, role, content_json, created_at
            FROM offer_chat_messages
            WHERE user_id = ? AND job_id = ? AND track_id = ?
            ORDER BY id ASC;
            """,
            (user_id, job_id, track_id),
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_message(row) for row in rows]


def clear_chat_messages(
    db_path: Path,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
) -> int:
    """Delete chat messages for one scope without removing compiled CV history."""
    conn = init_db(db_path)
    try:
        with write_transaction(conn):
            cursor = conn.execute(
                """
                DELETE FROM offer_chat_messages
                WHERE user_id = ? AND job_id = ? AND track_id = ?;
                """,
                (user_id, job_id, track_id),
            )
            return int(cursor.rowcount or 0)
    finally:
        conn.close()


def save_cv_history_version(
    db_path: Path,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
    language: OfferCvLanguage,
    pdf_path: Path | str,
    draft: TailoredCvDraft,
    qa_warnings: list[ChatQaViolation],
    url_prefix: str,
    set_primary: bool = True,
) -> CompiledCvHistoryItem:
    """Insert a compiled CV version and atomically enforce a single primary per language."""
    created_at = _utc_iso_now()
    draft_json = json.dumps(draft.model_dump(mode="json"), ensure_ascii=False)
    warnings_json = json.dumps(
        [item.model_dump(mode="json") for item in qa_warnings],
        ensure_ascii=False,
    )
    resolved_pdf = str(pdf_path)

    conn = init_db(db_path)
    try:
        with write_transaction(conn):
            if set_primary:
                conn.execute(
                    """
                    UPDATE offer_cv_history
                    SET is_primary = 0
                    WHERE user_id = ? AND job_id = ? AND track_id = ? AND language = ?;
                    """,
                    (user_id, job_id, track_id, language),
                )
            cursor = conn.execute(
                """
                INSERT INTO offer_cv_history (
                    user_id, job_id, track_id, language, pdf_path,
                    draft_json, qa_warnings_json, is_primary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    user_id,
                    job_id,
                    track_id,
                    language,
                    resolved_pdf,
                    draft_json,
                    warnings_json,
                    1 if set_primary else 0,
                    created_at,
                ),
            )
            version_id = int(cursor.lastrowid or 0)
    finally:
        conn.close()

    base_prefix = url_prefix.rstrip("/")
    return CompiledCvHistoryItem(
        id=version_id,
        language=language,
        pdf_url=f"{base_prefix}/{version_id}/pdf",
        draft=draft,
        qa_warnings=list(qa_warnings),
        is_primary=set_primary,
        created_at=created_at,
    )


def list_cv_history(
    db_path: Path,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
    url_prefix: str,
) -> list[CompiledCvHistoryItem]:
    """List compiled CV versions newest-first for one (user_id, job_id, track_id)."""
    conn = init_db(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, language, pdf_path, draft_json, qa_warnings_json, is_primary, created_at
            FROM offer_cv_history
            WHERE user_id = ? AND job_id = ? AND track_id = ?
            ORDER BY id DESC;
            """,
            (user_id, job_id, track_id),
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_cv_item(row, url_prefix=url_prefix) for row in rows]


def _fetch_scoped_cv_row(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
    version_id: int,
) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT id, language, pdf_path, draft_json, qa_warnings_json, is_primary, created_at
        FROM offer_cv_history
        WHERE id = ? AND user_id = ? AND job_id = ? AND track_id = ?;
        """,
        (version_id, user_id, job_id, track_id),
    ).fetchone()
    if row is None:
        msg = f"No se encontró la versión de CV #{version_id} para esta oferta."
        raise KeyError(msg)
    return row


def get_cv_history_item(
    db_path: Path,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
    version_id: int,
    url_prefix: str,
) -> CompiledCvHistoryItem:
    """Fetch a single compiled CV version scoped to (user_id, job_id, track_id)."""
    conn = init_db(db_path)
    try:
        row = _fetch_scoped_cv_row(
            conn, user_id=user_id, job_id=job_id, track_id=track_id, version_id=version_id
        )
    finally:
        conn.close()
    return _row_to_cv_item(row, url_prefix=url_prefix)


def get_cv_history_pdf_path(
    db_path: Path,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
    version_id: int,
) -> Path:
    """Resolve and verify the filesystem path of one scoped CV PDF version."""
    conn = init_db(db_path)
    try:
        row = _fetch_scoped_cv_row(
            conn, user_id=user_id, job_id=job_id, track_id=track_id, version_id=version_id
        )
    finally:
        conn.close()
    pdf_path = Path(str(row["pdf_path"]))
    if not pdf_path.is_file():
        msg = f"El archivo PDF de la versión #{version_id} no está disponible en disco."
        raise FileNotFoundError(msg)
    return pdf_path


def set_primary_cv_version(
    db_path: Path,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
    version_id: int,
    url_prefix: str,
) -> CompiledCvHistoryItem:
    """Mark one scoped CV version as primary for its language atomically."""
    conn = init_db(db_path)
    try:
        with write_transaction(conn):
            target = _fetch_scoped_cv_row(
                conn, user_id=user_id, job_id=job_id, track_id=track_id, version_id=version_id
            )
            language = str(target["language"])
            conn.execute(
                """
                UPDATE offer_cv_history
                SET is_primary = 0
                WHERE user_id = ? AND job_id = ? AND track_id = ? AND language = ?;
                """,
                (user_id, job_id, track_id, language),
            )
            conn.execute(
                """
                UPDATE offer_cv_history
                SET is_primary = 1
                WHERE id = ? AND user_id = ? AND job_id = ? AND track_id = ?;
                """,
                (version_id, user_id, job_id, track_id),
            )
            updated = _fetch_scoped_cv_row(
                conn, user_id=user_id, job_id=job_id, track_id=track_id, version_id=version_id
            )
    finally:
        conn.close()
    return _row_to_cv_item(updated, url_prefix=url_prefix)


def _try_parse_draft(raw: Any) -> TailoredCvDraft | None:
    if not isinstance(raw, dict):
        return None
    try:
        return TailoredCvDraft.model_validate(raw)
    except ValidationError:
        return None


def extract_latest_draft(messages: list[OfferChatMessageView]) -> TailoredCvDraft | None:
    """Find the newest valid TailoredCvDraft embedded in persisted chat messages."""
    for message in reversed(messages):
        content = message.content
        direct = _try_parse_draft(content.get("draft"))
        if direct is not None:
            return direct
        parts = content.get("parts")
        if not isinstance(parts, list):
            continue
        for part in reversed(parts):
            if not isinstance(part, dict):
                continue
            output = part.get("output")
            if isinstance(output, dict):
                parsed = _try_parse_draft(output.get("draft"))
                if parsed is not None:
                    return parsed
            parsed_part = _try_parse_draft(part.get("draft"))
            if parsed_part is not None:
                return parsed_part
    return None
