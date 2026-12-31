"""Deterministic $0 lexical prefilter evaluating any JobOffer against any TrackProfile."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from app.shared.contracts import (
    JobOffer,
    LexicalMatchBreakdown,
    LexicalScoringConfig,
    LexicalTermHit,
    TrackProfile,
    WorkMode,
)
from app.shared.locations import (
    expand_location_match_terms,
    has_remote_location_preset,
    list_location_presets,
    resolve_location_preset_ids,
)

_WHITESPACE_RE = re.compile(r"\s+")
_MISSING_LOCATION_TOKENS = frozenset({"", "-", "—", "–", "n/a", "none"})
_BOUNDARY_SUFFIX_CHARS = "#+."
_MAX_EXPERIENCE_YEARS_PLAUSIBLE = 30
_EXPERIENCE_YEARS_PATTERNS = (
    # e.g. "3+ años de experiencia", "2 a 4 años de experiencia", "5 years of experience"
    re.compile(
        r"(?<!\d)(\d{1,2})(?!\d)"
        r"(?:\s*(?:-|–|—|a|to)\s*\d{1,2})?\s*\+?\s*"
        r"(?:anos?|years?|yrs?)\s+"
        r"(?:(?:de|of)\s+)?(?:experiencia|experience|exp)\b"
    ),
    # e.g. "mínimo 2 años", "al menos 3 años", "at least 4 years", "minimum of 2 years"
    re.compile(
        r"\b(?:minimo|al\s+menos|minimum|at\s+least)\s+"
        r"(?:(?:de|of)\s+)?"
        r"(?<!\d)(\d{1,2})(?!\d)"
        r"(?:\s*(?:-|–|—|a|to)\s*\d{1,2})?\s*\+?\s*"
        r"(?:anos?|years?|yrs?)\b(?!\s+de\s+edad)"
    ),
    # e.g. "experiencia mínima de 4 años", "experiencia: 3+ años", "experience of 5 years"
    re.compile(
        r"\b(?:experiencia|experience)\s*"
        r"(?:(?:minima|previa|comprobable|laboral|profesional|requerida|required|minimum)\s+)?"
        r"(?:(?:de|of)\s+|:\s*)?"
        r"(?:(?:minimo|al\s+menos|mas\s+de|at\s+least|minimum|over)\s+)?"
        r"(?:(?:de|of)\s+)?"
        r"(?<!\d)(\d{1,2})(?!\d)"
        r"(?:\s*(?:-|–|—|a|to)\s*\d{1,2})?\s*\+?\s*"
        r"(?:anos?|years?|yrs?)\b"
    ),
)


@dataclass(frozen=True)
class PrefilterResult:
    """Outcome of the zero-token lexical prefilter for one (offer, track) pair."""

    track_id: str
    passed: bool
    lexical_score: float
    matched_keywords: list[str] = field(default_factory=list)
    missing_keywords: list[str] = field(default_factory=list)
    reason: str = "passed"
    breakdown: LexicalMatchBreakdown = field(default_factory=LexicalMatchBreakdown)


def normalize_search_text(text: str | None) -> str:
    """Normalize text for accent-insensitive, case-insensitive lexical matching."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _WHITESPACE_RE.sub(" ", ascii_folded.casefold()).strip()


def extract_required_experience_years(text: str | None) -> int | None:
    """Extract required years of experience in ES/EN, ignoring calendar years."""
    normalized = normalize_search_text(text)
    if not normalized:
        return None
    found: list[int] = []
    for pattern in _EXPERIENCE_YEARS_PATTERNS:
        for match in pattern.finditer(normalized):
            years = int(match.group(1))
            if 0 <= years <= _MAX_EXPERIENCE_YEARS_PLAUSIBLE:
                found.append(years)
    return max(found) if found else None


def _contains_term(haystack: str, term: str) -> bool:
    needle = normalize_search_text(term)
    if not needle:
        return False
    prefix = r"(?<!\w)" if needle[0].isalnum() else ""
    suffix = r"(?!\w)" if needle[-1].isalnum() or needle[-1] in _BOUNDARY_SUFFIX_CHARS else ""
    if prefix or suffix:
        return re.search(rf"{prefix}{re.escape(needle)}{suffix}", haystack) is not None
    return needle in haystack


