"""Deterministic $0 lexical prefilter evaluating any JobOffer against any TrackProfile."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.shared.contracts import JobOffer, TrackProfile


@dataclass(frozen=True)
class PrefilterResult:
    """Outcome of the zero-token lexical prefilter for one (offer, track) pair."""

    track_id: str
    passed: bool
    lexical_score: float
    matched_keywords: list[str] = field(default_factory=list)
    missing_keywords: list[str] = field(default_factory=list)
    reason: str = "passed"


def _contains_term(haystack: str, term: str) -> bool:
    needle = term.strip().lower()
    if not needle:
        return False
    # Use word boundaries when the term starts and ends with alphanumeric characters
    # so short terms like "go" or "sql" don't false-match inside unrelated words.
    if needle[0].isalnum() and needle[-1].isalnum():
        pattern = rf"(?<!\w){re.escape(needle)}(?!\w)"
        return re.search(pattern, haystack) is not None
    return needle in haystack


def evaluate_offer_for_track(offer: JobOffer, track: TrackProfile) -> PrefilterResult:
    """Evaluate a JobOffer against a dynamic TrackProfile without spending LLM tokens."""
    haystack = " ".join(
        part
        for part in (
            offer.title,
            offer.company,
            offer.location or "",
            offer.description_raw,
        )
        if part
    ).lower()

    for dealbreaker in track.dealbreakers:
        if _contains_term(haystack, dealbreaker):
            return PrefilterResult(
                track_id=track.track_id,
                passed=False,
                lexical_score=0.0,
                reason=f"dealbreaker:{dealbreaker.strip()}",
            )

    if track.work_modes and offer.work_mode is not None and offer.work_mode not in track.work_modes:
        return PrefilterResult(
            track_id=track.track_id,
            passed=False,
            lexical_score=0.0,
            reason=f"work_mode_mismatch:{offer.work_mode.value}",
        )

    matched_required = [kw for kw in track.required_keywords if _contains_term(haystack, kw)]
    missing_required = [kw for kw in track.required_keywords if kw not in matched_required]
    if missing_required:
        return PrefilterResult(
            track_id=track.track_id,
            passed=False,
            lexical_score=0.0,
            matched_keywords=matched_required,
            missing_keywords=missing_required,
            reason="missing_required_keywords",
        )

    matched_preferred = [kw for kw in track.preferred_keywords if _contains_term(haystack, kw)]
    matched_roles = [role for role in track.target_roles if _contains_term(haystack, role)]

    all_matched = list(dict.fromkeys([*matched_required, *matched_preferred]))

    # Simple bounded 0..100 lexical score (used for prioritization before LLM scoring)
    score = 40.0
    if track.preferred_keywords:
        score += 40.0 * (len(matched_preferred) / len(track.preferred_keywords))
    elif matched_required:
        score += 30.0
    if matched_roles:
        score += 20.0
    score = round(min(score, 100.0), 2)

    return PrefilterResult(
        track_id=track.track_id,
        passed=True,
        lexical_score=score,
        matched_keywords=all_matched,
        missing_keywords=[],
        reason="passed",
    )
