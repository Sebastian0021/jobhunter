"""Hermes Agent headless adapter backed by OpenCode Go (opencode-go) or deterministic mock."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.backend.ingestors import IngestorRegistry
from app.backend.ingestors.enrichment import enrich_job_description_in_db
from app.shared.config import (
    USER_PII_ENV_KEY_RE,
    EnvSettings,
    RuntimeBundle,
    load_runtime_bundle,
)
from app.shared.contracts import (
    FORBIDDEN_FAST_MODEL_RE,
    AtsScoreOutput,
    HermesConfig,
    JobOffer,
    MasterFacts,
    ModelTaskRole,
    SchedulerConfig,
    ScoreGrade,
    TailoredCertificationItem,
    TailoredCvDraft,
    TailoredEducationItem,
    TailoredExperienceItem,
    TailoredLanguageItem,
    TailoredProjectItem,
    TailoredSkillGroup,
    TailoredTextClaim,
    TrackProfile,
    WorkMode,
)
from app.shared.db import init_db, write_transaction

DEFAULT_SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"
FORBIDDEN_CLI_BASENAMES = frozenset({"agy", "antigravity"})
SCRUBBED_ENV_EXACT = frozenset(
    {
        "IMAP_PASSWORD",
        "IMAP_USER",
        "TELEGRAM_BOT_TOKEN",
        "APIFY_API_TOKEN",
        "HEALTHCHECKS_PING_URL",
    }
)
WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]


class LlmPolicyError(RuntimeError):
    """Raised when an invocation violates ToS, Fast-model bans, or quiet-hour policies."""


class UtcExclusionWindowError(LlmPolicyError):
    """Raised when a scheduled background task falls inside a configured UTC exclusion window."""


class HermesExecutionError(RuntimeError):
    """Raised when Hermes CLI exits non-zero, times out, or returns unparseable JSON."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_iso_now() -> str:
    return _utc_now().isoformat().replace("+00:00", "Z")


def is_in_excluded_utc_window(now_utc: datetime, scheduler: SchedulerConfig) -> bool:
    """Return True if now_utc falls inside any user-configured UTC exclusion window."""
    if not scheduler.excluded_utc_windows:
        return False
    dt = now_utc.astimezone(UTC) if now_utc.tzinfo is not None else now_utc.replace(tzinfo=UTC)
    day_name = WEEKDAY_NAMES[dt.weekday()]
    hhmm = dt.strftime("%H:%M")
    return any(
        day_name in window.days and window.start_utc <= hhmm < window.end_utc
        for window in scheduler.excluded_utc_windows
    )


def build_sanitized_subprocess_env(
    source_env: Mapping[str, str] | None = None,
    *,
    opencode_go_api_key: str = "",
) -> dict[str, str]:
    """Strip CANDIDATE_* / USER_*_CANDIDATE_* PII and unrelated secrets; keep Hermes env."""
    raw = os.environ if source_env is None else source_env
    cleaned: dict[str, str] = {}
    for key, value in raw.items():
        upper_key = key.upper()
        if upper_key.startswith("CANDIDATE_") or USER_PII_ENV_KEY_RE.match(upper_key):
            continue
        if upper_key in SCRUBBED_ENV_EXACT:
            continue
        cleaned[key] = value
    if opencode_go_api_key.strip() and "OPENCODE_GO_API_KEY" not in cleaned:
        cleaned["OPENCODE_GO_API_KEY"] = opencode_go_api_key.strip()
    return cleaned


def load_production_skill(skill_slug: str, skills_dir: Path = DEFAULT_SKILLS_DIR) -> str:
    """Load an authoritative production SKILL.md instruction file from app/skills/."""
    skill_path = skills_dir / skill_slug / "SKILL.md"
    if not skill_path.is_file():
        msg = f"Production skill file not found: {skill_path}"
        raise FileNotFoundError(msg)
    return skill_path.read_text(encoding="utf-8").strip()


