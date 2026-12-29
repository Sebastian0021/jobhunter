"""Deterministic fail-closed anti-hallucination CV gate executed prior to RenderCV."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from app.backend.llm.hermes_client import filter_facts_for_track
from app.shared.config import load_master_facts
from app.shared.contracts import (
    ExperienceHighlight,
    MasterFacts,
    TailoredCvDraft,
    TailoredTextClaim,
    TrackProfile,
)

EMAIL_PII_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_PII_RE = re.compile(r"(?<!\w)\+\d[\d\s().-]{7,}\d(?!\w)")
NUMERIC_TOKEN_RE = re.compile(r"[A-Za-z$€£¥]*\d+(?:[.,:/-]\d+)*[%+xXkKmMbB]*")


@dataclass(frozen=True)
class QaViolation:
    code: str
    field_path: str
    message: str


@dataclass(frozen=True)
class QaGateReport:
    passed: bool
    violations: list[QaViolation]

    def to_json(self) -> str:
        return json.dumps(
            {
                "passed": self.passed,
                "violations": [asdict(v) for v in self.violations],
            },
            ensure_ascii=False,
            indent=2,
        )


class CvHallucinationError(ValueError):
    """Fail-closed error raised when a tailored CV draft violates master_facts boundaries."""

    def __init__(self, violations: list[QaViolation]) -> None:
        self.violations = list(violations)
        summary = "; ".join(f"[{v.code}] {v.field_path}: {v.message}" for v in self.violations)
        super().__init__(f"CV anti-hallucination gate failed ({len(self.violations)}): {summary}")


def _norm_ws(value: str) -> str:
    return " ".join(value.split())


def extract_numeric_tokens(text: str) -> set[str]:
    """Extract normalized digit-bearing tokens (e.g. '35%', 'p95', '80+', '$18m', '2022-03')."""
    tokens: set[str] = set()
    for raw in NUMERIC_TOKEN_RE.findall(text):
        cleaned = raw.strip(".,:;()[]{}").lower()
        if cleaned:
            tokens.add(cleaned)
    return tokens


def _check_no_pii(text: str, field_path: str, violations: list[QaViolation]) -> None:
    if not text:
        return
    if EMAIL_PII_RE.search(text):
        violations.append(
            QaViolation(
                code="PII_LEAK_DETECTED",
                field_path=field_path,
                message="Email pattern detected inside non-PII CV draft.",
            )
        )
    if PHONE_PII_RE.search(text):
        violations.append(
            QaViolation(
                code="PII_LEAK_DETECTED",
                field_path=field_path,
                message="Phone number pattern detected inside non-PII CV draft.",
            )
        )


def _check_tags_for_track(
    entry_tags: list[str],
    track_tags: list[str],
    evidence_id: str,
    field_path: str,
    violations: list[QaViolation],
) -> None:
    if not track_tags or not entry_tags:
        return
    allowed = {t.strip().lower() for t in track_tags if t.strip()}
    present = {t.strip().lower() for t in entry_tags if t.strip()}
    if not (allowed & present):
        violations.append(
            QaViolation(
                code="CROSS_TRACK_EVIDENCE",
                field_path=field_path,
                message=(
                    f"Evidence {evidence_id} tags {entry_tags} do not intersect "
                    f"track evidence_tags {track_tags}."
                ),
            )
        )


def _check_immutable_pair(
    actual: str,
    expected: str,
    field_path: str,
    violations: list[QaViolation],
    *,
    allow_blank_actual: bool = False,
) -> None:
    norm_actual = _norm_ws(actual)
    norm_expected = _norm_ws(expected)
    if allow_blank_actual and not norm_actual:
        return
    if norm_actual != norm_expected:
        violations.append(
            QaViolation(
                code="IMMUTABLE_FIELD_MUTATED",
                field_path=field_path,
                message=f"Expected verbatim {norm_expected!r}, got {norm_actual!r}.",
            )
        )


def _check_translatable_or_immutable(
    actual: str,
    expected: str,
    field_path: str,
    violations: list[QaViolation],
    *,
    allow_translation: bool,
    allow_blank_actual: bool = False,
) -> None:
    if not allow_translation:
        _check_immutable_pair(
            actual,
            expected,
            field_path,
            violations,
            allow_blank_actual=allow_blank_actual,
        )
        return
    norm_actual = _norm_ws(actual)
    norm_expected = _norm_ws(expected)
    if not norm_expected:
        if norm_actual:
            violations.append(
                QaViolation(
                    code="IMMUTABLE_FIELD_MUTATED",
                    field_path=field_path,
                    message=f"Field is empty in master_facts; cannot invent {norm_actual!r}.",
                )
            )
        return
    if not norm_actual:
        if not allow_blank_actual:
            violations.append(
                QaViolation(
                    code="IMMUTABLE_FIELD_MUTATED",
                    field_path=field_path,
                    message=f"Expected non-empty translation for {norm_expected!r}, got blank.",
                )
            )
        return
    _check_text_metrics(actual, extract_numeric_tokens(expected), field_path, violations)


def _check_text_metrics(
    claim_text: str,
    allowed_tokens: set[str],
    field_path: str,
    violations: list[QaViolation],
) -> None:
    present_tokens = extract_numeric_tokens(claim_text)
    unauthorized = sorted(present_tokens - allowed_tokens)
    if unauthorized:
        violations.append(
            QaViolation(
                code="HALLUCINATED_METRIC",
                field_path=field_path,
                message=(
                    f"Unauthorized numeric/metric tokens {unauthorized} not grounded "
                    f"in source evidence ({sorted(allowed_tokens)})."
                ),
            )
        )


def _validate_highlights(
    claims: list[TailoredTextClaim],
    source_highlights: list[ExperienceHighlight],
    parent_path: str,
    violations: list[QaViolation],
) -> None:
    hl_map = {hl.evidence_id: hl for hl in source_highlights}
    for j, hl_claim in enumerate(claims):
        hl_path = f"{parent_path}.highlights[{j}]"
        _check_no_pii(hl_claim.text, f"{hl_path}.text", violations)
        src_hl = hl_map.get(hl_claim.evidence_id)
        if src_hl is None:
            violations.append(
                QaViolation(
                    code="UNKNOWN_EVIDENCE_ID",
                    field_path=f"{hl_path}.evidence_id",
                    message=(
                        f"Highlight evidence_id {hl_claim.evidence_id!r} does not belong "
                        f"to parent entry at {parent_path}."
                    ),
                )
            )
            continue
        allowed = extract_numeric_tokens(src_hl.text)
        for metric in src_hl.metrics:
            allowed |= extract_numeric_tokens(metric)
        _check_text_metrics(hl_claim.text, allowed, f"{hl_path}.text", violations)


def _collect_track_and_facts_numeric_universe(
    master_facts: MasterFacts,
    track: TrackProfile,
) -> set[str]:
    scoped = filter_facts_for_track(master_facts, track)
    tokens: set[str] = set()
    for text in (
        track.availability,
        track.form_answers.introduction,
        track.form_answers.salary_note,
        track.form_answers.availability_note,
        str(track.salary_expectation.min or ""),
        str(track.salary_expectation.max or ""),
    ):
        tokens |= extract_numeric_tokens(text)
    for item in scoped.summary_facts:
        tokens |= extract_numeric_tokens(item.statement)
    for exp in scoped.experience:
        tokens |= extract_numeric_tokens(exp.start_date)
        tokens |= extract_numeric_tokens(exp.end_date)
        for hl in exp.highlights:
            tokens |= extract_numeric_tokens(hl.text)
            for m in hl.metrics:
                tokens |= extract_numeric_tokens(m)
    for proj in scoped.projects:
        tokens |= extract_numeric_tokens(proj.summary)
        for hl in proj.highlights:
            tokens |= extract_numeric_tokens(hl.text)
            for m in hl.metrics:
                tokens |= extract_numeric_tokens(m)
    return tokens


def validate_tailored_cv(
    draft: TailoredCvDraft,
    master_facts: MasterFacts,
    track: TrackProfile,
    *,
    allow_translation: bool = False,
) -> QaGateReport:
    """Validate a TailoredCvDraft deterministically against MasterFacts and TrackProfile."""
    violations: list[QaViolation] = []
    track_tags = track.cv_settings.evidence_tags

    if draft.track_id != track.track_id:
        violations.append(
            QaViolation(
                code="TRACK_MISMATCH",
                field_path="track_id",
                message=f"Draft track_id {draft.track_id!r} != target track {track.track_id!r}.",
            )
        )

    has_sections = any(
        (
            draft.summary,
            draft.experience,
            draft.projects,
            draft.education,
            draft.skills,
            draft.certifications,
            draft.languages,
        )
    )
    if not has_sections:
        violations.append(
            QaViolation(
                code="EMPTY_CV_SECTIONS",
                field_path="draft",
                message="Tailored CV draft contains zero populated CV sections.",
            )
        )

    allowed_form_numbers = _collect_track_and_facts_numeric_universe(master_facts, track)
    _check_no_pii(draft.headline, "headline", violations)
    _check_text_metrics(draft.headline, allowed_form_numbers, "headline", violations)

    # 1. Summary claims
    summary_map = {s.evidence_id: s for s in master_facts.summary_facts}
    for i, claim in enumerate(draft.summary):
        path = f"summary[{i}]"
        _check_no_pii(claim.text, f"{path}.text", violations)
        src = summary_map.get(claim.evidence_id)
        if src is None:
            violations.append(
                QaViolation(
                    code="UNKNOWN_EVIDENCE_ID",
                    field_path=f"{path}.evidence_id",
                    message=f"Unknown summary evidence_id {claim.evidence_id!r}.",
                )
            )
            continue
        _check_tags_for_track(src.tags, track_tags, src.evidence_id, path, violations)
        _check_text_metrics(
            claim.text,
            extract_numeric_tokens(src.statement),
            f"{path}.text",
            violations,
        )

    # 2. Experience entries & highlights
    exp_map = {e.evidence_id: e for e in master_facts.experience}
    for i, exp_item in enumerate(draft.experience):
        path = f"experience[{i}]"
        _check_no_pii(exp_item.organization, f"{path}.organization", violations)
        _check_no_pii(exp_item.role, f"{path}.role", violations)
        _check_no_pii(exp_item.location, f"{path}.location", violations)
        src_exp = exp_map.get(exp_item.evidence_id)
        if src_exp is None:
            violations.append(
                QaViolation(
                    code="UNKNOWN_EVIDENCE_ID",
                    field_path=f"{path}.evidence_id",
                    message=f"Unknown experience evidence_id {exp_item.evidence_id!r}.",
                )
            )
            continue
        _check_tags_for_track(src_exp.tags, track_tags, src_exp.evidence_id, path, violations)
        _check_immutable_pair(
            exp_item.organization, src_exp.organization, f"{path}.organization", violations
        )
        _check_translatable_or_immutable(
            exp_item.role,
            src_exp.role,
            f"{path}.role",
            violations,
            allow_translation=allow_translation,
        )
        _check_immutable_pair(
            exp_item.start_date, src_exp.start_date, f"{path}.start_date", violations
        )
        _check_immutable_pair(exp_item.end_date, src_exp.end_date, f"{path}.end_date", violations)
        _check_translatable_or_immutable(
            exp_item.location,
            src_exp.location,
            f"{path}.location",
            violations,
            allow_translation=allow_translation,
            allow_blank_actual=True,
        )
        _validate_highlights(exp_item.highlights, src_exp.highlights, path, violations)

    # 3. Projects & highlights
    proj_map = {p.evidence_id: p for p in master_facts.projects}
    for i, proj_item in enumerate(draft.projects):
        path = f"projects[{i}]"
        _check_no_pii(proj_item.name, f"{path}.name", violations)
        _check_no_pii(proj_item.summary, f"{path}.summary", violations)
        src_proj = proj_map.get(proj_item.evidence_id)
        if src_proj is None:
            violations.append(
                QaViolation(
                    code="UNKNOWN_EVIDENCE_ID",
                    field_path=f"{path}.evidence_id",
                    message=f"Unknown project evidence_id {proj_item.evidence_id!r}.",
                )
            )
            continue
        _check_tags_for_track(src_proj.tags, track_tags, src_proj.evidence_id, path, violations)
        _check_immutable_pair(proj_item.name, src_proj.name, f"{path}.name", violations)
        _check_immutable_pair(
            proj_item.url,
            src_proj.url,
            f"{path}.url",
            violations,
            allow_blank_actual=True,
        )
        if proj_item.summary:
            _check_text_metrics(
                proj_item.summary,
                extract_numeric_tokens(src_proj.summary),
                f"{path}.summary",
                violations,
            )
        _validate_highlights(proj_item.highlights, src_proj.highlights, path, violations)

    # 4. Education entries
    edu_map = {e.evidence_id: e for e in master_facts.education}
    for i, edu_item in enumerate(draft.education):
        path = f"education[{i}]"
        _check_no_pii(edu_item.institution, f"{path}.institution", violations)
        _check_no_pii(edu_item.degree, f"{path}.degree", violations)
        _check_no_pii(edu_item.area, f"{path}.area", violations)
        src_edu = edu_map.get(edu_item.evidence_id)
        if src_edu is None:
            violations.append(
                QaViolation(
                    code="UNKNOWN_EVIDENCE_ID",
                    field_path=f"{path}.evidence_id",
                    message=f"Unknown education evidence_id {edu_item.evidence_id!r}.",
                )
            )
            continue
        _check_tags_for_track(src_edu.tags, track_tags, src_edu.evidence_id, path, violations)
        _check_immutable_pair(
            edu_item.institution, src_edu.institution, f"{path}.institution", violations
        )
        _check_translatable_or_immutable(
            edu_item.degree,
            src_edu.degree,
            f"{path}.degree",
            violations,
            allow_translation=allow_translation,
        )
        _check_translatable_or_immutable(
            edu_item.area,
            src_edu.area,
            f"{path}.area",
            violations,
            allow_translation=allow_translation,
            allow_blank_actual=True,
        )
        _check_immutable_pair(
            edu_item.start_date, src_edu.start_date, f"{path}.start_date", violations
        )
        _check_immutable_pair(edu_item.end_date, src_edu.end_date, f"{path}.end_date", violations)

    # 5. Skills groups (strict subset of referenced SkillGroup)
    skill_map = {s.evidence_id: s for s in master_facts.skills}
    for i, grp in enumerate(draft.skills):
        path = f"skills[{i}]"
        _check_no_pii(grp.category, f"{path}.category", violations)
        src_grp = skill_map.get(grp.evidence_id)
        if src_grp is None:
            violations.append(
                QaViolation(
                    code="UNKNOWN_EVIDENCE_ID",
                    field_path=f"{path}.evidence_id",
                    message=f"Unknown skill group evidence_id {grp.evidence_id!r}.",
                )
            )
            continue
        _check_tags_for_track(src_grp.tags, track_tags, src_grp.evidence_id, path, violations)
        _check_text_metrics(
            grp.category,
            extract_numeric_tokens(src_grp.category),
            f"{path}.category",
            violations,
        )
        allowed_skills = {_norm_ws(item).lower() for item in src_grp.items if item.strip()}
        for j, skill_item in enumerate(grp.items):
            _check_no_pii(skill_item, f"{path}.items[{j}]", violations)
            if _norm_ws(skill_item).lower() not in allowed_skills:
                violations.append(
                    QaViolation(
                        code="UNAUTHORIZED_SKILL",
                        field_path=f"{path}.items[{j}]",
                        message=(
                            f"Skill {skill_item!r} is not present in master_facts "
                            f"{grp.evidence_id} ({src_grp.items})."
                        ),
                    )
                )

    # 6. Certifications
    cert_map = {c.evidence_id: c for c in master_facts.certifications}
    for i, cert_item in enumerate(draft.certifications):
        path = f"certifications[{i}]"
        _check_no_pii(cert_item.name, f"{path}.name", violations)
        _check_no_pii(cert_item.url, f"{path}.url", violations)
        src_cert = cert_map.get(cert_item.evidence_id)
        if src_cert is None:
            violations.append(
                QaViolation(
                    code="UNKNOWN_EVIDENCE_ID",
                    field_path=f"{path}.evidence_id",
                    message=f"Unknown certification evidence_id {cert_item.evidence_id!r}.",
                )
            )
            continue
        _check_tags_for_track(src_cert.tags, track_tags, src_cert.evidence_id, path, violations)
        _check_translatable_or_immutable(
            cert_item.name,
            src_cert.name,
            f"{path}.name",
            violations,
            allow_translation=allow_translation,
        )
        _check_immutable_pair(cert_item.issuer, src_cert.issuer, f"{path}.issuer", violations)
        _check_immutable_pair(cert_item.date, src_cert.date, f"{path}.date", violations)
        _check_immutable_pair(
            cert_item.url,
            src_cert.url,
            f"{path}.url",
            violations,
            allow_blank_actual=True,
        )

    # 7. Languages
    lang_map = {lang.evidence_id: lang for lang in master_facts.languages}
    for i, lang_item in enumerate(draft.languages):
        path = f"languages[{i}]"
        _check_no_pii(lang_item.language, f"{path}.language", violations)
        _check_no_pii(lang_item.proficiency, f"{path}.proficiency", violations)
        src_lang = lang_map.get(lang_item.evidence_id)
        if src_lang is None:
            violations.append(
                QaViolation(
                    code="UNKNOWN_EVIDENCE_ID",
                    field_path=f"{path}.evidence_id",
                    message=f"Unknown language evidence_id {lang_item.evidence_id!r}.",
                )
            )
            continue
        _check_translatable_or_immutable(
            lang_item.language,
            src_lang.language,
            f"{path}.language",
            violations,
            allow_translation=allow_translation,
        )
        _check_translatable_or_immutable(
            lang_item.proficiency,
            src_lang.proficiency,
            f"{path}.proficiency",
            violations,
            allow_translation=allow_translation,
        )

    # 8. Copyable form answers (PII check + grounded numbers check)
    for key, val in draft.form_answers.items():
        fpath = f"form_answers.{key}"
        _check_no_pii(val, fpath, violations)
        _check_text_metrics(val, allowed_form_numbers, fpath, violations)

    return QaGateReport(passed=len(violations) == 0, violations=violations)


def assert_tailored_cv_valid(
    draft: TailoredCvDraft,
    master_facts: MasterFacts,
    track: TrackProfile,
    *,
    allow_translation: bool = False,
) -> QaGateReport:
    """Run validate_tailored_cv and raise CvHallucinationError (fail-closed) on any violation."""
    report = validate_tailored_cv(
        draft,
        master_facts,
        track,
        allow_translation=allow_translation,
    )
    if not report.passed:
        raise CvHallucinationError(report.violations)
    return report


def load_draft_facts_and_track(
    draft_path: Path,
    master_facts_path: Path,
    track_path: Path,
) -> tuple[TailoredCvDraft, MasterFacts, TrackProfile]:
    """Load and validate TailoredCvDraft, MasterFacts, and TrackProfile from YAML/JSON files."""
    raw_draft = yaml.safe_load(draft_path.read_text(encoding="utf-8"))
    raw_track = yaml.safe_load(track_path.read_text(encoding="utf-8"))
    return (
        TailoredCvDraft.model_validate(raw_draft),
        load_master_facts(master_facts_path),
        TrackProfile.model_validate(raw_track),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed CV anti-hallucination gate")
    parser.add_argument("--draft", type=Path, required=True, help="JSON or YAML TailoredCvDraft")
    parser.add_argument(
        "--master-facts", type=Path, required=True, help="Path to master_facts.yaml"
    )
    parser.add_argument("--track", type=Path, required=True, help="Path to track <slug>.yaml")
    parser.add_argument(
        "--allow-translation",
        action="store_true",
        help="Allow translating descriptive labels while enforcing immutable facts and metrics",
    )
    args = parser.parse_args(argv)

    draft, master_facts, track = load_draft_facts_and_track(
        args.draft, args.master_facts, args.track
    )
    report = validate_tailored_cv(
        draft,
        master_facts,
        track,
        allow_translation=args.allow_translation,
    )
    print(report.to_json())
    return 0 if report.passed else 2


if __name__ == "__main__":
    sys.exit(main())
