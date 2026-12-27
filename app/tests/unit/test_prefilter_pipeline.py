import json
from pathlib import Path

import pytest

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash
from app.backend.pipeline import main as pipeline_main
from app.backend.pipeline import run_ingestion_pipeline
from app.backend.prefilter import evaluate_offer_for_track
from app.shared.config import (
    EnvSettings,
    RuntimeBundle,
    load_app_config,
    load_master_facts,
    load_tracks,
)
from app.shared.contracts import (
    AppYamlConfig,
    IngestorConfig,
    JobOffer,
    MasterFacts,
    ScraperRunStatus,
    WorkMode,
)
from app.shared.db import connect_db

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


class StaticIngestor(BaseIngestor):
    def __init__(self, ingestor_id: str, offers: list[JobOffer]) -> None:
        super().__init__(
            config=IngestorConfig(id=ingestor_id, type="json_api", enabled=True),
            env=EnvSettings(_env_file=None),
        )
        self._offers = offers

    def fetch(self) -> list[JobOffer]:
        return list(self._offers)


class FailingIngestor(BaseIngestor):
    def __init__(self, ingestor_id: str) -> None:
        super().__init__(
            config=IngestorConfig(id=ingestor_id, type="json_api", enabled=True),
            env=EnvSettings(_env_file=None),
        )

    def fetch(self) -> list[JobOffer]:
        raise RuntimeError("upstream portal timeout")


def _make_offer(
    source_id: str,
    external_id: str,
    title: str,
    company: str,
    description: str,
    work_mode: WorkMode | None = None,
) -> JobOffer:
    url = f"https://jobs.example.test/{source_id}/{external_id}"
    return JobOffer(
        source_id=source_id,
        external_id=external_id,
        dedup_hash=compute_dedup_hash(source_id, title, company, url),
        title=title,
        company=company,
        url=url,
        work_mode=work_mode,
        description_raw=description,
    )


def test_prefilter_separates_heterogeneous_tracks_and_enforces_dealbreakers() -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    tech = tracks["backend-systems"]
    hosp = tracks["hospitality-frontdesk"]

    tech_offer = _make_offer(
        "public-json-api",
        "t1",
        "Backend Engineer",
        "Northstar",
        "Build Python and SQL APIs with FastAPI and Docker.",
        work_mode=WorkMode.REMOTE,
    )
    hosp_offer = _make_offer(
        "imap-alerts",
        "h1",
        "Front Desk Coordinator",
        "Harborview",
        "Bilingual reception and guest reservations support.",
        work_mode=WorkMode.ONSITE,
    )
    bad_tech_offer = _make_offer(
        "public-json-api",
        "t2",
        "Backend Engineer",
        "Sketchy Co",
        "Unpaid internship using Python and SQL.",
        work_mode=WorkMode.REMOTE,
    )

    tech_res = evaluate_offer_for_track(tech_offer, tech)
    assert tech_res.passed is True
    assert tech_res.lexical_score == 100.0
    assert evaluate_offer_for_track(tech_offer, hosp).passed is False

    hosp_res = evaluate_offer_for_track(hosp_offer, hosp)
    assert hosp_res.passed is True
    assert evaluate_offer_for_track(hosp_offer, tech).passed is False

    dealbreaker_res = evaluate_offer_for_track(bad_tech_offer, tech)
    assert dealbreaker_res.passed is False
    assert dealbreaker_res.reason.startswith("dealbreaker:")


def test_pipeline_deduplicates_logs_health_and_handles_zero_and_errors(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.sqlite"
    env = EnvSettings(_env_file=None, JOBHUNTER_DB_PATH=db_path)
    bundle = RuntimeBundle(
        env=env,
        config=load_app_config(FIXTURES_DIR / "config.yaml"),
        master_facts=load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml"),
        tracks=load_tracks(FIXTURES_DIR / "profiles" / "tracks"),
    )

    offers = [
        _make_offer(
            "public-json-api",
            "t1",
            "Backend Engineer",
            "Northstar",
            "Python SQL FastAPI",
            work_mode=WorkMode.REMOTE,
        ),
        _make_offer(
            "public-json-api",
            "t1-dup",
            "Backend Engineer",
            "Northstar",
            "Python SQL FastAPI",
            work_mode=WorkMode.REMOTE,
        ),
    ]
    # Make second offer share the exact same URL -> same dedup_hash
    offers[1] = offers[1].model_copy(
        update={"url": offers[0].url, "dedup_hash": offers[0].dedup_hash}
    )

    ingestors = [
        StaticIngestor("public-json-api", offers),
        StaticIngestor("empty-portal", []),
        FailingIngestor("broken-portal"),
    ]

    first = run_ingestion_pipeline(bundle, ingestors=ingestors)
    assert first.total_fetched == 2
    assert first.total_new == 1
    statuses = {r.ingestor_id: r.status for r in first.runs}
    assert statuses == {
        "public-json-api": ScraperRunStatus.SUCCESS.value,
        "empty-portal": ScraperRunStatus.ZERO_RESULTS.value,
        "broken-portal": ScraperRunStatus.ERROR.value,
    }

    # Second run must deduplicate cleanly (0 new jobs)
    second = run_ingestion_pipeline(bundle, ingestors=[StaticIngestor("public-json-api", offers)])
    assert second.total_new == 0

    conn = connect_db(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM scraper_runs").fetchone()[0] == 4
        matches = conn.execute("SELECT track_id, prefilter_passed FROM job_matches").fetchall()
        assert [(m["track_id"], m["prefilter_passed"]) for m in matches] == [("backend-systems", 1)]
    finally:
        conn.close()


def test_pipeline_dry_run_never_touches_sqlite_and_works_with_zero_tracks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "never_created.sqlite"
    bundle = RuntimeBundle(
        env=EnvSettings(_env_file=None, JOBHUNTER_DB_PATH=db_path),
        config=AppYamlConfig(),
        master_facts=MasterFacts(),
        tracks={},
    )
    offer = _make_offer("public-json-api", "j1", "Any Role", "Any Co", "Description")
    report = run_ingestion_pipeline(
        bundle,
        dry_run=True,
        ingestors=[StaticIngestor("public-json-api", [offer])],
    )
    assert report.dry_run is True
    assert report.tracks_active == 0
    assert report.total_new == 1
    assert not db_path.exists()

    # Also verify CLI --dry-run runs cleanly on a blank config
    blank_cfg = tmp_path / "config.yaml"
    blank_cfg.write_text("schema_version: 1\n", encoding="utf-8")
    exit_code = pipeline_main(["--dry-run", "--config", str(blank_cfg)])
    assert exit_code == 0
    cli_json = json.loads(capsys.readouterr().out)
    assert cli_json["dry_run"] is True
    assert cli_json["tracks_active"] == 0
