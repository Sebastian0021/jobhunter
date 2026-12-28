"""Observability helpers (non-blocking Healthchecks.io dead-man's switch pings)."""

from app.backend.observability.healthchecks import HealthchecksClient

__all__ = ["HealthchecksClient"]
