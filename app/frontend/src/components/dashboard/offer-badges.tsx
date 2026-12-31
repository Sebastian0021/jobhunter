import { AlertTriangleIcon, BotIcon, FileCheck2Icon } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type {
  ApplicationStatus,
  ApplicationSummaryView,
  TrackColorKey,
  TrackMatchView,
} from "@/lib/api"
import {
  STATUS_META,
  formatUnifiedScore,
  gradeBadgeVariant,
  hasCvQaWarnings,
  resolveTrackColor,
} from "@/lib/format"
import { cn } from "@/lib/utils"

interface TrackColorDotProps {
  trackId: string | null | undefined
  color: TrackColorKey | null | undefined
  className?: string
}

export function TrackColorDot({ trackId, color, className }: TrackColorDotProps) {
  const style = resolveTrackColor(trackId, color)
  return (
    <span
      aria-hidden="true"
      className={cn("inline-block size-2 shrink-0 rounded-full", style.dotClass, className)}
    />
  )
}

interface UnifiedScoreBadgeProps {
  match: Pick<TrackMatchView, "score_grade" | "score_numeric" | "lexical_score"> | null | undefined
  className?: string
}

export function UnifiedScoreBadge({ match, className }: UnifiedScoreBadgeProps) {
  const score = formatUnifiedScore(match)
  if (score.mode === "none") return null

  const badge = (
    <Badge
      variant={
        score.mode === "ai"
          ? score.grade
            ? gradeBadgeVariant(score.grade)
            : "secondary"
          : "outline"
      }
      className={cn("shrink-0 font-mono", className)}
    >
      {score.mode === "ai" && <BotIcon data-icon="inline-start" aria-hidden="true" />}
      {score.label}
    </Badge>
  )

  return (
    <Tooltip>
      <TooltipTrigger render={<span className="inline-flex shrink-0" />}>
        {badge}
      </TooltipTrigger>
      <TooltipContent>{score.tooltip}</TooltipContent>
    </Tooltip>
  )
}

interface ApplicationStatusBadgeProps {
  status: ApplicationStatus
  className?: string
}

export function ApplicationStatusBadge({ status, className }: ApplicationStatusBadgeProps) {
  const meta = STATUS_META[status]
  const Icon = meta.icon
  return (
    <Badge variant={meta.badgeVariant} className={className}>
      {status === "new" ? (
        <span aria-hidden="true" className="size-1.5 rounded-full bg-primary" />
      ) : (
        <Icon data-icon="inline-start" aria-hidden="true" />
      )}
      {meta.label}
    </Badge>
  )
}

interface CvStatusBadgesProps {
  application: ApplicationSummaryView | null | undefined
  cvEnabled: boolean
}

export function CvStatusBadges({ application, cvEnabled }: CvStatusBadgesProps) {
  if (!cvEnabled || !application) return null
  const variantKeys = Object.keys(application.cv_variants ?? {})
    .map((key) => key.toUpperCase())
    .sort()
  const hasPdf = application.has_cv_pdf || variantKeys.length > 0
  const hasWarnings = hasCvQaWarnings(application)

  if (!hasPdf && !hasWarnings) return null

  return (
    <>
      {hasPdf && (
        <Badge variant="secondary">
          <FileCheck2Icon data-icon="inline-start" aria-hidden="true" />
          {variantKeys.length > 0 ? `PDF ${variantKeys.join("/")}` : "PDF"}
        </Badge>
      )}
      {hasWarnings && (
        <Tooltip>
          <TooltipTrigger render={<span className="inline-flex" />}>
            <Badge
              variant="outline"
              aria-label="PDF con observaciones para revisar"
              className="border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
            >
              <AlertTriangleIcon data-icon="inline-start" aria-hidden="true" />
              Revisar
            </Badge>
          </TooltipTrigger>
          <TooltipContent>PDF con observaciones para revisar antes de enviar</TooltipContent>
        </Tooltip>
      )}
    </>
  )
}
