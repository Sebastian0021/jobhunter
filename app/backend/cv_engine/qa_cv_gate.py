"""Deterministic anti-hallucination CV gate executed prior to RenderCV."""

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
_WORD_RE = re.compile(r"\b[a-záéíóúüñ]+\b")
_ALPHA_TECH_TOKEN_RE = re.compile(r"^[a-z]+[0-9]+(?:[._-][0-9]+)*$")
_PAREN_ANNOTATION_RE = re.compile(r"^(.+?)\s*\(([^()]+)\)\s*$")
_STANDALONE_VERSION_RE = re.compile(r"^v?\d+(?:\.\d+)*$")
_ATTACHED_VERSION_RE = re.compile(r"^([a-z]{3,})\d+(?:\.\d+)*$")
_SKILL_SUBTOKEN_SPLIT_RE = re.compile(r"[\s/,;()]+")

HARD_BLOCK_VIOLATION_CODES: frozenset[str] = frozenset(
    {
        "EMPTY_CV_SECTIONS",
        "PII_LEAK_DETECTED",
    }
)

_NUMBER_WORDS: dict[str, str] = {
    "un": "1",
    "una": "1",
    "uno": "1",
    "one": "1",
    "dos": "2",
    "two": "2",
    "tres": "3",
    "three": "3",
    "cuatro": "4",
    "four": "4",
    "cinco": "5",
    "five": "5",
    "seis": "6",
    "six": "6",
    "siete": "7",
    "seven": "7",
    "ocho": "8",
    "eight": "8",
    "nueve": "9",
    "nine": "9",
    "diez": "10",
    "ten": "10",
}

_SKILL_ALIASES: dict[str, str] = {
    "postgres": "postgresql",
    "postgresql": "postgresql",
    "node": "nodejs",
    "nodejs": "nodejs",
    "js": "javascript",
    "javascript": "javascript",
    "ts": "typescript",
    "typescript": "typescript",
    "k8s": "kubernetes",
    "kubernetes": "kubernetes",
    "reactjs": "react",
    "vuejs": "vue",
    "expressjs": "express",
    "py": "python",
    "awss3": "s3",
    "amazons3": "s3",
    "awsec2": "ec2",
    "amazonec2": "ec2",
}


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


def _extract_word_numeric_tokens(text: str) -> set[str]:
    """Map basic Spanish/English number words (uno..diez / one..ten) to digit strings."""
    if not text:
        return set()
    tokens: set[str] = set()
    for word in _WORD_RE.findall(text.lower()):
        mapped = _NUMBER_WORDS.get(word)
        if mapped is not None:
            tokens.add(mapped)
    return tokens


def _extract_allowed_numeric_tokens(text: str) -> set[str]:
    return extract_numeric_tokens(text) | _extract_word_numeric_tokens(text)


def _strip_trailing_version(text: str) -> str:
    """Strip trailing versions from tech names (e.g. 'python 3' -> 'python')."""
    parts = text.split()
    if not parts:
        return ""
    if len(parts) >= 2 and _STANDALONE_VERSION_RE.match(parts[-1]):
        prev_letters = re.sub(r"[^a-z]", "", parts[-2])
        if len(prev_letters) >= 3:
            parts = parts[:-1]
    if parts:
        attached = _ATTACHED_VERSION_RE.match(parts[-1])
        if attached:
            parts[-1] = attached.group(1)
    return " ".join(parts)


def _normalize_skill_key(raw: str) -> str:
    """Normalize a skill name ignoring trailing versions, punctuation, and common aliases."""
    lowered = _norm_ws(raw).lower()
    if not lowered:
        return ""
    without_version = _strip_trailing_version(lowered)
    compacted = re.sub(r"[\s._/-]+", "", without_version)
    return _SKILL_ALIASES.get(compacted, compacted)


def _expand_skill_keys(raw: str, *, include_subtokens: bool = False) -> set[str]:
    """Return canonical keys for a skill item, including base/parenthetical forms."""
    cleaned = _norm_ws(raw)
    if not cleaned:
        return set()
    keys: set[str] = set()
    full_key = _normalize_skill_key(cleaned)
    if full_key:
        keys.add(full_key)
    paren_match = _PAREN_ANNOTATION_RE.match(cleaned)
    if paren_match:
        base_key = _normalize_skill_key(paren_match.group(1))
        paren_key = _normalize_skill_key(paren_match.group(2))
        if base_key:
            keys.add(base_key)
        if paren_key:
            keys.add(paren_key)
    if include_subtokens:
        for part in _SKILL_SUBTOKEN_SPLIT_RE.split(cleaned):
            part_key = _normalize_skill_key(part)
            if part_key:
                keys.add(part_key)
    return keys


