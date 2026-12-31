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
        id="buenos-aires-amba",
        label="Buenos Aires (CABA + GBA)",
        description=(
            "Cubre Capital Federal y Gran Buenos Aires "
            "(Computrabajo: Capital Federal + GBA; Indeed: Buenos Aires; "
            "LinkedIn: Buenos Aires + Greater Buenos Aires)."
        ),
        is_remote=False,
        synonyms=(
            "buenos aires",
            "caba",
            "capital federal",
            "ciudad autonoma de buenos aires",
            "gba",
            "gran buenos aires",
            "greater buenos aires",
            "autonomous city of buenos aires",
            "amba",
            "buenos aires-gba",
        ),
        portal_translations={
            "computrabajo": ("capital-federal", "buenos-aires-gba"),
            "indeed_cffi": ("Buenos Aires",),
            "linkedin_guest": (
                "Buenos Aires, Argentina",
                "Greater Buenos Aires, Argentina",
            ),
        },
    ),
    LocationPreset(
        id="caba",
        label="Solo CABA (Capital Federal)",
        description=(
            "Enfoca la búsqueda en Capital Federal "
            "(Computrabajo: Capital Federal; Indeed: Capital Federal, Buenos Aires; "
            "LinkedIn: Buenos Aires, Argentina)."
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
        label="Solo GBA (Gran Buenos Aires)",
        description=(
            "Enfoca la búsqueda en Gran Buenos Aires "
            "(Computrabajo: Buenos Aires-GBA; Indeed: Gran Buenos Aires, Buenos Aires; "
            "LinkedIn: Greater Buenos Aires, Argentina)."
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
        description=(
            "Prioriza puestos remotos o teletrabajo en Argentina/LATAM "
            "(Computrabajo: sin filtro geográfico; Indeed: Remoto; LinkedIn: Argentina)."
        ),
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
# More specific presets must be evaluated before the broad AMBA umbrella preset.
_SYNONYM_PRIORITY_IDS: tuple[str, ...] = (
    "caba",
    "gba",
    "remoto-argentina",
    "buenos-aires-amba",
)


def _normalize_location_token(text: str | None) -> str:
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _WHITESPACE_RE.sub(" ", ascii_folded.casefold()).strip()


def _slugify_location(term: str) -> str:
    decomposed = unicodedata.normalize("NFKD", term)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _NON_ALNUM_RE.sub("-", ascii_only.lower()).strip("-")


def list_location_presets() -> tuple[LocationPreset, ...]:
    """Return the canonical tuple of smart location presets."""
    return LOCATION_PRESETS


def resolve_location_preset(raw: str) -> LocationPreset | None:
    """Resolve a preset ID, UI label, or synonym into its canonical LocationPreset."""
    normalized = _normalize_location_token(raw)
    if not normalized:
        return None

    for preset in LOCATION_PRESETS:
        if normalized == _normalize_location_token(preset.id) or normalized == (
            _normalize_location_token(preset.label)
        ):
            return preset

    ordered_presets = [
        _PRESETS_BY_ID[pid] for pid in _SYNONYM_PRIORITY_IDS if pid in _PRESETS_BY_ID
    ]
    ordered_presets.extend(
        preset for preset in LOCATION_PRESETS if preset.id not in _SYNONYM_PRIORITY_IDS
    )
    for preset in ordered_presets:
        if any(normalized == _normalize_location_token(syn) for syn in preset.synonyms):
            return preset

    return None


def expand_location_match_terms(locations: Sequence[str]) -> list[str]:
    """Expand track locations into deduplicated normalized match terms (synonyms + free text)."""
    expanded: list[str] = []
    seen: set[str] = set()

    for raw in locations:
        preset = resolve_location_preset(raw)
        candidates = preset.synonyms if preset is not None else (raw,)
        for term in candidates:
            norm = _normalize_location_token(term)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            expanded.append(norm)

    return expanded


def has_remote_location_preset(locations: Sequence[str]) -> bool:
    """Return True if any entry resolves to a remote-enabled location preset."""
    for raw in locations:
        preset = resolve_location_preset(raw)
        if preset is not None and preset.is_remote:
            return True
    return False


def translate_locations_for_portal(
    locations: Sequence[str],
    portal: PortalName,
) -> list[str]:
    """Translate presets and free-text locations into deduplicated portal-specific queries."""
    translated: list[str] = []
    seen: set[str] = set()

    for raw in locations:
        cleaned = raw.strip()
        if not cleaned:
            continue
        preset = resolve_location_preset(cleaned)
        if preset is not None:
            candidates = preset.portal_translations.get(portal, ())
        elif portal == "computrabajo":
            slug = _slugify_location(cleaned)
            candidates = (slug,) if slug else ()
        else:
            candidates = (cleaned,)

        for item in candidates:
            key = item.casefold()
            if key in seen:
                continue
            seen.add(key)
            translated.append(item)

    return translated
