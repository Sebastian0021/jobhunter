"""Canonical smart location zones, lexical synonym expansion, and per-portal translation."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

PortalName = Literal["computrabajo", "indeed_cffi", "linkedin_guest"]

_WHITESPACE_RE = re.compile(r"\s+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class LocationPreset:
    """Canonical location zone with lexical synonyms and per-portal query translations."""

    id: str
    label: str
    description: str
    is_remote: bool
    synonyms: tuple[str, ...]
    portal_translations: dict[str, tuple[str, ...]]


LOCATION_PRESETS: tuple[LocationPreset, ...] = (
    LocationPreset(
        id="caba",
        label="CABA (Capital Federal)",
        description=(
            "Busca ofertas en Ciudad Autónoma de Buenos Aires y suma sus sinónimos al prefiltro."
        ),
        is_remote=False,
        synonyms=(
            "caba",
            "capital federal",
            "ciudad autonoma de buenos aires",
            "autonomous city of buenos aires",
        ),
        portal_translations={
            "computrabajo": ("capital-federal",),
            "indeed_cffi": ("Capital Federal, Buenos Aires",),
            "linkedin_guest": ("Buenos Aires, Argentina",),
        },
    ),
    LocationPreset(
        id="gba",
        label="GBA (Gran Buenos Aires)",
        description=(
            "Busca ofertas en Gran Buenos Aires (zonas norte, oeste y sur) "
            "y suma sus sinónimos al prefiltro."
        ),
        is_remote=False,
        synonyms=(
            "gba",
            "gran buenos aires",
            "greater buenos aires",
            "buenos aires-gba",
            "zona norte",
            "zona oeste",
            "zona sur",
        ),
        portal_translations={
            "computrabajo": ("buenos-aires-gba",),
            "indeed_cffi": ("Gran Buenos Aires, Buenos Aires",),
            "linkedin_guest": ("Greater Buenos Aires, Argentina",),
        },
    ),
    LocationPreset(
        id="remoto-argentina",
        label="Remoto desde Argentina",
        description=("Prioriza puestos remotos o teletrabajo disponibles desde Argentina y LATAM."),
        is_remote=True,
        synonyms=(
            "remoto",
            "remote",
            "argentina",
            "latam",
            "teletrabajo",
            "work from home",
        ),
        portal_translations={
            "computrabajo": ("",),
            "indeed_cffi": ("Remoto",),
            "linkedin_guest": ("Argentina",),
        },
    ),
)

_PRESETS_BY_ID: dict[str, LocationPreset] = {preset.id: preset for preset in LOCATION_PRESETS}
_COMPOSITE_LOCATION_ALIASES: dict[str, tuple[str, ...]] = {
    "buenos-aires-amba": ("caba", "gba"),
    "buenos aires": ("caba", "gba"),
    "buenos aires (caba + gba)": ("caba", "gba"),
    "amba": ("caba", "gba"),
    "solo caba (capital federal)": ("caba",),
    "solo gba (gran buenos aires)": ("gba",),
}
_NON_GEOGRAPHIC_LOCATION_TOKENS: frozenset[str] = frozenset(
    {
        "hibrido",
        "hybrid",
        "presencial",
        "onsite",
        "on-site",
        "in-person",
        "semi-presencial",
        "semipresencial",
        "full-time",
        "part-time",
    }
)
_AMBA_BROAD_SYNONYMS: tuple[str, ...] = ("buenos aires", "amba", "buenos aires-gba")


def normalize_location_token(text: str | None) -> str:
    """Normalize a location/query token by stripping accents, lowercasing, and collapsing spaces."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _WHITESPACE_RE.sub(" ", ascii_folded.casefold()).strip()


_normalize_location_token = normalize_location_token


def _slugify_location(term: str) -> str:
    decomposed = unicodedata.normalize("NFKD", term)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _NON_ALNUM_RE.sub("-", ascii_only.lower()).strip("-")


def list_location_presets() -> tuple[LocationPreset, ...]:
    """Return the canonical tuple of smart location presets."""
    return LOCATION_PRESETS


def is_non_geographic_location_token(raw: str) -> bool:
    """Return True if raw is a work-modality/schedule token rather than a geographic location."""
    normalized = _normalize_location_token(raw)
    return bool(normalized) and normalized in _NON_GEOGRAPHIC_LOCATION_TOKENS


