from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.pipeline import run_ingestion_pipeline
from app.hermes.profiles import (
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
)
from app.shared.config import EnvSettings, load_master_facts, load_runtime_bundle, load_tracks
from app.shared.contracts import (
    AppYamlConfig,
    CvSettings,
    FormAnswers,
    HermesConfig,
    IngestorConfig,
    JobOffer,
    LexicalScoringConfig,
    SalaryExpectation,
    TrackProfile,
    WorkMode,
)
from app.shared.db import init_db, write_transaction
from app.tests.conftest import StaticTestIngestor

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _setup_api_workspace(tmp_path: Path) -> tuple[EnvSettings, TestClient]:
    data_dir = tmp_path / "data"
    tracks_dir = data_dir / "profiles" / "tracks"
    facts_path = data_dir / "profiles" / "master_facts.yaml"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"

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
        ingestors=[
            IngestorConfig(id="portal-a", type="json_api", enabled=False, params={}),
        ],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    save_master_facts_yaml(facts.model_dump(mode="json"), facts_path)

    track = TrackProfile(
        track_id="backend-py",
        display_name="Backend Python",
        enabled=True,
        search_queries=["python developer"],
        target_roles=["Backend Engineer"],
        required_keywords=[],
        preferred_keywords=["sql"],
        dealbreakers=["unpaid"],
        locations=["Remote"],
        work_modes=[WorkMode.REMOTE],
        salary_expectation=SalaryExpectation(min=3000, currency="USD"),
        availability="Immediate",
        cv_settings=CvSettings(theme="classic", locale="en", evidence_tags=["backend"]),
        ingestors=["portal-a"],
        form_answers=FormAnswers(introduction="Backend builder focused on APIs."),
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 8.0, "rust": 2.0, "sql": 3.0},
            min_score=0.0,
        ),
    )
    save_track_profile_yaml(track.model_dump(mode="json"), tracks_dir, db_path=db_path)

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=config_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )
    bundle = load_runtime_bundle(env)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    offers = [
        JobOffer(
            source_id="portal-a",
            external_id="offer-python",
            dedup_hash=compute_dedup_hash(
                "portal-a", "Python Engineer", "Alpha", "https://example.org/p"
            ),
            title="Python Engineer",
            company="Alpha",
            url="https://example.org/p",
            location="Remote",
            work_mode=WorkMode.REMOTE,
            description_raw="Backend service built in Python and SQL.",
            published_at=now,
        ),
        JobOffer(
            source_id="portal-a",
            external_id="offer-rust",
            dedup_hash=compute_dedup_hash(
                "portal-a", "Rust Engineer", "Beta", "https://example.org/r"
            ),
            title="Rust Engineer",
            company="Beta",
            url="https://example.org/r",
            location="Remote",
            work_mode=WorkMode.REMOTE,
            description_raw="Low latency systems written in Rust.",
            published_at=now,
        ),
    ]
    run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[StaticTestIngestor("portal-a", offers)],
    )
    app = create_app(env=env)
    return env, TestClient(app)


def test_get_track_scoring_returns_config_and_404_for_missing(tmp_path: Path) -> None:
    _, client = _setup_api_workspace(tmp_path)

    res = client.get("/api/tracks/backend-py/scoring")
    assert res.status_code == 200
    body = res.json()
    assert body["track_id"] == "backend-py"
    assert body["display_name"] == "Backend Python"
    assert body["search_queries"] == ["python developer"]
    assert body["lexical_scoring"]["keyword_weights"]["python"] == 8.0
    assert body["dealbreakers"] == ["unpaid"]

    res_missing = client.get("/api/tracks/non-existent/scoring")
    assert res_missing.status_code == 404


