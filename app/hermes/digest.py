"""Daily Telegram digest builder for 0..N dynamic search profiles (zero PII)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.backend.api.service import get_scraper_health, list_jobs, list_track_summaries
from app.shared.config import RuntimeBundle
from app.shared.contracts import ScraperRunStatus


def build_daily_digest(
    bundle: RuntimeBundle,
    *,
    dashboard_url: str = "http://localhost:8000",
    top_per_track: int = 5,
) -> dict[str, Any]:
    """Assemble a PII-free structured daily digest across 0..N dynamic tracks."""
    health = get_scraper_health(bundle)
    summaries = list_track_summaries(bundle).tracks

    degraded_ingestors = [
        {
            "ingestor_id": item.ingestor_id,
            "consecutive_errors": item.consecutive_errors,
            "error_message": item.error_message,
        }
        for item in health.ingestors
        if item.enabled and item.last_status == ScraperRunStatus.ERROR
    ]

    track_blocks: list[dict[str, Any]] = []
    for summary in summaries:
        if not summary.enabled:
            continue
        jobs_resp = list_jobs(
            bundle,
            track_id=summary.track_id,
            prefilter_only=True,
            limit=top_per_track,
        )
        top_offers = [
            {
                "job_id": item.job.id,
                "title": item.job.title,
                "company": item.job.company,
                "location": item.job.location,
                "work_mode": item.job.work_mode.value if item.job.work_mode else None,
                "url": item.job.url,
                "score_grade": (
                    item.match.score_grade.value if item.match and item.match.score_grade else None
                ),
                "score_numeric": item.match.score_numeric if item.match else None,
                "lexical_score": item.match.lexical_score if item.match else None,
                "top_lexical_terms": (
                    [hit.term for hit in item.match.lexical_breakdown.matched_terms[:3]]
                    if item.match and item.match.lexical_breakdown
                    else []
                ),
                "application_status": (item.application.status.value if item.application else None),
            }
            for item in jobs_resp.items
        ]
        track_blocks.append(
            {
                "track_id": summary.track_id,
                "display_name": summary.display_name,
                "matched_jobs_count": summary.matched_jobs_count,
                "scored_jobs_count": summary.scored_jobs_count,
                "pending_score_count": summary.pending_score_count,
                "applications_count": summary.applications_count,
                "top_offers": top_offers,
            }
        )

    return {
        "generated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "dashboard_url": dashboard_url.rstrip("/"),
        "total_jobs": health.total_jobs,
        "active_tracks": health.active_tracks,
        "scraper_status": health.status,
        "degraded_ingestors": degraded_ingestors,
        "tracks": track_blocks,
    }


def format_digest_telegram(digest: dict[str, Any]) -> str:
    """Format a structured digest payload into a concise, readable Telegram message."""
    dashboard_url = digest.get("dashboard_url", "http://localhost:8000")
    tracks = digest.get("tracks", [])

    if not tracks:
        return "\n".join(
            [
                "job-hunter — Resumen diario",
                "Todavía no hay perfiles activos configurados (0 tracks).",
                "Activá la skill `profile-onboarding` en este chat para crear tu banco de hechos "
                "y tus perfiles de búsqueda.",
                f"Dashboard local: {dashboard_url}",
            ]
        )

    lines = [
        "job-hunter — Resumen diario",
        f"Ofertas en base: {digest['total_jobs']} | Perfiles activos: {digest['active_tracks']} "
        f"| Conectores: {digest['scraper_status']}",
        f"Dashboard: {dashboard_url}",
    ]

    degraded = digest.get("degraded_ingestors", [])
    if degraded:
        lines.append("")
        lines.append("Alertas de conectores:")
        for item in degraded:
            err = item.get("error_message") or "error"
            lines.append(
                f"- {item['ingestor_id']}: {item['consecutive_errors']} errores seguidos ({err})"
            )

    for block in tracks:
        lines.append("")
        lines.append(
            f"[{block['display_name']}] ({block['track_id']}) — "
            f"Coincidencias: {block['matched_jobs_count']} | "
            f"Puntuadas: {block['scored_jobs_count']} | "
            f"Pendientes: {block['pending_score_count']}"
        )
        top_offers = block.get("top_offers", [])
        if not top_offers:
            lines.append("  Sin ofertas destacadas todavía.")
            continue
        for offer in top_offers:
            grade = offer["score_grade"] or "-"
            if offer["score_numeric"] is not None:
                score = f" ({offer['score_numeric']:.0f})"
            elif offer.get("lexical_score") is not None:
                score = f" (léx {offer['lexical_score']:.0f})"
            else:
                score = ""
            lines.append(
                f"  - [{grade}{score}] {offer['title']} — {offer['company']} ({offer['url']})"
            )

    return "\n".join(lines)
