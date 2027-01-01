from __future__ import annotations

import shutil
import stat
from pathlib import Path

import pytest

from app.backend.llm.hermes_client import build_sanitized_subprocess_env
from app.hermes.profiles import save_user_profile_yaml, update_env_vars
from app.shared.config import (
    EnvSettings,
    load_pii_for_user,
    load_user_bundle,
    load_user_contact,
    save_user_contact,
)
from app.shared.contracts import (
    CertificationEntry,
    CvSettings,
    SocialNetworkEntry,
    TailoredCertificationItem,
    TrackProfile,
    UserContactProfile,
)
from app.shared.db import DEFAULT_MIGRATIONS_DIR, apply_migrations, init_db, write_transaction


def test_certification_contracts_accept_optional_url_and_keep_backwards_compat() -> None:
    cert_legacy = CertificationEntry(
        evidence_id="EVIDENCE:CERT-1",
        name="AWS Solutions Architect",
        issuer="AWS",
        date="2025-04",
    )
    assert cert_legacy.url == ""

    cert_with_url = CertificationEntry(
        evidence_id="EVIDENCE:CERT-2",
        name="CKA",
        issuer="CNCF",
        date="2025-08",
        url="https://verify.example.test/cka-123",
    )
    assert cert_with_url.url == "https://verify.example.test/cka-123"

    tailored_legacy = TailoredCertificationItem(
        evidence_id="EVIDENCE:CERT-1",
        name="AWS Solutions Architect",
    )
    assert tailored_legacy.url == ""

    tailored_with_url = TailoredCertificationItem(
        evidence_id="EVIDENCE:CERT-2",
        name="CKA",
        url="https://verify.example.test/cka-123",
    )
    assert tailored_with_url.url == "https://verify.example.test/cka-123"


def test_track_profile_purpose_and_cv_settings_defaults() -> None:
    track_default = TrackProfile(track_id="backend-python")
    assert track_default.purpose == ""
    assert track_default.cv_settings == CvSettings()
    assert track_default.cv_settings.default_language == "es"
    assert track_default.cv_settings.underline_links is True
    assert track_default.cv_settings.max_pages == 1

    track_custom = TrackProfile(
        track_id="electronics-tech",
        purpose="Puente laboral rapido en soporte tecnico y reparacion electronica.",
        cv_settings=CvSettings(default_language="both", underline_links=False, max_pages=2),
    )
    assert "reparacion electronica" in track_custom.purpose
    assert track_custom.cv_settings.default_language == "both"
    assert track_custom.cv_settings.underline_links is False
    assert track_custom.cv_settings.max_pages == 2


def test_save_and_load_user_contact_with_0600_perms_and_env_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=data_dir / "config.yaml",
        JOBHUNTER_DB_PATH=data_dir / "jobs.sqlite",
        LLM_PROVIDER="mock",
    )
    env_file = tmp_path / ".env"
    update_env_vars(
        env_file,
        {
            "CANDIDATE_FULL_NAME": "Global Fallback",
            "CANDIDATE_EMAIL": "global@example.test",
            "CANDIDATE_LINKEDIN_URL": "https://linkedin.com/in/global-fallback",
            "USER_ALICE_CANDIDATE_FULL_NAME": "Alice Env",
            "USER_ALICE_CANDIDATE_EMAIL": "alice.env@example.test",
            "USER_ALICE_CANDIDATE_LINKEDIN_URL": "https://linkedin.com/in/alice-env",
        },
    )
    for key in (
        "CANDIDATE_FULL_NAME",
        "CANDIDATE_EMAIL",
        "CANDIDATE_PHONE",
        "CANDIDATE_LOCATION",
        "CANDIDATE_WEBSITE",
        "CANDIDATE_LINKEDIN_URL",
        "USER_ALICE_CANDIDATE_FULL_NAME",
        "USER_ALICE_CANDIDATE_EMAIL",
        "USER_ALICE_CANDIDATE_PHONE",
        "USER_ALICE_CANDIDATE_LOCATION",
        "USER_ALICE_CANDIDATE_WEBSITE",
        "USER_ALICE_CANDIDATE_LINKEDIN_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    # Without contact.yaml, load_user_contact and load_pii_for_user fall back to .env
    fallback_contact = load_user_contact(env, "alice", env_file=env_file)
    assert fallback_contact.full_name == "Alice Env"
    assert fallback_contact.email == "alice.env@example.test"
    assert fallback_contact.social_networks == [
        SocialNetworkEntry(network="LinkedIn", url_or_handle="https://linkedin.com/in/alice-env")
    ]

    fallback_pii = load_pii_for_user("alice", env_file=env_file, env=env)
    assert fallback_pii.candidate_full_name == "Alice Env"
    assert fallback_pii.candidate_linkedin_url == "https://linkedin.com/in/alice-env"
    assert fallback_pii.social_networks == [("LinkedIn", "https://linkedin.com/in/alice-env")]

    # Global fallback for another user without USER_<ID> override
    bob_pii = load_pii_for_user("bob", env_file=env_file, env=env)
    assert bob_pii.candidate_full_name == "Global Fallback"
    assert bob_pii.social_networks == [("LinkedIn", "https://linkedin.com/in/global-fallback")]

    # Saving contact.yaml writes atomically with 0o600 permissions and takes priority over .env
    new_contact = UserContactProfile(
        full_name="Alice Contact",
        email="alice.local@example.test",
        phone="+54 9 11 2233-4455",
        location="City, Country",
        website="https://alice.example.test",
        social_networks=[
            SocialNetworkEntry(network="LinkedIn", url_or_handle="https://linkedin.com/in/alice"),
            SocialNetworkEntry(network="GitHub", url_or_handle="alice-dev"),
        ],
    )
    saved_path = save_user_contact(env, "alice", new_contact)
    assert saved_path == data_dir / "users" / "alice" / "contact.yaml"
    assert saved_path.is_file()
    assert stat.S_IMODE(saved_path.stat().st_mode) == 0o600

    loaded_contact = load_user_contact(env, "alice", env_file=env_file)
    assert loaded_contact == new_contact

    loaded_pii = load_pii_for_user("alice", env_file=env_file, env=env)
    assert loaded_pii.candidate_full_name == "Alice Contact"
    assert loaded_pii.candidate_email == "alice.local@example.test"
    assert loaded_pii.candidate_phone == "+54 9 11 2233-4455"
    assert loaded_pii.candidate_location == "City, Country"
    assert loaded_pii.candidate_website == "https://alice.example.test"
    assert loaded_pii.candidate_linkedin_url == "https://linkedin.com/in/alice"
    assert loaded_pii.social_networks == [
        ("LinkedIn", "https://linkedin.com/in/alice"),
        ("GitHub", "alice-dev"),
    ]


def test_user_contact_rejects_path_traversal(tmp_path: Path) -> None:
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path / "data",
        JOBHUNTER_CONFIG_PATH=tmp_path / "data" / "config.yaml",
        JOBHUNTER_DB_PATH=tmp_path / "data" / "jobs.sqlite",
        LLM_PROVIDER="mock",
    )
    with pytest.raises(ValueError, match="user_id"):
        save_user_contact(env, "../escape", UserContactProfile(full_name="Bad"))
    with pytest.raises(ValueError, match="user_id"):
        load_user_contact(env, "../escape")