def test_put_track_scoring_persists_yaml_recalculates_and_preserves_ai_and_metadata(
    tmp_path: Path,
) -> None:
    env, client = _setup_api_workspace(tmp_path)

    # Seed an LLM score on offer-python to verify PUT does NOT overwrite AI columns
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                UPDATE job_matches
                SET score_grade = 'A',
                    score_numeric = 91.0,
                    rationale = 'AI rationale preserved',
                    scored_at = '2026-12-28T10:00:00Z'
                WHERE job_id = (SELECT id FROM jobs WHERE external_id = 'offer-python');
                """
            )
    finally:
        conn.close()

    # Verify initial unscored order (python scored by AI is first; test unscored reorder cleanly)
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                UPDATE job_matches
                SET score_grade = NULL, score_numeric = NULL, scored_at = NULL
                WHERE job_id = (SELECT id FROM jobs WHERE external_id = 'offer-python');
                """
            )
    finally:
        conn.close()
    before = client.get("/api/jobs?track_id=backend-py").json()["items"]
    assert [i["job"]["external_id"] for i in before] == ["offer-python", "offer-rust"]

    # Put LLM score back on offer-rust so we can assert AI preservation across PUT too
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                UPDATE job_matches
                SET score_grade = 'B',
                    score_numeric = 78.0,
                    rationale = 'Keep AI',
                    scored_at = '2026-12-28T11:00:00Z'
                WHERE job_id = (SELECT id FROM jobs WHERE external_id = 'offer-rust');
                """
            )
    finally:
        conn.close()

    payload = {
        "search_queries": ["rust systems", "python backend"],
        "target_roles": ["Systems Engineer"],
        "required_keywords": [],
        "preferred_keywords": ["sql"],
        "dealbreakers": ["unpaid", "commission only"],
        "locations": ["Remote"],
        "lexical_scoring": {
            "keyword_weights": {"rust": 15.0, "python": 2.0, "sql": 1.0},
            "min_score": 0.0,
            "enforce_locations": False,
            "required_keywords_mode": "any",
        },
    }
    res = client.put("/api/tracks/backend-py/scoring", json=payload)
    assert res.status_code == 200
    body = res.json()
    assert body["recalculated_matches"] == 2
    assert body["config"]["search_queries"] == ["rust systems", "python backend"]
    assert body["config"]["lexical_scoring"]["keyword_weights"]["rust"] == 15.0

    # Untouched track fields survive atomic YAML rewrite
    bundle = load_runtime_bundle(env)
    saved_track = load_tracks(Path(bundle.config.app.tracks_dir))["backend-py"]
    assert saved_track.enabled is True
    assert saved_track.cv_settings.theme == "classic"
    assert saved_track.cv_settings.evidence_tags == ["backend"]
    assert saved_track.salary_expectation.min == 3000
    assert saved_track.ingestors == ["portal-a"]
    assert saved_track.form_answers.introduction == "Backend builder focused on APIs."

    # AI columns on offer-rust remain untouched while lexical_score reflects new weight
    conn = init_db(env.jobhunter_db_path)
    try:
        rust_row = conn.execute(
            """
            SELECT jm.lexical_score, jm.score_grade, jm.score_numeric, jm.rationale, jm.scored_at
            FROM job_matches AS jm
            JOIN jobs AS j ON j.id = jm.job_id
            WHERE j.external_id = 'offer-rust';
            """
        ).fetchone()
        assert rust_row["score_grade"] == "B"
        assert rust_row["score_numeric"] == 78.0
        assert rust_row["rationale"] == "Keep AI"
        assert rust_row["scored_at"] == "2026-12-28T11:00:00Z"
        assert rust_row["lexical_score"] >= 15.0
    finally:
        conn.close()

    # Now clear AI score on offer-rust to verify pure lexical reordering
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                "UPDATE job_matches SET score_grade = NULL, score_numeric = NULL, scored_at = NULL;"
            )
    finally:
        conn.close()
    after = client.get("/api/jobs?track_id=backend-py").json()["items"]
    assert [i["job"]["external_id"] for i in after] == ["offer-rust", "offer-python"]
    rust_terms = [t["term"] for t in after[0]["match"]["lexical_breakdown"]["matched_terms"]]
    assert "rust" in rust_terms


def test_put_track_scoring_rejects_pii_and_invalid_weights(tmp_path: Path) -> None:
    _, client = _setup_api_workspace(tmp_path)

    base_payload = {
        "search_queries": ["python developer"],
        "target_roles": ["Backend Engineer"],
        "required_keywords": [],
        "preferred_keywords": [],
        "dealbreakers": [],
        "locations": ["Remote"],
        "lexical_scoring": {"keyword_weights": {"python": 5.0}},
    }

    # Email PII rejected with 422
    pii_email = {**base_payload, "search_queries": ["contact me at secret@example.org"]}
    assert client.put("/api/tracks/backend-py/scoring", json=pii_email).status_code == 422

    # Phone PII rejected with 422
    pii_phone = {**base_payload, "dealbreakers": ["call +54 9 11 5555-1234"]}
    assert client.put("/api/tracks/backend-py/scoring", json=pii_phone).status_code == 422

    # Zero weight rejected with 422
    zero_weight = {**base_payload, "lexical_scoring": {"keyword_weights": {"python": 0.0}}}
    assert client.put("/api/tracks/backend-py/scoring", json=zero_weight).status_code == 422

    # Out-of-range weight rejected with 422
    huge_weight = {**base_payload, "lexical_scoring": {"keyword_weights": {"python": 25.0}}}
    assert client.put("/api/tracks/backend-py/scoring", json=huge_weight).status_code == 422

    # Missing track returns 404
    assert client.put("/api/tracks/does-not-exist/scoring", json=base_payload).status_code == 404