def _evaluate_location(
    offer: JobOffer,
    track: TrackProfile,
    haystack: str,
) -> tuple[bool, float]:
    cfg = track.lexical_scoring
    offer_loc_norm = normalize_search_text(offer.location)
    location_missing = offer_loc_norm in _MISSING_LOCATION_TOKENS
    is_remote = offer.work_mode == WorkMode.REMOTE or any(
        _contains_term(haystack, kw) for kw in cfg.remote_keywords
    )

    if not track.locations:
        return True, 0.0
    if is_remote:
        return True, 1.0
    if has_remote_location_preset(track.locations):
        presets_by_id = {preset.id: preset for preset in list_location_presets()}
        remote_terms = [
            term
            for raw_loc in track.locations
            for preset_id in resolve_location_preset_ids(raw_loc)
            if (preset := presets_by_id.get(preset_id)) is not None and preset.is_remote
            for term in preset.synonyms
        ]
        if any(
            _contains_term(offer_loc_norm, term) or _contains_term(haystack, term)
            for term in remote_terms
        ):
            return True, 1.0
    if location_missing:
        return True, 0.0
    expanded_terms = expand_location_match_terms(track.locations)
    if any(_contains_term(offer_loc_norm, term) for term in expanded_terms):
        return True, 1.0
    if cfg.enforce_locations:
        return False, 0.0
    return True, 0.0


def _publication_age_days(
    published_at: datetime | None,
    *,
    now_utc: datetime | None = None,
) -> float | None:
    if published_at is None:
        return None
    pub_utc = (
        published_at.replace(tzinfo=UTC)
        if published_at.tzinfo is None
        else published_at.astimezone(UTC)
    )
    ref = now_utc or datetime.now(UTC)
    ref_utc = ref.replace(tzinfo=UTC) if ref.tzinfo is None else ref.astimezone(UTC)
    return max(0.0, (ref_utc - pub_utc).total_seconds() / 86400.0)


def _compute_freshness_bonus(
    published_at: datetime | None,
    cfg: LexicalScoringConfig,
    *,
    now_utc: datetime | None = None,
) -> float:
    age_days = _publication_age_days(published_at, now_utc=now_utc)
    if age_days is None or cfg.max_freshness_score <= 0.0:
        return 0.0
    ratio = (cfg.max_active_days - age_days) / cfg.max_active_days
    return round(cfg.max_freshness_score * ratio, 2)


def _record_hit(
    hits: list[LexicalTermHit],
    seen: set[str],
    haystack: str,
    term: str,
    weight: float,
    category: Literal["keyword", "penalty", "role", "preferred"],
) -> None:
    norm = normalize_search_text(term)
    if not norm or norm in seen:
        return
    if _contains_term(haystack, term):
        seen.add(norm)
        hits.append(LexicalTermHit(term=term, weight=float(weight), category=category))


def _collect_term_hits(
    haystack: str,
    track: TrackProfile,
    *,
    include_explicit_weights: bool,
) -> list[LexicalTermHit]:
    cfg = track.lexical_scoring
    hits: list[LexicalTermHit] = []
    seen: set[str] = set()

    if include_explicit_weights:
        for term, weight in cfg.keyword_weights.items():
            category: Literal["keyword", "penalty"] = "penalty" if weight < 0 else "keyword"
            _record_hit(hits, seen, haystack, term, weight, category)

    if cfg.default_preferred_weight > 0.0:
        for kw in track.preferred_keywords:
            _record_hit(hits, seen, haystack, kw, cfg.default_preferred_weight, "preferred")

    if cfg.default_role_weight > 0.0:
        for role in track.target_roles:
            _record_hit(hits, seen, haystack, role, cfg.default_role_weight, "role")

    hits.sort(key=lambda hit: (-abs(hit.weight), normalize_search_text(hit.term)))
    return hits