def _collect_known_skill_keys(master_facts: MasterFacts, track: TrackProfile) -> set[str]:
    scoped = filter_facts_for_track(master_facts, track)
    keys: set[str] = set()
    for grp in scoped.skills:
        for item in grp.items:
            if item.strip():
                keys |= _expand_skill_keys(item, include_subtokens=True)
    if "kubernetes" in keys:
        keys.add("k8")
        keys.add("k8s")
    return keys


def _is_known_tech_token(token: str, known_skill_keys: set[str]) -> bool:
    if not known_skill_keys or not _ALPHA_TECH_TOKEN_RE.match(token):
        return False
    if token in known_skill_keys:
        return True
    return _normalize_skill_key(token) in known_skill_keys


def _is_authorized_skill_item(skill_item: str, allowed_keys: set[str]) -> bool:
    cleaned = _norm_ws(skill_item)
    if not cleaned:
        return False
    if _normalize_skill_key(cleaned) in allowed_keys:
        return True
    paren_match = _PAREN_ANNOTATION_RE.match(cleaned)
    if paren_match:
        base_key = _normalize_skill_key(paren_match.group(1))
        paren_key = _normalize_skill_key(paren_match.group(2))
        if base_key in allowed_keys or paren_key in allowed_keys:
            return True
    return False


def _check_no_pii(text: str, field_path: str, violations: list[QaViolation]) -> None:
    if not text:
        return
    if EMAIL_PII_RE.search(text):
        violations.append(
            QaViolation(
                code="PII_LEAK_DETECTED",
                field_path=field_path,
                message=(
                    f"Se detectó un correo electrónico en {field_path}; el borrador del CV "
                    "no debe incluir datos personales (PII)."
                ),
            )
        )
    if PHONE_PII_RE.search(text):
        violations.append(
            QaViolation(
                code="PII_LEAK_DETECTED",
                field_path=field_path,
                message=(
                    f"Se detectó un número de teléfono en {field_path}; el borrador del CV "
                    "no debe incluir datos personales (PII)."
                ),
            )
        )