def resolve_location_preset_ids(raw: str) -> tuple[str, ...]:
    """Resolve a preset ID, legacy composite alias, UI label, or synonym into preset IDs."""
    normalized = _normalize_location_token(raw)
    if not normalized:
        return ()

    if normalized in _COMPOSITE_LOCATION_ALIASES:
        return _COMPOSITE_LOCATION_ALIASES[normalized]

    for preset in LOCATION_PRESETS:
        if normalized in (
            _normalize_location_token(preset.id),
            _normalize_location_token(preset.label),
        ):
            return (preset.id,)

    for preset in LOCATION_PRESETS:
        if any(normalized == _normalize_location_token(syn) for syn in preset.synonyms):
            return (preset.id,)

    return ()


def resolve_location_preset(raw: str) -> LocationPreset | None:
    """Backwards-compatible resolver returning a LocationPreset iff raw resolves to one preset."""
    preset_ids = resolve_location_preset_ids(raw)
    if len(preset_ids) == 1:
        return _PRESETS_BY_ID.get(preset_ids[0])
    return None


def canonicalize_locations(locations: Sequence[str]) -> list[str]:
    """Expand aliases to canonical preset IDs, strip non-geographic tokens, and dedupe free text."""
    preset_ids: list[str] = []
    seen_presets: set[str] = set()
    manual_locations: list[str] = []
    seen_manuals: set[str] = set()

    for raw in locations:
        cleaned = raw.strip()
        if not cleaned or is_non_geographic_location_token(cleaned):
            continue
        resolved_ids = resolve_location_preset_ids(cleaned)
        if resolved_ids:
            for pid in resolved_ids:
                if pid not in seen_presets:
                    seen_presets.add(pid)
                    preset_ids.append(pid)
            continue
        norm = _normalize_location_token(cleaned)
        if norm and norm not in seen_manuals:
            seen_manuals.add(norm)
            manual_locations.append(cleaned)

    return [*preset_ids, *manual_locations]


def expand_location_match_terms(locations: Sequence[str]) -> list[str]:
    """Expand track locations into deduplicated normalized match terms (synonyms + free text)."""
    expanded: list[str] = []
    seen: set[str] = set()
    active_preset_ids: set[str] = set()

    def _add(term: str) -> None:
        norm = _normalize_location_token(term)
        if not norm or norm in seen:
            return
        seen.add(norm)
        expanded.append(norm)

    for raw in locations:
        if is_non_geographic_location_token(raw):
            continue
        resolved_ids = resolve_location_preset_ids(raw)
        if resolved_ids:
            for pid in resolved_ids:
                active_preset_ids.add(pid)
                preset = _PRESETS_BY_ID.get(pid)
                if preset is not None:
                    for syn in preset.synonyms:
                        _add(syn)
        else:
            _add(raw)

    if {"caba", "gba"}.issubset(active_preset_ids):
        for broad_term in _AMBA_BROAD_SYNONYMS:
            _add(broad_term)

    return expanded


def has_remote_location_preset(locations: Sequence[str]) -> bool:
    """Return True if any entry resolves to a remote-enabled location preset."""
    for raw in locations:
        for pid in resolve_location_preset_ids(raw):
            preset = _PRESETS_BY_ID.get(pid)
            if preset is not None and preset.is_remote:
                return True
    return False


def translate_locations_for_portal(
    locations: Sequence[str],
    portal: PortalName,
) -> list[str]:
    """Translate presets and free-text locations into deduplicated portal-specific queries."""
    active_preset_ids: set[str] = set()
    for raw in locations:
        cleaned = raw.strip()
        if not cleaned or is_non_geographic_location_token(cleaned):
            continue
        active_preset_ids.update(resolve_location_preset_ids(cleaned))

    consolidate_indeed_ba = portal == "indeed_cffi" and {"caba", "gba"}.issubset(active_preset_ids)
    emitted_indeed_ba = False

    translated: list[str] = []
    seen: set[str] = set()

    def _append(item: str) -> None:
        key = _normalize_location_token(item)
        if key in seen:
            return
        seen.add(key)
        translated.append(item)

    for raw in locations:
        cleaned = raw.strip()
        if not cleaned or is_non_geographic_location_token(cleaned):
            continue
        resolved_ids = resolve_location_preset_ids(cleaned)
        if resolved_ids:
            for pid in resolved_ids:
                if consolidate_indeed_ba and pid in {"caba", "gba"}:
                    if not emitted_indeed_ba:
                        _append("Buenos Aires")
                        emitted_indeed_ba = True
                    continue
                preset = _PRESETS_BY_ID.get(pid)
                if preset is not None:
                    for item in preset.portal_translations.get(portal, ()):
                        _append(item)
        elif portal == "computrabajo":
            slug = _slugify_location(cleaned)
            if slug:
                _append(slug)
        else:
            _append(cleaned)

    return translated
