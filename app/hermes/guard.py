"""Fail-closed Telegram owner authorization and inline callback validation."""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from typing import Literal

NUMERIC_TELEGRAM_ID_RE = re.compile(r"^[1-9]\d{0,19}$")
PROPOSAL_CALLBACK_RE = re.compile(r"^opt:(approve|reject):([A-Za-z0-9_-]{4,32})$")
TELEGRAM_CALLBACK_MAX_BYTES = 64


class TelegramAuthError(PermissionError):
    """Raised when a mutating Telegram action is not authorized by TELEGRAM_OWNER_USER_ID."""


@dataclass(frozen=True)
class ProposalCallback:
    action: Literal["approve", "reject"]
    proposal_id: str


def _normalize_numeric_id(raw: str | int | None) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    return str(raw).strip()


def assert_telegram_owner(
    actor_user_id: str | int | None,
    expected_owner_id: str | None,
) -> str:
    """Strictly verify actor_user_id matches TELEGRAM_OWNER_USER_ID (fail-closed)."""
    expected = _normalize_numeric_id(expected_owner_id)
    if not expected or not NUMERIC_TELEGRAM_ID_RE.match(expected):
        msg = "TELEGRAM_OWNER_USER_ID is not configured with a valid numeric Telegram user ID."
        raise TelegramAuthError(msg)

    actor = _normalize_numeric_id(actor_user_id)
    if not actor or not NUMERIC_TELEGRAM_ID_RE.match(actor):
        msg = "Missing or invalid numeric Telegram actor_user_id."
        raise TelegramAuthError(msg)

    if not hmac.compare_digest(actor, expected):
        msg = "Telegram user is not authorized as TELEGRAM_OWNER_USER_ID."
        raise TelegramAuthError(msg)

    return actor


def parse_proposal_callback(callback_data: str) -> ProposalCallback:
    """Validate and parse inline keyboard callback_data for Career Optimizer proposals."""
    cleaned = callback_data.strip()
    if len(cleaned.encode("utf-8")) > TELEGRAM_CALLBACK_MAX_BYTES:
        msg = "Telegram callback_data exceeds 64-byte limit."
        raise ValueError(msg)
    match = PROPOSAL_CALLBACK_RE.match(cleaned)
    if not match:
        msg = f"Invalid Career Optimizer callback_data: {callback_data!r}"
        raise ValueError(msg)
    action: Literal["approve", "reject"] = "approve" if match.group(1) == "approve" else "reject"
    return ProposalCallback(action=action, proposal_id=match.group(2))
