from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.backend.ingestors.base import compute_dedup_hash
from app.backend.prefilter import evaluate_offer_for_track, normalize_search_text
from app.shared.contracts import (
    JobOffer,
    LexicalScoringConfig,
    TrackProfile,
    WorkMode,
)


def _make_offer(
    *,
    source_id: str = "computrabajo-ar",
    external_id: str = "1",
    title: str = "Developer",
    company: str = "Acme",
    location: str | None = None,
    work_mode: WorkMode | None = None,
    description: str = "",
    published_at: datetime | None = None,
) -> JobOffer:
    url = f"https://jobs.test/{source_id}/{external_id}"
    return JobOffer(
        source_id=source_id,
        external_id=external_id,
        dedup_hash=compute_dedup_hash(source_id, title, company, url),
        title=title,
        company=company,
        url=url,
        location=location,
        work_mode=work_mode,
        description_raw=description,
        published_at=published_at,
    )


def test_normalize_search_text_removes_diacritics_and_collapses_spaces() -> None:
    assert normalize_search_text("  Inglés   HÍBRIDO\nTécnico ") == "ingles hibrido tecnico"
    assert normalize_search_text(None) == ""
    assert normalize_search_text("") == ""


def test_retrocompatible_track_without_lexical_scoring_keeps_legacy_score_and_breakdown() -> None:
    track = TrackProfile(
        track_id="legacy-track",
        enabled=True,
        target_roles=["Backend Engineer"],
        required_keywords=["python"],
        preferred_keywords=["fastapi", "docker"],
    )
    offer = _make_offer(
        title="Backend Engineer",
        description="Python and FastAPI services.",
    )
    res = evaluate_offer_for_track(offer, track)
    assert res.passed is True
    # Legacy formula: 40 + 40*(1/2) + 20 = 80.0
    assert res.lexical_score == 80.0
    assert res.breakdown.total_score == 80.0
    terms = {hit.term for hit in res.breakdown.matched_terms}
    assert terms == {"Backend Engineer", "fastapi"}


def test_accent_insensitivity_and_word_boundaries_including_symbols() -> None:
    track = TrackProfile(
        track_id="boundaries",
        enabled=True,
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={
                "inglés": 4.0,
                "híbrido": 2.0,
                "java": 8.0,
                "go": 8.0,
                "c#": 5.0,
                "node.js": 5.0,
                "sr.": 3.0,
            },
            max_freshness_score=0.0,
        ),
    )
    offer = _make_offer(
        title="Sr. JavaScript Developer",
        description=(
            "Ingles avanzado, trabajo hibrido. Cargo administrativo con "
            "C#, Node.js y experiencia en abc#."
        ),
    )
    res = evaluate_offer_for_track(offer, track)
    matched = {hit.term for hit in res.breakdown.matched_terms}
    assert "inglés" in matched
    assert "híbrido" in matched
    assert "c#" in matched
    assert "node.js" in matched
    assert "sr." in matched
    assert "java" not in matched
    assert "go" not in matched


def test_unified_keyword_weights_bridges_preferred_and_roles_without_duplication() -> None:
    track = TrackProfile(
        track_id="weighted-dev",
        enabled=True,
        target_roles=["Backend Engineer", "Data Engineer"],
        preferred_keywords=["python", "docker"],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={
                "python": 8.0,
                "sql": 3.0,
                "linux": 2.0,
                "senior": -3.0,
            },
            default_preferred_weight=3.0,
            default_role_weight=5.0,
            source_bonuses={"computrabajo-ar": 2.5},
            max_freshness_score=0.0,
        ),
    )
    offer = _make_offer(
        source_id="computrabajo-ar",
        title="Senior Backend Engineer",
        description="Python, SQL, Docker and Linux daily.",
    )
    res = evaluate_offer_for_track(offer, track)
    assert res.passed is True

    # Expected unique hits:
    # python: +8 (NOT +11), Backend Engineer: +5, docker: +3, sql: +3, senior: -3, linux: +2
    # + source_bonus 2.5 = 20.5
    hits = res.breakdown.matched_terms
    python_hits = [h for h in hits if h.term.lower() == "python"]
    assert len(python_hits) == 1
    assert python_hits[0].weight == 8.0
    assert python_hits[0].category == "keyword"

    by_term = {h.term: h for h in hits}
    assert by_term["Backend Engineer"].weight == 5.0
    assert by_term["Backend Engineer"].category == "role"
    assert by_term["docker"].weight == 3.0
    assert by_term["docker"].category == "preferred"
    assert by_term["senior"].weight == -3.0
    assert by_term["senior"].category == "penalty"

    # Sorted by abs(weight) DESC, then term ASC
    assert [abs(h.weight) for h in hits] == sorted([abs(h.weight) for h in hits], reverse=True)
    assert res.breakdown.source_bonus == 2.5
    assert res.lexical_score == 20.5
    assert res.breakdown.total_score == 20.5


