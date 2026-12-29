from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.backend.api.service import (
    list_jobs,
    prepare_cv_for_job_and_track,
    score_single_job_for_track,
)
from app.backend.ingestors.base import BaseIngestor, IngestorRegistry, compute_dedup_hash
from app.backend.llm.hermes_client import HermesClient, score_pending_matches
from app.backend.pipeline import recalculate_lexical_scores, run_ingestion_pipeline
from app.hermes.cli import main as hermes_cli_main
from app.hermes.digest import build_daily_digest, format_digest_telegram
from app.hermes.profiles import (
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
)
from app.shared.config import EnvSettings, PiiSettings, RuntimeBundle, load_master_facts
from app.shared.contracts import (
    AppYamlConfig,
    AtsScoreOutput,
    HermesConfig,
    IngestorConfig,
    JobOffer,
    LexicalScoringConfig,
    MasterFacts,
    ScoreGrade,
    TailoredCvDraft,
    TrackProfile,
    WorkMode,
)
from app.shared.db import apply_migrations, connect_db, init_db, write_transaction

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"
MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "shared" / "migrations"


class _FakeDetailIngestor(BaseIngestor):
    def __init__(
        self,
        config: IngestorConfig,
        env: EnvSettings,
        *,
        offers: list[JobOffer] | None = None,
        detail_fn: Callable[[str], str | None] | None = None,
    ) -> None:
        super().__init__(config, env)
        self._offers = offers or []
        self._detail_fn = detail_fn
        self.detail_calls: list[str] = []
        self.received_active_tracks: list[str] = []

    def set_active_tracks(self, tracks: list[TrackProfile] | tuple[TrackProfile, ...]) -> None:  # type: ignore[override]
        super().set_active_tracks(tracks)
        self.received_active_tracks = [t.track_id for t in tracks]

    def fetch(self) -> list[JobOffer]:
        return list(self._offers)

    def fetch_detail(self, url: str) -> str | None:
        self.detail_calls.append(url)
        if self._detail_fn is None:
            return None
        return self._detail_fn(url)