def evaluate_offer_for_track(
    offer: JobOffer,
    track: TrackProfile,
    *,
    now_utc: datetime | None = None,
) -> PrefilterResult:
    """Evaluate a JobOffer against a dynamic TrackProfile without spending LLM tokens."""
    haystack = normalize_search_text(
        " ".join(
            part
            for part in (
                offer.title,
                offer.company,
                offer.location or "",
                offer.description_raw,
            )
            if part
        )
    )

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

    cfg = track.lexical_scoring
    if cfg.enforce_max_active_days:
        age_days = _publication_age_days(offer.published_at, now_utc=now_utc)
        if age_days is not None and age_days > cfg.max_active_days:
            return PrefilterResult(
                track_id=track.track_id,
                passed=False,
                lexical_score=0.0,
                reason="expired_publication",
            )

    matched_required = [kw for kw in track.required_keywords if _contains_term(haystack, kw)]
    missing_required = [kw for kw in track.required_keywords if kw not in matched_required]
    if track.required_keywords:
        failed_required = (
            bool(missing_required) if cfg.required_keywords_mode == "all" else not matched_required
        )
        if failed_required:
            return PrefilterResult(
                track_id=track.track_id,
                passed=False,
                lexical_score=0.0,
                matched_keywords=matched_required,
                missing_keywords=missing_required,
                reason="missing_required_keywords",
            )

    loc_ok, location_bonus = _evaluate_location(offer, track, haystack)
    if not loc_ok:
        return PrefilterResult(
            track_id=track.track_id,
            passed=False,
            lexical_score=0.0,
            matched_keywords=matched_required,
            missing_keywords=missing_required,
            reason="location_mismatch",
        )

    experience_penalty_hit: LexicalTermHit | None = None
    apply_exp_filter = cfg.apply_experience_filter_by_source.get(offer.source_id, True)
    if apply_exp_filter and cfg.max_years_experience is not None:
        required_years = extract_required_experience_years(f"{offer.title} {offer.description_raw}")
        if required_years is not None and required_years > cfg.max_years_experience:
            if cfg.experience_years_mode == "discard":
                return PrefilterResult(
                    track_id=track.track_id,
                    passed=False,
                    lexical_score=0.0,
                    matched_keywords=matched_required,
                    missing_keywords=missing_required,
                    reason="experience_years_exceeded",
                )
            if cfg.experience_years_penalty < 0.0:
                experience_penalty_hit = LexicalTermHit(
                    term=f"experience_years:{required_years}+",
                    weight=float(cfg.experience_years_penalty),
                    category="penalty",
                )

    if cfg.uses_weighted_mode:
        hits = _collect_term_hits(haystack, track, include_explicit_weights=True)
        if experience_penalty_hit is not None:
            hits.append(experience_penalty_hit)
            hits.sort(key=lambda hit: (-abs(hit.weight), normalize_search_text(hit.term)))
        terms_sum = sum(hit.weight for hit in hits)
        source_bonus = round(float(cfg.source_bonuses.get(offer.source_id, 0.0)), 2)
        freshness_bonus = _compute_freshness_bonus(offer.published_at, cfg, now_utc=now_utc)
        raw_total = terms_sum + location_bonus + source_bonus + freshness_bonus
        score = round(max(0.0, min(100.0, raw_total)), 2)
        breakdown = LexicalMatchBreakdown(
            matched_terms=hits,
            location_bonus=round(location_bonus, 2),
            source_bonus=source_bonus,
            freshness_bonus=freshness_bonus,
            total_score=score,
        )
        matched_keywords = list(dict.fromkeys([*matched_required, *(h.term for h in hits)]))
        if score < cfg.min_score:
            return PrefilterResult(
                track_id=track.track_id,
                passed=False,
                lexical_score=score,
                matched_keywords=matched_keywords,
                missing_keywords=missing_required,
                reason="below_min_lexical_score",
                breakdown=breakdown,
            )
        return PrefilterResult(
            track_id=track.track_id,
            passed=True,
            lexical_score=score,
            matched_keywords=matched_keywords,
            missing_keywords=missing_required,
            reason="passed",
            breakdown=breakdown,
        )

    # Legacy Fase 1 scoring formula for tracks without explicit keyword_weights
    matched_preferred = [kw for kw in track.preferred_keywords if _contains_term(haystack, kw)]
    matched_roles = [role for role in track.target_roles if _contains_term(haystack, role)]
    all_matched = list(dict.fromkeys([*matched_required, *matched_preferred]))

    score = 40.0
    if track.preferred_keywords:
        score += 40.0 * (len(matched_preferred) / len(track.preferred_keywords))
    elif matched_required:
        score += 30.0
    if matched_roles:
        score += 20.0
    if experience_penalty_hit is not None:
        score += experience_penalty_hit.weight
    score = round(max(0.0, min(score, 100.0)), 2)

    hits = _collect_term_hits(haystack, track, include_explicit_weights=False)
    if experience_penalty_hit is not None:
        hits.append(experience_penalty_hit)
        hits.sort(key=lambda hit: (-abs(hit.weight), normalize_search_text(hit.term)))
    breakdown = LexicalMatchBreakdown(
        matched_terms=hits,
        location_bonus=round(location_bonus, 2),
        source_bonus=0.0,
        freshness_bonus=0.0,
        total_score=score,
    )
    return PrefilterResult(
        track_id=track.track_id,
        passed=True,
        lexical_score=score,
        matched_keywords=all_matched,
        missing_keywords=missing_required,
        reason="passed",
        breakdown=breakdown,
    )