def test_weighted_score_clamping_and_min_score_threshold() -> None:
    high_track = TrackProfile(
        track_id="clamp-high",
        enabled=True,
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={f"k{i}": 20.0 for i in range(6)},
            max_freshness_score=0.0,
        ),
    )
    high_offer = _make_offer(description="k0 k1 k2 k3 k4 k5")
    assert evaluate_offer_for_track(high_offer, high_track).lexical_score == 100.0

    min_track = TrackProfile(
        track_id="min-gate",
        enabled=True,
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 5.0, "intern": -10.0},
            min_score=10.0,
            max_freshness_score=0.0,
        ),
    )
    low_offer = _make_offer(description="Python intern role")
    res = evaluate_offer_for_track(low_offer, min_track)
    assert res.passed is False
    assert res.lexical_score == 0.0
    assert res.reason == "below_min_lexical_score"


def test_required_keywords_mode_any_vs_all() -> None:
    offer = _make_offer(description="Only python listed here.")
    any_track = TrackProfile(
        track_id="req-any",
        enabled=True,
        required_keywords=["python", "fastapi", "django"],
        lexical_scoring=LexicalScoringConfig(required_keywords_mode="any"),
    )
    all_track = TrackProfile(
        track_id="req-all",
        enabled=True,
        required_keywords=["python", "fastapi", "django"],
        lexical_scoring=LexicalScoringConfig(required_keywords_mode="all"),
    )
    assert evaluate_offer_for_track(offer, any_track).passed is True
    all_res = evaluate_offer_for_track(offer, all_track)
    assert all_res.passed is False
    assert all_res.reason == "missing_required_keywords"


def test_location_enforcement_and_remote_bypass() -> None:
    track = TrackProfile(
        track_id="loc-track",
        enabled=True,
        locations=["Buenos Aires", "CABA"],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 5.0},
            enforce_locations=True,
            max_freshness_score=0.0,
        ),
    )
    match_loc = _make_offer(location="CABA, Argentina", description="Python")
    res_match = evaluate_offer_for_track(match_loc, track)
    assert res_match.passed is True
    assert res_match.breakdown.location_bonus == 1.0
    assert res_match.lexical_score == 6.0

    outside = _make_offer(location="Mendoza", description="Python presencial")
    res_out = evaluate_offer_for_track(outside, track)
    assert res_out.passed is False
    assert res_out.reason == "location_mismatch"

    outside_remote_mode = _make_offer(
        location="Mendoza",
        work_mode=WorkMode.REMOTE,
        description="Python",
    )
    res_rm = evaluate_offer_for_track(outside_remote_mode, track)
    assert res_rm.passed is True
    assert res_rm.breakdown.location_bonus == 1.0

    outside_remote_kw = _make_offer(
        location="Mendoza",
        description="Python 100% remoto",
    )
    res_rkw = evaluate_offer_for_track(outside_remote_kw, track)
    assert res_rkw.passed is True
    assert res_rkw.breakdown.location_bonus == 1.0

    for missing_loc in (None, "—"):
        no_loc = _make_offer(location=missing_loc, description="Python")
        assert evaluate_offer_for_track(no_loc, track).passed is True


def test_freshness_bonus_linear_decay_and_stale_penalty() -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    track = TrackProfile(
        track_id="fresh-track",
        enabled=True,
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 10.0},
            max_active_days=10,
            max_freshness_score=6.0,
        ),
    )
    today_res = evaluate_offer_for_track(
        _make_offer(description="Python", published_at=now), track, now_utc=now
    )
    assert today_res.breakdown.freshness_bonus == 6.0
    assert today_res.lexical_score == 16.0

    mid_res = evaluate_offer_for_track(
        _make_offer(description="Python", published_at=now - timedelta(days=5)), track, now_utc=now
    )
    assert mid_res.breakdown.freshness_bonus == 3.0
    assert mid_res.lexical_score == 13.0

    stale_res = evaluate_offer_for_track(
        _make_offer(description="Python", published_at=now - timedelta(days=20)), track, now_utc=now
    )
    assert stale_res.breakdown.freshness_bonus < 0.0
    assert stale_res.lexical_score < 10.0

    none_res = evaluate_offer_for_track(
        _make_offer(description="Python", published_at=None), track, now_utc=now
    )
    assert none_res.breakdown.freshness_bonus == 0.0
    assert none_res.lexical_score == 10.0


def test_lexical_scoring_config_validation_rejects_zero_out_of_range_and_extra() -> None:
    with pytest.raises(ValidationError):
        LexicalScoringConfig(keyword_weights={"python": 0.0})
    with pytest.raises(ValidationError):
        LexicalScoringConfig(keyword_weights={"python": 25.0})
    with pytest.raises(ValidationError):
        LexicalScoringConfig(keyword_weights={"python": -21.0})
    with pytest.raises(ValidationError):
        LexicalScoringConfig(keyword_weights={"   ": 5.0})
    with pytest.raises(ValidationError):
        LexicalScoringConfig(unknown_field=True)  # type: ignore[call-arg]