def extract_json_object(raw_output: str) -> dict[str, Any]:
    """Extract a JSON object from Hermes quiet output (raw JSON, fenced block, or trailing JSON)."""
    stripped = raw_output.strip()
    if not stripped:
        msg = "Hermes returned empty output when a JSON object was expected"
        raise HermesExecutionError(msg)

    fenced = JSON_FENCE_RE.search(stripped)
    candidates: list[str] = []
    if fenced:
        candidates.append(fenced.group(1))
    candidates.append(stripped)

    first_brace = stripped.find("{")
    last_brace = stripped.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(stripped[first_brace : last_brace + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    preview = stripped[:240]
    msg = f"Could not parse JSON object from Hermes output: {preview!r}"
    raise HermesExecutionError(msg)


def _tags_allowed(entry_tags: list[str], track_tags: list[str]) -> bool:
    if not track_tags or not entry_tags:
        return True
    allowed = {t.strip().lower() for t in track_tags if t.strip()}
    present = {t.strip().lower() for t in entry_tags if t.strip()}
    return bool(allowed & present)


def filter_facts_for_track(master_facts: MasterFacts, track: TrackProfile) -> MasterFacts:
    """Scope MasterFacts by track.cv_settings.evidence_tags and excluded_evidence_ids."""
    allowed_tags = track.cv_settings.evidence_tags
    excluded_ids = set(track.cv_settings.excluded_evidence_ids)
    if not allowed_tags and not excluded_ids:
        return master_facts

    def _keep_highlights(entry: Any) -> Any:
        if not excluded_ids or not any(hl.evidence_id in excluded_ids for hl in entry.highlights):
            return entry
        return entry.model_copy(
            update={
                "highlights": [hl for hl in entry.highlights if hl.evidence_id not in excluded_ids]
            }
        )

    return MasterFacts(
        schema_version=master_facts.schema_version,
        summary_facts=[
            item
            for item in master_facts.summary_facts
            if item.evidence_id not in excluded_ids and _tags_allowed(item.tags, allowed_tags)
        ],
        experience=[
            _keep_highlights(item)
            for item in master_facts.experience
            if item.evidence_id not in excluded_ids and _tags_allowed(item.tags, allowed_tags)
        ],
        education=[
            item
            for item in master_facts.education
            if item.evidence_id not in excluded_ids and _tags_allowed(item.tags, allowed_tags)
        ],
        skills=[
            item
            for item in master_facts.skills
            if item.evidence_id not in excluded_ids and _tags_allowed(item.tags, allowed_tags)
        ],
        certifications=[
            item
            for item in master_facts.certifications
            if item.evidence_id not in excluded_ids and _tags_allowed(item.tags, allowed_tags)
        ],
        languages=[item for item in master_facts.languages if item.evidence_id not in excluded_ids],
        projects=[
            _keep_highlights(item)
            for item in master_facts.projects
            if item.evidence_id not in excluded_ids and _tags_allowed(item.tags, allowed_tags)
        ],
    )


def _mock_score_offer(
    offer: JobOffer,
    track: TrackProfile,
    scoped_facts: MasterFacts,
) -> AtsScoreOutput:
    haystack = f"{offer.title}\n{offer.description_raw}".lower()
    for dealbreaker in track.dealbreakers:
        if dealbreaker.strip() and dealbreaker.strip().lower() in haystack:
            return AtsScoreOutput(
                score_grade=ScoreGrade.F,
                score_numeric=15.0,
                ats_keywords_matched=[],
                ats_keywords_missing=list(track.required_keywords),
                rationale=f"Dealbreaker detected in offer: {dealbreaker}",
            )

    keywords: list[str] = []
    seen: set[str] = set()
    for kw in [*track.required_keywords, *track.preferred_keywords]:
        norm = kw.strip().lower()
        if norm and norm not in seen:
            seen.add(norm)
            keywords.append(kw.strip())
    for group in scoped_facts.skills:
        for item in group.items:
            norm = item.strip().lower()
            if norm and norm not in seen:
                seen.add(norm)
                keywords.append(item.strip())

    matched = [kw for kw in keywords if kw.lower() in haystack]
    missing = [kw for kw in keywords if kw.lower() not in haystack]

    ratio = (len(matched) / len(keywords)) if keywords else 0.75
    role_bonus = (
        10.0
        if any(role.strip().lower() in offer.title.lower() for role in track.target_roles if role)
        else 0.0
    )
    numeric = min(100.0, round(45.0 + ratio * 45.0 + role_bonus, 1))

    if numeric >= 85.0:
        grade = ScoreGrade.A
    elif numeric >= 70.0:
        grade = ScoreGrade.B
    elif numeric >= 55.0:
        grade = ScoreGrade.C
    elif numeric >= 40.0:
        grade = ScoreGrade.D
    else:
        grade = ScoreGrade.F

    return AtsScoreOutput(
        score_grade=grade,
        score_numeric=numeric,
        ats_keywords_matched=matched,
        ats_keywords_missing=missing,
        rationale=(
            f"Deterministic mock evaluation for track '{track.track_id}': "
            f"{len(matched)}/{len(keywords)} tracked skills/keywords matched."
        ),
    )


def _mock_tailor_cv(
    offer: JobOffer,
    track: TrackProfile,
    scoped_facts: MasterFacts,
    *,
    target_language: Literal["es", "en"] = "es",
) -> TailoredCvDraft:
    headline = ""
    if track.target_roles:
        for role in track.target_roles:
            if role.strip().lower() in offer.title.lower():
                headline = role.strip()
                break
        if not headline:
            headline = track.target_roles[0].strip()
    elif scoped_facts.experience:
        headline = scoped_facts.experience[0].role
    else:
        headline = "Perfil Profesional" if target_language == "es" else "Professional Profile"

    form_answers = {
        key: val
        for key, val in (
            ("introduction", track.form_answers.introduction),
            ("salary_note", track.form_answers.salary_note),
            ("availability_note", track.form_answers.availability_note),
        )
        if val.strip()
    }

    return TailoredCvDraft(
        track_id=track.track_id,
        headline=headline,
        summary=[
            TailoredTextClaim(evidence_id=item.evidence_id, text=item.statement)
            for item in scoped_facts.summary_facts
        ],
        experience=[
            TailoredExperienceItem(
                evidence_id=exp.evidence_id,
                organization=exp.organization,
                role=exp.role,
                start_date=exp.start_date,
                end_date=exp.end_date,
                location=exp.location,
                highlights=[
                    TailoredTextClaim(evidence_id=hl.evidence_id, text=hl.text)
                    for hl in exp.highlights
                ],
            )
            for exp in scoped_facts.experience
        ],
        projects=[
            TailoredProjectItem(
                evidence_id=proj.evidence_id,
                name=proj.name,
                summary=proj.summary,
                url=proj.url,
                highlights=[
                    TailoredTextClaim(evidence_id=hl.evidence_id, text=hl.text)
                    for hl in proj.highlights
                ],
            )
            for proj in scoped_facts.projects
        ],
        education=[
            TailoredEducationItem(
                evidence_id=edu.evidence_id,
                institution=edu.institution,
                degree=edu.degree,
                area=edu.area,
                start_date=edu.start_date,
                end_date=edu.end_date,
            )
            for edu in scoped_facts.education
        ],
        skills=[
            TailoredSkillGroup(
                evidence_id=grp.evidence_id,
                category=grp.category,
                items=list(grp.items),
            )
            for grp in scoped_facts.skills
        ],
        certifications=[
            TailoredCertificationItem(
                evidence_id=cert.evidence_id,
                name=cert.name,
                issuer=cert.issuer,
                date=cert.date,
                url=cert.url,
            )
            for cert in scoped_facts.certifications
        ],
        languages=[
            TailoredLanguageItem(
                evidence_id=lang.evidence_id,
                language=lang.language,
                proficiency=lang.proficiency,
            )
            for lang in scoped_facts.languages
        ],
        form_answers=form_answers,
    )


class HermesClient:
    """Headless Hermes Agent client using OpenCode Go subscription (or offline mock)."""

    def __init__(
        self,
        *,
        config: HermesConfig | None = None,
        scheduler: SchedulerConfig | None = None,
        hermes_bin: str = "hermes",
        env_provider_override: Literal["hermes", "mock"] | None = None,
        opencode_go_api_key: str = "",
        skills_dir: Path = DEFAULT_SKILLS_DIR,
        runner: SubprocessRunner | None = None,
    ) -> None:
        self.config = config or HermesConfig()
        self.scheduler = scheduler or SchedulerConfig()
        self.hermes_bin = hermes_bin.strip() or "hermes"
        self._assert_allowed_binary(self.hermes_bin)
        self.effective_provider: Literal["hermes", "mock"] = (
            "mock"
            if (env_provider_override == "mock" or self.config.provider == "mock")
            else "hermes"
        )
        self.opencode_go_api_key = opencode_go_api_key
        self.skills_dir = skills_dir
        self._runner: SubprocessRunner = runner or subprocess.run

    @staticmethod
    def _assert_allowed_binary(binary: str) -> None:
        stem = Path(binary).name.lower()
        for suffix in (".exe", ".cmd", ".bat", ".sh"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        if stem in FORBIDDEN_CLI_BASENAMES:
            msg = f"Forbidden CLI binary {binary!r} blocked per ToS §6"
            raise LlmPolicyError(msg)

    def resolve_model(self, role: ModelTaskRole) -> str:
        model_id = self.config.models.for_role(role).strip()
        if not model_id or FORBIDDEN_FAST_MODEL_RE.search(model_id):
            msg = f"Forbidden or empty Fast model configured for {role.value}: {model_id!r}"
            raise LlmPolicyError(msg)
        return model_id

    def _check_quiet_window(
        self,
        *,
        respect_exclusion_windows: bool,
        now_utc: datetime | None,
    ) -> None:
        if not respect_exclusion_windows:
            return
        current = now_utc or _utc_now()
        if is_in_excluded_utc_window(current, self.scheduler):
            msg = f"Execution deferred due to active UTC exclusion window at {current.isoformat()}"
            raise UtcExclusionWindowError(msg)

    def run_json_task(
        self,
        role: ModelTaskRole,
        prompt: str,
        *,
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Run a one-shot headless Hermes query via opencode-go and return parsed JSON."""
        self._check_quiet_window(
            respect_exclusion_windows=respect_exclusion_windows,
            now_utc=now_utc,
        )
        model_id = self.resolve_model(role)
        if self.effective_provider == "mock":
            msg = "run_json_task requires provider='hermes' or use high-level score_offer/tailor_cv"
            raise HermesExecutionError(msg)

        argv = [
            self.hermes_bin,
            "chat",
            "--provider",
            self.config.model_provider,
            "--model",
            model_id,
            "--quiet",
            "-q",
            prompt,
        ]
        child_env = build_sanitized_subprocess_env(
            opencode_go_api_key=self.opencode_go_api_key,
        )
        try:
            completed = self._runner(
                argv,
                env=child_env,
                timeout=self.config.timeout_seconds,
                capture_output=True,
                text=True,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            msg = f"Hermes timed out after {self.config.timeout_seconds}s for role {role.value}"
            raise HermesExecutionError(msg) from exc
        except OSError as exc:
            msg = f"Failed to invoke Hermes binary {self.hermes_bin!r}: {exc}"
            raise HermesExecutionError(msg) from exc

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[:400]
            msg = f"Hermes exited with code {completed.returncode}: {detail}"
            raise HermesExecutionError(msg)

        return extract_json_object(completed.stdout)

    def _build_skill_prompt(
        self,
        skill_slug: str,
        offer: JobOffer,
        track: TrackProfile,
        scoped_facts: MasterFacts,
        *,
        target_language: Literal["es", "en"] | None = None,
    ) -> str:
        skill_instructions = load_production_skill(skill_slug, self.skills_dir)
        context_payload: dict[str, Any] = {
            "job_offer": offer.model_dump(mode="json", exclude={"raw_payload"}),
            "track_profile": track.model_dump(mode="json"),
            "master_facts": scoped_facts.model_dump(mode="json"),
        }
        if target_language is not None or skill_slug == "cv-tailor-rendercv":
            resolved_lang: Literal["es", "en"] = (
                target_language
                if target_language is not None
                else ("en" if track.cv_settings.default_language == "en" else "es")
            )
            context_payload["target_language"] = resolved_lang
            context_payload["max_pages"] = track.cv_settings.max_pages
        serialized = json.dumps(context_payload, ensure_ascii=False, indent=2)
        return (
            f"{skill_instructions}\n\n"
            f"## Contexto de entrada (JSON libre de PII)\n"
            f"```json\n{serialized}\n```\n"
        )

    def score_offer(
        self,
        offer: JobOffer,
        track: TrackProfile,
        master_facts: MasterFacts,
        *,
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> AtsScoreOutput:
        """Score a prefiltered JobOffer against a dynamic TrackProfile and MasterFacts (no PII)."""
        self._check_quiet_window(
            respect_exclusion_windows=respect_exclusion_windows,
            now_utc=now_utc,
        )
        scoped_facts = filter_facts_for_track(master_facts, track)
        if self.effective_provider == "mock":
            return _mock_score_offer(offer, track, scoped_facts)

        prompt = self._build_skill_prompt("ats-scorer", offer, track, scoped_facts)
        raw_result = self.run_json_task(
            ModelTaskRole.SCORING,
            prompt,
            respect_exclusion_windows=False,
        )
        return AtsScoreOutput.model_validate(raw_result)

    def tailor_cv(
        self,
        offer: JobOffer,
        track: TrackProfile,
        master_facts: MasterFacts,
        *,
        target_language: Literal["es", "en"] = "es",
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> TailoredCvDraft:
        """Generate an evidence-bound TailoredCvDraft (zero PII) via Hermes + OpenCode Go."""
        self._check_quiet_window(
            respect_exclusion_windows=respect_exclusion_windows,
            now_utc=now_utc,
        )
        scoped_facts = filter_facts_for_track(master_facts, track)
        if self.effective_provider == "mock":
            return _mock_tailor_cv(
                offer,
                track,
                scoped_facts,
                target_language=target_language,
            )

        prompt = self._build_skill_prompt(
            "cv-tailor-rendercv",
            offer,
            track,
            scoped_facts,
            target_language=target_language,
        )
        raw_result = self.run_json_task(
            ModelTaskRole.TAILORING,
            prompt,
            respect_exclusion_windows=False,
        )
        return TailoredCvDraft.model_validate(raw_result)

    @classmethod
    def from_bundle(
        cls,
        bundle: RuntimeBundle,
        *,
        runner: SubprocessRunner | None = None,
    ) -> HermesClient:
        return cls(
            config=bundle.config.hermes,
            scheduler=bundle.config.scheduler,
            hermes_bin=bundle.env.hermes_bin,
            env_provider_override=bundle.env.llm_provider,
            opencode_go_api_key=bundle.env.opencode_go_api_key,
            runner=runner,
        )


def _parse_optional_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    parsed = datetime.fromisoformat(normalized)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def row_to_job_offer(row: Any) -> JobOffer:
    work_mode = WorkMode(row["work_mode"]) if row["work_mode"] else None
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    published_at = _parse_optional_iso_dt(row["published_at"]) if "published_at" in keys else None
    return JobOffer(
        source_id=row["source_id"],
        external_id=row["external_id"],
        dedup_hash=row["dedup_hash"],
        title=row["title"],
        company=row["company"],
        url=row["url"],
        location=row["location"],
        work_mode=work_mode,
        salary_min=row["salary_min"],
        salary_max=row["salary_max"],
        currency=row["currency"],
        description_raw=row["description_raw"],
        published_at=published_at,
    )


def score_pending_matches(
    bundle: RuntimeBundle,
    *,
    client: HermesClient | None = None,
    limit: int = 50,
    respect_exclusion_windows: bool = True,
    now_utc: datetime | None = None,
    enrich_descriptions: bool = True,
    registry: IngestorRegistry | None = None,
) -> int:
    """Score pending prefiltered job_matches via Hermes strictly outside SQLite transactions."""
    active_client = client or HermesClient.from_bundle(bundle)
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        pending_rows = conn.execute(
            """
            SELECT
                jm.id AS match_id,
                jm.track_id,
                j.id AS job_id,
                j.source_id,
                j.external_id,
                j.dedup_hash,
                j.title,
                j.company,
                j.url,
                j.location,
                j.work_mode,
                j.salary_min,
                j.salary_max,
                j.currency,
                j.description_raw,
                j.published_at
            FROM job_matches AS jm
            JOIN jobs AS j ON j.id = jm.job_id
            WHERE jm.user_id = ? AND jm.prefilter_passed = 1 AND jm.scored_at IS NULL
            ORDER BY COALESCE(jm.lexical_score, 0) DESC, j.published_at DESC, jm.id DESC
            LIMIT ?;
            """,
            (bundle.user.user_id, limit),
        ).fetchall()

        scored = 0
        for row in pending_rows:
            track = bundle.tracks.get(row["track_id"])
            if track is None or not track.enabled:
                continue
            offer = row_to_job_offer(row)

            # Invariant: never hold an open SQLite transaction while fetching details or running LLM
            assert not conn.in_transaction
            if enrich_descriptions:
                offer = enrich_job_description_in_db(
                    bundle,
                    job_id=int(row["job_id"]),
                    offer=offer,
                    registry=registry,
                )
            score_out = active_client.score_offer(
                offer,
                track,
                bundle.master_facts,
                respect_exclusion_windows=respect_exclusion_windows,
                now_utc=now_utc,
            )
            scored_at = _utc_iso_now()
            with write_transaction(conn):
                conn.execute(
                    """
                    UPDATE job_matches
                    SET score_grade = ?,
                        score_numeric = ?,
                        ats_keywords_matched_json = ?,
                        ats_keywords_missing_json = ?,
                        rationale = ?,
                        scored_at = ?
                    WHERE id = ?;
                    """,
                    (
                        score_out.score_grade.value,
                        score_out.score_numeric,
                        json.dumps(score_out.ats_keywords_matched, ensure_ascii=False),
                        json.dumps(score_out.ats_keywords_missing, ensure_ascii=False),
                        score_out.rationale,
                        scored_at,
                        int(row["match_id"]),
                    ),
                )
            scored += 1
        return scored
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score pending prefiltered offers via Hermes")
    parser.add_argument("--limit", type=int, default=50, help="Maximum pending matches to score")
    parser.add_argument("--config", type=Path, default=None, help="Optional config.yaml path")
    args = parser.parse_args(argv)

    env = EnvSettings()
    if args.config is not None:
        env = env.model_copy(update={"jobhunter_config_path": args.config})
    bundle = load_runtime_bundle(env)
    count = score_pending_matches(bundle, limit=args.limit)
    print(json.dumps({"scored_matches": count}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