def test_contact_yaml_never_leaks_into_user_bundle_or_hermes_env(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    users_dir = data_dir / "users"
    db_path = data_dir / "jobs.sqlite"

    save_user_profile_yaml(
        {
            "schema_version": 1,
            "user_id": "candidate-a",
            "display_name": "Candidate A",
            "cv_enabled": True,
        },
        users_dir,
        db_path=db_path,
    )
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=data_dir / "config.yaml",
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )
    secret_email = "private-secret-99@example.test"
    secret_phone = "+54 9 351 999-8877"
    save_user_contact(
        env,
        "candidate-a",
        UserContactProfile(
            full_name="Private Name",
            email=secret_email,
            phone=secret_phone,
            social_networks=[SocialNetworkEntry(network="GitHub", url_or_handle="private-gh")],
        ),
    )

    bundle = load_user_bundle(env, user_id="candidate-a")
    dumped_facts = bundle.master_facts.model_dump_json()
    dumped_user = bundle.user.model_dump_json()
    assert secret_email not in dumped_facts
    assert secret_phone not in dumped_facts
    assert "private-gh" not in dumped_facts
    assert secret_email not in dumped_user

    sanitized_env = build_sanitized_subprocess_env(
        {
            "PATH": "/usr/bin",
            "CANDIDATE_EMAIL": secret_email,
            "USER_CANDIDATE_A_CANDIDATE_PHONE": secret_phone,
            "USER_CANDIDATE_A_CANDIDATE_LINKEDIN_URL": "https://linkedin.com/in/private",
        }
    )
    assert "CANDIDATE_EMAIL" not in sanitized_env
    assert "USER_CANDIDATE_A_CANDIDATE_PHONE" not in sanitized_env
    assert "USER_CANDIDATE_A_CANDIDATE_LINKEDIN_URL" not in sanitized_env
    assert sanitized_env["PATH"] == "/usr/bin"


def test_migration_004_preserves_phase7_applications_with_default_cv_variants(
    tmp_path: Path,
) -> None:
    phase7_migrations = tmp_path / "migs_phase7"
    phase7_migrations.mkdir()
    for name in ("001_initial_schema.sql", "002_lexical_score.sql", "003_users.sql"):
        shutil.copy(DEFAULT_MIGRATIONS_DIR / name, phase7_migrations / name)

    db_path = tmp_path / "phase7.sqlite"
    conn = init_db(db_path, migrations_dir=phase7_migrations)
    try:
        with write_transaction(conn):
            conn.execute(
                "INSERT INTO tracks "
                "(user_id, track_id, display_name, enabled, config_hash, updated_at) "
                "VALUES ('default', 'backend', 'Backend', 1, 'h1', '2026-12-01T00:00:00Z');"
            )
            conn.execute(
                """
                INSERT INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    description_raw, ingested_at
                )
                VALUES (
                    'src1', 'ext-1', 'hash-1', 'Backend Eng', 'Acme',
                    'https://example.test/1', 'Python FastAPI', '2026-12-01T00:00:00Z'
                );
                """
            )
            conn.execute(
                """
                INSERT INTO applications (
                    user_id, job_id, track_id, status, cv_pdf_path, notes, updated_at
                )
                VALUES (
                    'default', 1, 'backend', 'prepared', '/tmp/legacy.pdf',
                    'Phase 7 row', '2026-12-01T00:00:00Z'
                );
                """
            )

        newly_applied = apply_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)
        assert newly_applied == [
            "004_cv_variants.sql",
            "005_cv_qa_warnings.sql",
            "006_offer_chat.sql",
        ]

        row = conn.execute(
            "SELECT user_id, job_id, track_id, status, cv_pdf_path, cv_variants_json, notes "
            "FROM applications WHERE job_id = 1;"
        ).fetchone()
        assert row is not None
        assert row["status"] == "prepared"
        assert row["cv_pdf_path"] == "/tmp/legacy.pdf"
        assert row["cv_variants_json"] == "{}"
        assert row["notes"] == "Phase 7 row"
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()