class _RecordingHermesClient(HermesClient):
    def __init__(self) -> None:
        super().__init__(config=HermesConfig(provider="mock"), env_provider_override="mock")
        self.scored_offers: list[JobOffer] = []
        self.tailored_offers: list[JobOffer] = []

    def score_offer(
        self,
        offer: JobOffer,
        track: TrackProfile,
        master_facts: MasterFacts,
        *,
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> AtsScoreOutput:
        self.scored_offers.append(offer)
        return AtsScoreOutput(
            score_grade=ScoreGrade.B,
            score_numeric=77.0,
            ats_keywords_matched=["python"],
            ats_keywords_missing=[],
            rationale=f"Scored {offer.external_id}",
        )

    def tailor_cv(
        self,
        offer: JobOffer,
        track: TrackProfile,
        master_facts: MasterFacts,
        *,
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> TailoredCvDraft:
        self.tailored_offers.append(offer)
        return super().tailor_cv(
            offer,
            track,
            master_facts,
            respect_exclusion_windows=respect_exclusion_windows,
            now_utc=now_utc,
        )


def _make_offer(
    source_id: str,
    external_id: str,
    title: str,
    description_raw: str,
    *,
    company: str = "Acme Corp",
    url: str | None = None,
    published_at: datetime | None = None,
) -> JobOffer:
    offer_url = url or f"https://example.org/jobs/{external_id}"
    return JobOffer(
        source_id=source_id,
        external_id=external_id,
        dedup_hash=compute_dedup_hash(source_id, title, company, offer_url),
        title=title,
        company=company,
        url=offer_url,
        location="Buenos Aires",
        work_mode=WorkMode.REMOTE,
        description_raw=description_raw,
        published_at=published_at,
    )


def _make_workspace(
    tmp_path: Path,
    *,
    tracks: list[TrackProfile],
    ingestors: list[IngestorConfig] | None = None,
) -> tuple[Path, RuntimeBundle]:
    data_dir = tmp_path / "data"
    tracks_dir = data_dir / "profiles" / "tracks"
    facts_path = data_dir / "profiles" / "master_facts.yaml"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"
    env_path = tmp_path / ".env"

    cfg = AppYamlConfig(
        app={
            "timezone": "UTC",
            "default_currency": "USD",
            "default_locale": "en",
            "data_dir": str(data_dir),
            "tracks_dir": str(tracks_dir),
            "master_facts_path": str(facts_path),
        },
        hermes=HermesConfig(provider="mock"),
        ingestors=ingestors
        or [IngestorConfig(id="portal-a", type="fake_detail", enabled=True, params={})],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    save_master_facts_yaml(facts.model_dump(mode="json"), facts_path)
    for track in tracks:
        save_track_profile_yaml(track.model_dump(mode="json"), tracks_dir, db_path=db_path)

    env_path.write_text(
        "\n".join(
            [
                f"JOBHUNTER_DATA_DIR={data_dir}",
                f"JOBHUNTER_CONFIG_PATH={config_path}",
                f"JOBHUNTER_DB_PATH={db_path}",
                "LLM_PROVIDER=mock",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    env = EnvSettings(_env_file=env_path)
    from app.shared.config import load_runtime_bundle

    return env_path, load_runtime_bundle(env)


def _weighted_track(track_id: str = "backend-py", enabled: bool = True) -> TrackProfile:
    return TrackProfile(
        track_id=track_id,
        display_name="Backend Python",
        enabled=enabled,
        target_roles=["Backend Engineer"],
        locations=["Buenos Aires"],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 8.0, "fastapi": 5.0, "sql": 3.0, "cobol": -4.0},
            max_active_days=14,
            max_freshness_score=5.0,
        ),
    )


def test_migration_002_idempotent_on_new_and_existing_001_db(tmp_path: Path) -> None:
    # Fresh DB applies both 001 and 002
    fresh_db = tmp_path / "fresh.sqlite"
    conn = init_db(fresh_db)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(job_matches);").fetchall()}
        assert "lexical_score" in cols
        assert "lexical_breakdown_json" in cols
        indexes = {
            row["name"] for row in conn.execute("PRAGMA index_list(job_matches);").fetchall()
        }
        assert "idx_job_matches_track_ranking" in indexes
        # Idempotent re-run
        assert apply_migrations(conn, MIGRATIONS_DIR) == []
    finally:
        conn.close()

    # Existing DB with only 001 applied upgrades cleanly to 002
    only_001_dir = tmp_path / "m001"
    only_001_dir.mkdir()
    (only_001_dir / "001_initial_schema.sql").write_text(
        (MIGRATIONS_DIR / "001_initial_schema.sql").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    existing_db = tmp_path / "existing.sqlite"
    conn2 = connect_db(existing_db)
    try:
        assert apply_migrations(conn2, only_001_dir) == ["001_initial_schema.sql"]
        applied_next = apply_migrations(conn2, MIGRATIONS_DIR)
        assert applied_next[0] == "002_lexical_score.sql"
        assert "003_users.sql" in applied_next
        cols2 = {row["name"] for row in conn2.execute("PRAGMA table_info(job_matches);").fetchall()}
        assert "lexical_score" in cols2
        assert "lexical_breakdown_json" in cols2
    finally:
        conn2.close()


def test_pipeline_sets_active_tracks_persists_lexical_and_protects_llm_columns(
    tmp_path: Path,
) -> None:
    track = _weighted_track()
    _, bundle = _make_workspace(tmp_path, tracks=[track])
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    offer = _make_offer(
        "portal-a",
        "job-1",
        "Python Backend Engineer",
        "We use Python and SQL every day.",
        published_at=now,
    )
    ing_cfg = bundle.config.ingestors[0]
    fake_ing = _FakeDetailIngestor(ing_cfg, bundle.env, offers=[offer])
    run_ingestion_pipeline(bundle, ingestors=[fake_ing])
    assert fake_ing.received_active_tracks == ["backend-py"]

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        row = conn.execute(
            "SELECT lexical_score, lexical_breakdown_json FROM job_matches WHERE track_id = ?;",
            ("backend-py",),
        ).fetchone()
        assert row is not None
        assert row["lexical_score"] is not None and row["lexical_score"] > 0
        breakdown = json.loads(row["lexical_breakdown_json"])
        assert any(t["term"] == "python" for t in breakdown["matched_terms"])

        # Simulate an LLM evaluation already persisted on this match
        llm_scored_at = "2026-12-28T10:00:00Z"
        with write_transaction(conn):
            conn.execute(
                """
                UPDATE job_matches
                SET score_grade = 'A',
                    score_numeric = 92.0,
                    ats_keywords_matched_json = '["python"]',
                    ats_keywords_missing_json = '["docker"]',
                    rationale = 'LLM rationale',
                    scored_at = ?
                WHERE track_id = 'backend-py';
                """,
                (llm_scored_at,),
            )
    finally:
        conn.close()

    # Second ingestion adds FastAPI keyword in updated offer description -> lexical updates,
    # while all LLM columns remain untouched
    updated_offer = _make_offer(
        "portal-a",
        "job-1",
        "Python Backend Engineer",
        "We use Python, FastAPI and SQL every day.",
        published_at=now,
    )
    # Force same URL/dedup_hash and update description in DB so re-eval sees new match metadata
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        old_score = conn.execute("SELECT lexical_score FROM job_matches;").fetchone()[
            "lexical_score"
        ]
    finally:
        conn.close()

    # Give track a higher weight for python to force a lexical_score change on re-ingestion
    track_v2 = track.model_copy(
        update={
            "lexical_scoring": track.lexical_scoring.model_copy(
                update={"keyword_weights": {"python": 15.0, "fastapi": 5.0, "sql": 3.0}}
            )
        }
    )
    save_track_profile_yaml(
        track_v2.model_dump(mode="json"),
        Path(bundle.config.app.tracks_dir),
        db_path=bundle.env.jobhunter_db_path,
    )
    from dataclasses import replace

    bundle_v2 = replace(bundle, tracks={"backend-py": track_v2})
    fake_ing_2 = _FakeDetailIngestor(ing_cfg, bundle_v2.env, offers=[updated_offer])
    run_ingestion_pipeline(bundle_v2, ingestors=[fake_ing_2])

    conn = init_db(bundle_v2.env.jobhunter_db_path)
    try:
        row_after = conn.execute(
            """
            SELECT lexical_score, lexical_breakdown_json, score_grade, score_numeric,
                   ats_keywords_matched_json, ats_keywords_missing_json, rationale, scored_at
            FROM job_matches
            WHERE track_id = 'backend-py';
            """
        ).fetchone()
        assert row_after["lexical_score"] > old_score
        assert row_after["score_grade"] == "A"
        assert row_after["score_numeric"] == 92.0
        assert row_after["ats_keywords_matched_json"] == '["python"]'
        assert row_after["ats_keywords_missing_json"] == '["docker"]'
        assert row_after["rationale"] == "LLM rationale"
        assert row_after["scored_at"] == llm_scored_at
    finally:
        conn.close()


def test_recalculate_lexical_scores_and_cli_subcommand(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    track_a = _weighted_track("backend-py")
    track_b = _weighted_track("other-track")
    env_path, bundle = _make_workspace(tmp_path, tracks=[track_a, track_b])
    base_time = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    offer = _make_offer(
        "portal-a",
        "rec-1",
        "Backend Engineer",
        "Python and SQL systems.",
        published_at=base_time,
    )
    ing_cfg = bundle.config.ingestors[0]
    run_ingestion_pipeline(
        bundle, ingestors=[_FakeDetailIngestor(ing_cfg, bundle.env, offers=[offer])]
    )

    # Protect an LLM score on track_a
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                UPDATE job_matches
                SET score_grade = 'A', score_numeric = 90.0,
                    rationale = 'Keep me', scored_at = '2026-12-20T13:00:00Z'
                WHERE track_id = 'backend-py';
                """
            )
    finally:
        conn.close()

    # Recalculate at base_time vs +10 days (freshness drops) scoped to backend-py only
    updated_early = recalculate_lexical_scores(bundle, track_id="backend-py", now_utc=base_time)
    assert updated_early == 1
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        early_score = conn.execute(
            "SELECT lexical_score FROM job_matches WHERE track_id = 'backend-py';"
        ).fetchone()["lexical_score"]
        other_before = conn.execute(
            "SELECT lexical_score FROM job_matches WHERE track_id = 'other-track';"
        ).fetchone()["lexical_score"]
    finally:
        conn.close()

    later_time = base_time + timedelta(days=10)
    updated_late = recalculate_lexical_scores(bundle, track_id="backend-py", now_utc=later_time)
    assert updated_late == 1
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        row_a = conn.execute(
            "SELECT lexical_score, score_grade, rationale, scored_at "
            "FROM job_matches WHERE track_id = 'backend-py';"
        ).fetchone()
        other_after = conn.execute(
            "SELECT lexical_score FROM job_matches WHERE track_id = 'other-track';"
        ).fetchone()["lexical_score"]
        assert row_a["lexical_score"] < early_score
        assert row_a["score_grade"] == "A"
        assert row_a["rationale"] == "Keep me"
        assert row_a["scored_at"] == "2026-12-20T13:00:00Z"
        assert other_after == other_before
    finally:
        conn.close()

    rc = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "recalculate-scores",
            "--track-id",
            "backend-py",
            "--now-utc",
            later_time.isoformat(),
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["updated_matches"] == 1


def test_score_pending_matches_prioritizes_highest_lexical_score(tmp_path: Path) -> None:
    track = _weighted_track()
    _, bundle = _make_workspace(tmp_path, tracks=[track])
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    offers = [
        _make_offer("portal-a", "low", "Low role", "Some generic text", published_at=now),
        _make_offer(
            "portal-a",
            "high",
            "Backend Engineer",
            "Python FastAPI SQL microservices",
            published_at=now,
        ),
        _make_offer("portal-a", "mid", "Python role", "Python scripting", published_at=now),
    ]
    ing_cfg = bundle.config.ingestors[0]
    run_ingestion_pipeline(
        bundle, ingestors=[_FakeDetailIngestor(ing_cfg, bundle.env, offers=offers)]
    )

    # Set explicit lexical scores 15, 80, 40 to match the exact ordering requirement
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            for ext_id, score in (("low", 15.0), ("high", 80.0), ("mid", 40.0)):
                conn.execute(
                    """
                    UPDATE job_matches
                    SET lexical_score = ?
                    WHERE job_id = (SELECT id FROM jobs WHERE external_id = ?);
                    """,
                    (score, ext_id),
                )
    finally:
        conn.close()

    recorder = _RecordingHermesClient()
    scored = score_pending_matches(
        bundle,
        client=recorder,
        limit=1,
        respect_exclusion_windows=False,
        enrich_descriptions=False,
    )
    assert scored == 1
    assert [o.external_id for o in recorder.scored_offers] == ["high"]


def test_lazy_jd_enrichment_updates_db_skips_long_and_survives_errors(tmp_path: Path) -> None:
    track = _weighted_track()
    _, bundle = _make_workspace(tmp_path, tracks=[track])
    long_detail = "Detailed description with Python, FastAPI, SQL and architecture. " * 10
    assert len(long_detail) >= 250
    already_long = "Already complete offer description covering Python and SQL. " * 6
    assert len(already_long) >= 250

    offers = [
        _make_offer("portal-a", "short-ok", "Backend Engineer", "Remoto"),
        _make_offer("portal-a", "already-long", "Backend Engineer", already_long),
        _make_offer("portal-a", "short-fail", "Backend Engineer", "Remoto corto"),
    ]
    ing_cfg = bundle.config.ingestors[0]
    run_ingestion_pipeline(
        bundle, ingestors=[_FakeDetailIngestor(ing_cfg, bundle.env, offers=offers)]
    )

    detail_calls: list[str] = []

    def _detail_router(url: str) -> str | None:
        detail_calls.append(url)
        if url.endswith("short-fail"):
            raise RuntimeError("403 forbidden")
        return long_detail

    registry = IngestorRegistry()
    registry.register(
        "fake_detail",
        lambda config, env: _FakeDetailIngestor(config, env, detail_fn=_detail_router),
    )

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        ids = {
            row["external_id"]: int(row["id"])
            for row in conn.execute("SELECT id, external_id FROM jobs;").fetchall()
        }
    finally:
        conn.close()

    # Short offer gets enriched before scoring and persisted in SQLite
    recorder = _RecordingHermesClient()
    score_single_job_for_track(
        bundle,
        job_id=ids["short-ok"],
        track_id="backend-py",
        client=recorder,
        registry=registry,
    )
    assert len(recorder.scored_offers) == 1
    assert recorder.scored_offers[0].description_raw == long_detail.strip()
    assert any(u.endswith("short-ok") for u in detail_calls)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        stored_desc = conn.execute(
            "SELECT description_raw FROM jobs WHERE id = ?;", (ids["short-ok"],)
        ).fetchone()["description_raw"]
        assert stored_desc == long_detail.strip()
    finally:
        conn.close()

    # Already-long offer skips fetch_detail completely
    detail_calls.clear()
    score_single_job_for_track(
        bundle,
        job_id=ids["already-long"],
        track_id="backend-py",
        client=recorder,
        registry=registry,
    )
    assert detail_calls == []

    # Failing fetch_detail falls back silently and still scores with original text
    score_single_job_for_track(
        bundle,
        job_id=ids["short-fail"],
        track_id="backend-py",
        client=recorder,
        registry=registry,
    )
    assert any(u.endswith("short-fail") for u in detail_calls)
    assert recorder.scored_offers[-1].description_raw == "Remoto corto"


def test_list_jobs_and_digest_expose_lexical_score_and_ranking(tmp_path: Path) -> None:
    track = _weighted_track()
    _, bundle = _make_workspace(tmp_path, tracks=[track])
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    offers = [
        _make_offer("portal-a", "unscored-low", "General Role", "SQL only", published_at=now),
        _make_offer(
            "portal-a",
            "unscored-high",
            "Backend Engineer",
            "Python FastAPI SQL",
            published_at=now,
        ),
        _make_offer("portal-a", "ai-scored", "Junior Role", "Basic text", published_at=now),
    ]
    ing_cfg = bundle.config.ingestors[0]
    run_ingestion_pipeline(
        bundle, ingestors=[_FakeDetailIngestor(ing_cfg, bundle.env, offers=offers)]
    )

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                UPDATE job_matches
                SET score_grade = 'B', score_numeric = 75.0, scored_at = '2026-12-28T11:00:00Z'
                WHERE job_id = (SELECT id FROM jobs WHERE external_id = 'ai-scored');
                """
            )
    finally:
        conn.close()

    resp = list_jobs(bundle, track_id="backend-py", prefilter_only=True)
    ext_order = [item.job.external_id for item in resp.items]
    assert ext_order == ["ai-scored", "unscored-high", "unscored-low"]
    high_item = next(item for item in resp.items if item.job.external_id == "unscored-high")
    assert high_item.match is not None
    assert high_item.match.lexical_score is not None and high_item.match.lexical_score > 0
    assert high_item.match.lexical_breakdown is not None
    assert any(hit.term == "python" for hit in high_item.match.lexical_breakdown.matched_terms)

    digest = build_daily_digest(bundle, top_per_track=5)
    top_offers = digest["tracks"][0]["top_offers"]
    unscored_offer = next(o for o in top_offers if o["title"] == "Backend Engineer")
    assert unscored_offer["score_numeric"] is None
    assert unscored_offer["lexical_score"] is not None
    assert "python" in unscored_offer["top_lexical_terms"]

    msg = format_digest_telegram(digest)
    assert "léx" in msg.lower() or "lex" in msg.lower()


def test_prepare_cv_enriches_short_description_before_tailor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    track = _weighted_track()
    _, bundle = _make_workspace(tmp_path, tracks=[track])
    offer = _make_offer("portal-a", "prep-1", "Backend Engineer", "Short JD")
    ing_cfg = bundle.config.ingestors[0]
    run_ingestion_pipeline(
        bundle, ingestors=[_FakeDetailIngestor(ing_cfg, bundle.env, offers=[offer])]
    )

    enriched_text = "Comprehensive JD for Backend Engineer with Python, FastAPI and SQL. " * 6
    registry = IngestorRegistry()
    registry.register(
        "fake_detail",
        lambda config, env: _FakeDetailIngestor(config, env, detail_fn=lambda _: enriched_text),
    )

    from app.backend.cv_engine import rendercv_runner

    def _fake_render_pdf(
        draft: TailoredCvDraft, *, output_pdf_path: Path, **kwargs: object
    ) -> object:
        output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
        output_pdf_path.write_bytes(b"%PDF-1.4\n%mock\n")
        return rendercv_runner.RenderedCvArtifact(
            track_id=draft.track_id,
            pdf_path=output_pdf_path,
            form_answers=dict(draft.form_answers),
            evidence_ids_used=[],
        )

    monkeypatch.setattr(rendercv_runner, "render_validated_cv_pdf", _fake_render_pdf)

    conn: sqlite3.Connection = init_db(bundle.env.jobhunter_db_path)
    try:
        job_id = int(
            conn.execute("SELECT id FROM jobs WHERE external_id = 'prep-1';").fetchone()["id"]
        )
    finally:
        conn.close()

    recorder = _RecordingHermesClient()
    prepare_cv_for_job_and_track(
        bundle,
        job_id=job_id,
        track_id="backend-py",
        pii=PiiSettings(_env_file=None),
        client=recorder,
        registry=registry,
    )
    assert len(recorder.tailored_offers) == 1
    assert recorder.tailored_offers[0].description_raw == enriched_text.strip()
