"""Shared pytest test doubles and helpers across unit and canary suites."""

from __future__ import annotations

from app.backend.ingestors.base import BaseIngestor
from app.shared.contracts import JobOffer


class StaticTestIngestor(BaseIngestor):
    """Deterministic in-memory ingestor for offline pipeline and scoring tests."""

    def __init__(self, ingestor_id: str, offers: list[JobOffer]) -> None:
        self._id = ingestor_id
        self._offers = list(offers)

    @property
    def ingestor_id(self) -> str:
        return self._id

    def fetch(self) -> list[JobOffer]:
        return list(self._offers)