def _check_not_excluded(
    evidence_id: str,
    excluded_ids: set[str],
    field_path: str,
    violations: list[QaViolation],
    *,
    context_label: str,
) -> None:
    if evidence_id in excluded_ids:
        violations.append(
            QaViolation(
                code="EXCLUDED_EVIDENCE",
                field_path=field_path,
                message=(
                    f"La evidencia {evidence_id} ({context_label}) está excluida manualmente "
                    "para este perfil; quitala del CV o volvé a habilitarla en Filtros y Pesos."
                ),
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
                    f"La evidencia {evidence_id} (etiquetas {entry_tags}) no coincide con las "
                    f"etiquetas del perfil ({track_tags}); revisá {field_path}."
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
    context_label: str | None = None,
) -> None:
    norm_actual = _norm_ws(actual)
    norm_expected = _norm_ws(expected)
    label = context_label or field_path
    if allow_blank_actual and not norm_actual:
        return
    if norm_actual != norm_expected:
        violations.append(
            QaViolation(
                code="IMMUTABLE_FIELD_MUTATED",
                field_path=field_path,
                message=(
                    f"El campo {label} cambió respecto de tu carrera: se esperaba "
                    f"{norm_expected!r} y apareció {norm_actual!r}. Revisá este dato."
                ),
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
    known_skill_keys: set[str] | None = None,
    context_label: str | None = None,
) -> None:
    label = context_label or field_path
    if not allow_translation:
        _check_immutable_pair(
            actual,
            expected,
            field_path,
            violations,
            allow_blank_actual=allow_blank_actual,
            context_label=label,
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
                    message=(
                        f"El campo {label} está vacío en tu carrera; no se puede agregar "
                        f"{norm_actual!r}."
                    ),
                )
            )
        return
    if not norm_actual:
        if not allow_blank_actual:
            violations.append(
                QaViolation(
                    code="IMMUTABLE_FIELD_MUTATED",
                    field_path=field_path,
                    message=(
                        f"El campo {label} quedó vacío al traducir {norm_expected!r}; "
                        "revisá que conserve el dato."
                    ),
                )
            )
        return
    _check_text_metrics(
        actual,
        _extract_allowed_numeric_tokens(expected),
        field_path,
        violations,
        known_skill_keys=known_skill_keys,
        context_label=label,
    )


def _check_text_metrics(
    claim_text: str,
    allowed_tokens: set[str],
    field_path: str,
    violations: list[QaViolation],
    *,
    known_skill_keys: set[str] | None = None,
    context_label: str | None = None,
) -> None:
    present_tokens = extract_numeric_tokens(claim_text)
    skill_keys = known_skill_keys or set()
    unauthorized = sorted(
        tok
        for tok in (present_tokens - allowed_tokens)
        if not _is_known_tech_token(tok, skill_keys)
    )
    if unauthorized:
        label = context_label or field_path
        tokens_str = ", ".join(unauthorized)
        violations.append(
            QaViolation(
                code="HALLUCINATED_METRIC",
                field_path=field_path,
                message=(
                    f"En {label} aparecieron números o métricas ({tokens_str}) que no figuran "
                    "en la evidencia original; revisá si son exactos antes de enviar."
                ),
            )
        )


def _validate_highlights(
    claims: list[TailoredTextClaim],
    source_highlights: list[ExperienceHighlight],
    parent_path: str,
    violations: list[QaViolation],
    *,
    known_skill_keys: set[str],
    parent_label: str,
    excluded_ids: set[str] | None = None,
) -> None:
    hl_map = {hl.evidence_id: hl for hl in source_highlights}
    blocked = excluded_ids or set()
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
                        f"El logro #{j + 1} de {parent_label} referencia {hl_claim.evidence_id!r}, "
                        "que no pertenece a esa entrada en tu carrera."
                    ),
                )
            )
            continue
        _check_not_excluded(
            src_hl.evidence_id,
            blocked,
            hl_path,
            violations,
            context_label=f"el logro #{j + 1} de {parent_label}",
        )
        allowed = _extract_allowed_numeric_tokens(src_hl.text)
        for metric in src_hl.metrics:
            allowed |= _extract_allowed_numeric_tokens(metric)
        _check_text_metrics(
            hl_claim.text,
            allowed,
            f"{hl_path}.text",
            violations,
            known_skill_keys=known_skill_keys,
            context_label=f"el logro #{j + 1} de {parent_label}",
        )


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
        tokens |= _extract_allowed_numeric_tokens(text)
    for item in scoped.summary_facts:
        tokens |= _extract_allowed_numeric_tokens(item.statement)
    for exp in scoped.experience:
        tokens |= _extract_allowed_numeric_tokens(exp.start_date)
        tokens |= _extract_allowed_numeric_tokens(exp.end_date)
        for hl in exp.highlights:
            tokens |= _extract_allowed_numeric_tokens(hl.text)
            for m in hl.metrics:
                tokens |= _extract_allowed_numeric_tokens(m)
    for proj in scoped.projects:
        tokens |= _extract_allowed_numeric_tokens(proj.summary)
        for hl in proj.highlights:
            tokens |= _extract_allowed_numeric_tokens(hl.text)
            for m in hl.metrics:
                tokens |= _extract_allowed_numeric_tokens(m)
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
    excluded_ids = set(track.cv_settings.excluded_evidence_ids)

    if draft.track_id != track.track_id:
        violations.append(
            QaViolation(
                code="TRACK_MISMATCH",
                field_path="track_id",
                message=(
                    f"El perfil del borrador ({draft.track_id!r}) no coincide con el perfil "
                    f"seleccionado ({track.track_id!r})."
                ),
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
                message="El borrador del CV no tiene secciones con contenido para compilar.",
            )
        )

    allowed_form_numbers = _collect_track_and_facts_numeric_universe(master_facts, track)
    known_skill_keys = _collect_known_skill_keys(master_facts, track)
    _check_no_pii(draft.headline, "headline", violations)
    _check_text_metrics(
        draft.headline,
        allowed_form_numbers,
        "headline",
        violations,
        known_skill_keys=known_skill_keys,
        context_label="el titular del CV (headline)",
    )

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
                    message=(
                        f"No se encontró la evidencia {claim.evidence_id!r} en tu resumen "
                        f"profesional (summary[{i}])."
                    ),
                )
            )
            continue
        _check_not_excluded(
            src.evidence_id,
            excluded_ids,
            path,
            violations,
            context_label=f"el resumen profesional #{i + 1}",
        )
        _check_tags_for_track(src.tags, track_tags, src.evidence_id, path, violations)
        _check_text_metrics(
            claim.text,
            _extract_allowed_numeric_tokens(src.statement),
            f"{path}.text",
            violations,
            known_skill_keys=known_skill_keys,
            context_label=f"el resumen profesional #{i + 1}",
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
                    message=(
                        f"No se encontró la experiencia {exp_item.evidence_id!r} en tu carrera "
                        f"({path})."
                    ),
                )
            )
            continue
        exp_label = f"la experiencia en «{src_exp.organization}»"
        _check_not_excluded(
            src_exp.evidence_id,
            excluded_ids,
            path,
            violations,
            context_label=exp_label,
        )
        _check_tags_for_track(src_exp.tags, track_tags, src_exp.evidence_id, path, violations)
        _check_immutable_pair(
            exp_item.organization,
            src_exp.organization,
            f"{path}.organization",
            violations,
            context_label=f"empresa de {exp_label}",
        )
        _check_translatable_or_immutable(
            exp_item.role,
            src_exp.role,
            f"{path}.role",
            violations,
            allow_translation=allow_translation,
            known_skill_keys=known_skill_keys,
            context_label=f"rol en {exp_label}",
        )
        _check_immutable_pair(
            exp_item.start_date,
            src_exp.start_date,
            f"{path}.start_date",
            violations,
            context_label=f"fecha de inicio de {exp_label}",
        )
        _check_immutable_pair(
            exp_item.end_date,
            src_exp.end_date,
            f"{path}.end_date",
            violations,
            context_label=f"fecha de fin de {exp_label}",
        )
        _check_translatable_or_immutable(
            exp_item.location,
            src_exp.location,
            f"{path}.location",
            violations,
            allow_translation=allow_translation,
            allow_blank_actual=True,
            known_skill_keys=known_skill_keys,
            context_label=f"ubicación de {exp_label}",
        )
        _validate_highlights(
            exp_item.highlights,
            src_exp.highlights,
            path,
            violations,
            known_skill_keys=known_skill_keys,
            parent_label=exp_label,
            excluded_ids=excluded_ids,
        )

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
                    message=(
                        f"No se encontró el proyecto {proj_item.evidence_id!r} en tu carrera "
                        f"({path})."
                    ),
                )
            )
            continue
        proj_label = f"el proyecto «{src_proj.name}»"
        _check_not_excluded(
            src_proj.evidence_id,
            excluded_ids,
            path,
            violations,
            context_label=proj_label,
        )
        _check_tags_for_track(src_proj.tags, track_tags, src_proj.evidence_id, path, violations)
        _check_immutable_pair(
            proj_item.name,
            src_proj.name,
            f"{path}.name",
            violations,
            context_label=f"nombre de {proj_label}",
        )
        _check_immutable_pair(
            proj_item.url,
            src_proj.url,
            f"{path}.url",
            violations,
            allow_blank_actual=True,
            context_label=f"URL de {proj_label}",
        )
        if proj_item.summary:
            proj_allowed = _extract_allowed_numeric_tokens(src_proj.summary)
            for hl in src_proj.highlights:
                proj_allowed |= _extract_allowed_numeric_tokens(hl.text)
                for metric in hl.metrics:
                    proj_allowed |= _extract_allowed_numeric_tokens(metric)
            _check_text_metrics(
                proj_item.summary,
                proj_allowed,
                f"{path}.summary",
                violations,
                known_skill_keys=known_skill_keys,
                context_label=f"el resumen de {proj_label}",
            )
        _validate_highlights(
            proj_item.highlights,
            src_proj.highlights,
            path,
            violations,
            known_skill_keys=known_skill_keys,
            parent_label=proj_label,
            excluded_ids=excluded_ids,
        )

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
                    message=(
                        f"No se encontró la formación {edu_item.evidence_id!r} en tu carrera "
                        f"({path})."
                    ),
                )
            )
            continue
        edu_label = f"la formación en «{src_edu.institution}»"
        _check_not_excluded(
            src_edu.evidence_id,
            excluded_ids,
            path,
            violations,
            context_label=edu_label,
        )
        _check_tags_for_track(src_edu.tags, track_tags, src_edu.evidence_id, path, violations)
        _check_immutable_pair(
            edu_item.institution,
            src_edu.institution,
            f"{path}.institution",
            violations,
            context_label=f"institución de {edu_label}",
        )
        _check_translatable_or_immutable(
            edu_item.degree,
            src_edu.degree,
            f"{path}.degree",
            violations,
            allow_translation=allow_translation,
            known_skill_keys=known_skill_keys,
            context_label=f"título de {edu_label}",
        )
        _check_translatable_or_immutable(
            edu_item.area,
            src_edu.area,
            f"{path}.area",
            violations,
            allow_translation=allow_translation,
            allow_blank_actual=True,
            known_skill_keys=known_skill_keys,
            context_label=f"área de {edu_label}",
        )
        _check_immutable_pair(
            edu_item.start_date,
            src_edu.start_date,
            f"{path}.start_date",
            violations,
            context_label=f"fecha de inicio de {edu_label}",
        )
        _check_immutable_pair(
            edu_item.end_date,
            src_edu.end_date,
            f"{path}.end_date",
            violations,
            context_label=f"fecha de fin de {edu_label}",
        )

    # 5. Skills groups (normalized matching + parenthetical acronym/full-name annotations)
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
                    message=(
                        f"No se encontró el grupo de habilidades {grp.evidence_id!r} en tu "
                        f"carrera ({path})."
                    ),
                )
            )
            continue
        _check_not_excluded(
            src_grp.evidence_id,
            excluded_ids,
            path,
            violations,
            context_label=f"el grupo de habilidades «{src_grp.category}»",
        )
        _check_tags_for_track(src_grp.tags, track_tags, src_grp.evidence_id, path, violations)
        _check_text_metrics(
            grp.category,
            _extract_allowed_numeric_tokens(src_grp.category),
            f"{path}.category",
            violations,
            known_skill_keys=known_skill_keys,
            context_label=f"la categoría de habilidades «{grp.category}»",
        )
        allowed_skill_keys: set[str] = set()
        for item in src_grp.items:
            if item.strip():
                allowed_skill_keys |= _expand_skill_keys(item, include_subtokens=False)
        for j, skill_item in enumerate(grp.items):
            _check_no_pii(skill_item, f"{path}.items[{j}]", violations)
            if not _is_authorized_skill_item(skill_item, allowed_skill_keys):
                allowed_preview = ", ".join(src_grp.items)
                violations.append(
                    QaViolation(
                        code="UNAUTHORIZED_SKILL",
                        field_path=f"{path}.items[{j}]",
                        message=(
                            f"La habilidad {skill_item!r} en «{src_grp.category}» no figura en tu "
                            f"carrera ({allowed_preview}); revisá si realmente la dominás antes "
                            "de enviar."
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
                    message=(
                        f"No se encontró la certificación {cert_item.evidence_id!r} en tu "
                        f"carrera ({path})."
                    ),
                )
            )
            continue
        cert_label = f"la certificación «{src_cert.name}»"
        _check_not_excluded(
            src_cert.evidence_id,
            excluded_ids,
            path,
            violations,
            context_label=cert_label,
        )
        _check_tags_for_track(src_cert.tags, track_tags, src_cert.evidence_id, path, violations)
        _check_translatable_or_immutable(
            cert_item.name,
            src_cert.name,
            f"{path}.name",
            violations,
            allow_translation=allow_translation,
            known_skill_keys=known_skill_keys,
            context_label=f"nombre de {cert_label}",
        )
        _check_immutable_pair(
            cert_item.issuer,
            src_cert.issuer,
            f"{path}.issuer",
            violations,
            context_label=f"emisor de {cert_label}",
        )
        _check_immutable_pair(
            cert_item.date,
            src_cert.date,
            f"{path}.date",
            violations,
            context_label=f"fecha de {cert_label}",
        )
        _check_immutable_pair(
            cert_item.url,
            src_cert.url,
            f"{path}.url",
            violations,
            allow_blank_actual=True,
            context_label=f"URL de {cert_label}",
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
                    message=(
                        f"No se encontró el idioma {lang_item.evidence_id!r} en tu carrera "
                        f"({path})."
                    ),
                )
            )
            continue
        lang_label = f"el idioma «{src_lang.language}»"
        _check_not_excluded(
            src_lang.evidence_id,
            excluded_ids,
            path,
            violations,
            context_label=lang_label,
        )
        _check_translatable_or_immutable(
            lang_item.language,
            src_lang.language,
            f"{path}.language",
            violations,
            allow_translation=allow_translation,
            known_skill_keys=known_skill_keys,
            context_label=f"nombre de {lang_label}",
        )
        _check_translatable_or_immutable(
            lang_item.proficiency,
            src_lang.proficiency,
            f"{path}.proficiency",
            violations,
            allow_translation=allow_translation,
            known_skill_keys=known_skill_keys,
            context_label=f"nivel de {lang_label}",
        )

    # 8. Copyable form answers (PII check + grounded numbers check)
    for key, val in draft.form_answers.items():
        fpath = f"form_answers.{key}"
        _check_no_pii(val, fpath, violations)
        _check_text_metrics(
            val,
            allowed_form_numbers,
            fpath,
            violations,
            known_skill_keys=known_skill_keys,
            context_label=f"la respuesta sugerida «{key}»",
        )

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
