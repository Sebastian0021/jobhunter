/** Agnostic formatting helpers, unified icon glossary, and track color tokens. */
import {
  ArchiveIcon,
  BanIcon,
  BookmarkIcon,
  CalendarCheckIcon,
  CircleDotIcon,
  FileCheck2Icon,
  type LucideIcon,
  MessageSquareIcon,
  SendIcon,
  TrophyIcon,
} from "lucide-react"

import type {
  ApplicationStatus,
  ApplicationSummaryView,
  CvLanguageOption,
  QaViolationView,
  SalaryPeriod,
  ScoreGrade,
  TrackColorKey,
  TrackMatchView,
} from "@/lib/api"

export type OffersStatusFilter =
  | "pending"
  | "new"
  | "shortlisted"
  | "prepared"
  | "applied_all"

export interface TrackColorStyle {
  key: TrackColorKey
  label: string
  dotClass: string
  badgeClass: string
  borderClass: string
}

export const TRACK_COLOR_KEYS: TrackColorKey[] = [
  "slate",
  "blue",
  "emerald",
  "amber",
  "violet",
  "rose",
  "cyan",
  "orange",
]

export const TRACK_COLOR_STYLES: Record<TrackColorKey, TrackColorStyle> = {
  slate: {
    key: "slate",
    label: "Pizarra",
    dotClass: "bg-slate-500 dark:bg-slate-400",
    badgeClass:
      "border-slate-500/30 bg-slate-500/10 text-slate-700 dark:text-slate-300",
    borderClass: "border-slate-500/40",
  },
  blue: {
    key: "blue",
    label: "Azul",
    dotClass: "bg-blue-500 dark:bg-blue-400",
    badgeClass:
      "border-blue-500/30 bg-blue-500/10 text-blue-700 dark:text-blue-300",
    borderClass: "border-blue-500/40",
  },
  emerald: {
    key: "emerald",
    label: "Esmeralda",
    dotClass: "bg-emerald-500 dark:bg-emerald-400",
    badgeClass:
      "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
    borderClass: "border-emerald-500/40",
  },
  amber: {
    key: "amber",
    label: "Ámbar",
    dotClass: "bg-amber-500 dark:bg-amber-400",
    badgeClass:
      "border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-300",
    borderClass: "border-amber-500/40",
  },
  violet: {
    key: "violet",
    label: "Violeta",
    dotClass: "bg-violet-500 dark:bg-violet-400",
    badgeClass:
      "border-violet-500/30 bg-violet-500/10 text-violet-700 dark:text-violet-300",
    borderClass: "border-violet-500/40",
  },
  rose: {
    key: "rose",
    label: "Rosa",
    dotClass: "bg-rose-500 dark:bg-rose-400",
    badgeClass:
      "border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300",
    borderClass: "border-rose-500/40",
  },
  cyan: {
    key: "cyan",
    label: "Cian",
    dotClass: "bg-cyan-500 dark:bg-cyan-400",
    badgeClass:
      "border-cyan-500/30 bg-cyan-500/10 text-cyan-800 dark:text-cyan-300",
    borderClass: "border-cyan-500/40",
  },
  orange: {
    key: "orange",
    label: "Naranja",
    dotClass: "bg-orange-500 dark:bg-orange-400",
    badgeClass:
      "border-orange-500/30 bg-orange-500/10 text-orange-800 dark:text-orange-300",
    borderClass: "border-orange-500/40",
  },
}

/** Resolve explicit track color or assign a deterministic fallback from trackId. */
export function resolveTrackColor(
  trackId: string | null | undefined,
  color: TrackColorKey | null | undefined
): TrackColorStyle {
  if (color && color in TRACK_COLOR_STYLES) {
    return TRACK_COLOR_STYLES[color]
  }
  const seed = (trackId ?? "").trim()
  let hash = 2166136261
  for (let i = 0; i < seed.length; i += 1) {
    hash ^= seed.charCodeAt(i)
    hash = Math.imul(hash, 16777619)
  }
  const index = (hash >>> 0) % TRACK_COLOR_KEYS.length
  return TRACK_COLOR_STYLES[TRACK_COLOR_KEYS[index]]
}

export const APPLICATION_STATUS_LABELS: Record<ApplicationStatus, string> = {
  new: "Nueva",
  shortlisted: "Guardada",
  prepared: "CV listo",
  applied: "Postulada",
  replied: "Con respuesta",
  interview: "Entrevista",
  offer: "Oferta recibida",
  rejected: "Descartada",
  archived: "Archivada",
}

export interface StatusMeta {
  label: string
  icon: LucideIcon
  badgeVariant: "default" | "secondary" | "outline" | "destructive"
  iconClass: string
}

export const STATUS_META: Record<ApplicationStatus, StatusMeta> = {
  new: {
    label: APPLICATION_STATUS_LABELS.new,
    icon: CircleDotIcon,
    badgeVariant: "outline",
    iconClass: "text-primary",
  },
  shortlisted: {
    label: APPLICATION_STATUS_LABELS.shortlisted,
    icon: BookmarkIcon,
    badgeVariant: "secondary",
    iconClass: "text-primary",
  },
  prepared: {
    label: APPLICATION_STATUS_LABELS.prepared,
    icon: FileCheck2Icon,
    badgeVariant: "secondary",
    iconClass: "text-emerald-600 dark:text-emerald-400",
  },
  applied: {
    label: APPLICATION_STATUS_LABELS.applied,
    icon: SendIcon,
    badgeVariant: "default",
    iconClass: "text-primary-foreground",
  },
  replied: {
    label: APPLICATION_STATUS_LABELS.replied,
    icon: MessageSquareIcon,
    badgeVariant: "secondary",
    iconClass: "text-blue-600 dark:text-blue-400",
  },
  interview: {
    label: APPLICATION_STATUS_LABELS.interview,
    icon: CalendarCheckIcon,
    badgeVariant: "default",
    iconClass: "text-primary-foreground",
  },
  offer: {
    label: APPLICATION_STATUS_LABELS.offer,
    icon: TrophyIcon,
    badgeVariant: "default",
    iconClass: "text-amber-300 dark:text-amber-700",
  },
  rejected: {
    label: APPLICATION_STATUS_LABELS.rejected,
    icon: BanIcon,
    badgeVariant: "destructive",
    iconClass: "text-destructive",
  },
  archived: {
    label: APPLICATION_STATUS_LABELS.archived,
    icon: ArchiveIcon,
    badgeVariant: "outline",
    iconClass: "text-muted-foreground",
  },
}

export const ACTIVE_KANBAN_STATUSES: ApplicationStatus[] = [
  "shortlisted",
  "prepared",
  "applied",
  "replied",
  "interview",
  "offer",
]

export const CLOSED_KANBAN_STATUSES: ApplicationStatus[] = ["rejected", "archived"]

export const MOVED_OUT_STATUSES: ReadonlySet<ApplicationStatus> = new Set<ApplicationStatus>([
  "applied",
  "replied",
  "interview",
  "offer",
  "rejected",
  "archived",
])

export const ALL_APPLICATION_STATUSES: ApplicationStatus[] = [
  "new",
  ...ACTIVE_KANBAN_STATUSES,
  ...CLOSED_KANBAN_STATUSES,
]

export const WORK_MODE_LABELS: Record<string, string> = {
  remote: "Remoto",
  hybrid: "Híbrido",
  onsite: "Presencial",
}

export const CV_LANGUAGE_LABELS: Record<CvLanguageOption, string> = {
  es: "Español",
  en: "Inglés",
  both: "Ambos",
}

export const SALARY_PERIOD_LABELS: Record<SalaryPeriod, string> = {
  hourly: "Por hora",
  monthly: "Mensual",
  yearly: "Anual",
}

export interface UnifiedScoreResult {
  mode: "ai" | "base" | "none"
  label: string
  grade: ScoreGrade | null
  tooltip: string
}

export function formatUnifiedScore(
  match: Pick<TrackMatchView, "score_grade" | "score_numeric" | "lexical_score"> | null | undefined
): UnifiedScoreResult {
  if (!match) {
    return { mode: "none", label: "", grade: null, tooltip: "" }
  }
  const hasAi = match.score_grade != null || match.score_numeric != null
  if (hasAi) {
    const rounded = match.score_numeric != null ? Math.round(match.score_numeric) : null
    let label = ""
    if (match.score_grade && rounded != null) {
      label = `${match.score_grade} · ${rounded}`
    } else if (match.score_grade) {
      label = match.score_grade
    } else if (rounded != null) {
      label = String(rounded)
    }
    return {
      mode: "ai",
      label,
      grade: match.score_grade ?? null,
      tooltip: "Afinidad evaluada con IA",
    }
  }
  if (match.lexical_score != null) {
    return {
      mode: "base",
      label: String(Math.round(match.lexical_score)),
      grade: null,
      tooltip: "Afinidad automática según palabras clave, ubicación y portal",
    }
  }
  return { mode: "none", label: "", grade: null, tooltip: "" }
}

export interface CvPdfVariantLink {
  lang: string
  label: string
  url: string
}

export interface CvQaWarningGroup {
  lang: string
  label: string
  warnings: QaViolationView[]
}

const VARIANT_ORDER = ["es", "en"]

function compareVariantLangs(langA: string, langB: string): number {
  const idxA = VARIANT_ORDER.indexOf(langA.toLowerCase())
  const idxB = VARIANT_ORDER.indexOf(langB.toLowerCase())
  if (idxA !== -1 && idxB !== -1) return idxA - idxB
  if (idxA !== -1) return -1
  if (idxB !== -1) return 1
  return langA.localeCompare(langB)
}

export function resolveCvPdfLinks(
  application: ApplicationSummaryView | null | undefined,
  fallbackUrl: string | null
): CvPdfVariantLink[] {
  if (!application) return []
  const variants = application.cv_variants ?? {}
  const entries = Object.entries(variants).filter(([, url]) => Boolean(url && url.trim()))
  if (entries.length > 0) {
    entries.sort(([langA], [langB]) => compareVariantLangs(langA, langB))
    return entries.map(([lang, url]) => ({
      lang,
      label: lang.toUpperCase(),
      url,
    }))
  }
  if (application.has_cv_pdf && fallbackUrl) {
    return [{ lang: "default", label: "", url: fallbackUrl }]
  }
  return []
}

export function resolveCvQaWarningGroups(
  warningsByLang: Record<string, QaViolationView[]> | null | undefined
): CvQaWarningGroup[] {
  if (!warningsByLang) return []
  return Object.entries(warningsByLang)
    .filter(([, list]) => Array.isArray(list) && list.length > 0)
    .sort(([langA], [langB]) => compareVariantLangs(langA, langB))
    .map(([lang, warnings]) => ({
      lang,
      label: lang.toLowerCase() === "default" ? "PDF" : lang.toUpperCase(),
      warnings,
    }))
}

export function hasCvQaWarnings(
  application: ApplicationSummaryView | null | undefined
): boolean {
  return resolveCvQaWarningGroups(application?.cv_qa_warnings).length > 0
}

export function getVariantQaWarnings(
  warningsByLang: Record<string, QaViolationView[]> | null | undefined,
  lang: string
): QaViolationView[] {
  if (!warningsByLang) return []
  const direct = warningsByLang[lang]
  if (Array.isArray(direct) && direct.length > 0) return direct
  const lower = lang.toLowerCase()
  if (lower === "default") {
    return resolveCvQaWarningGroups(warningsByLang).flatMap((group) => group.warnings)
  }
  for (const [key, list] of Object.entries(warningsByLang)) {
    if (key.toLowerCase() === lower && Array.isArray(list) && list.length > 0) {
      return list
    }
  }
  return []
}

const KNOWN_ANSWER_LABELS: Record<string, string> = {
  introduction: "Presentación breve",
  salary_note: "Expectativa salarial",
  availability_note: "Disponibilidad",
}

export function formatAnswerLabel(key: string): string {
  const known = KNOWN_ANSWER_LABELS[key]
  if (known) return known
  const spaced = key.replace(/[_-]+/g, " ").trim()
  return spaced ? spaced[0].toUpperCase() + spaced.slice(1) : key
}

export function formatSalaryRange(
  min: number | null | undefined,
  max: number | null | undefined,
  currency: string | null | undefined
): string | null {
  if (min == null && max == null) return null
  const fmt = (value: number) =>
    new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 }).format(value)
  const unit = currency?.trim() ? `${currency.trim()} ` : ""
  if (min != null && max != null && min !== max) {
    return `${unit}${fmt(min)} – ${fmt(max)}`
  }
  const single = min ?? max
  return single != null ? `${unit}${fmt(single)}` : null
}

export function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return "Sin fecha"
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return iso
  return new Intl.DateTimeFormat(undefined, {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }).format(parsed)
}

export function gradeBadgeVariant(
  grade: ScoreGrade | null | undefined
): "default" | "secondary" | "outline" | "destructive" {
  if (grade === "A") return "default"
  if (grade === "B" || grade === "C") return "secondary"
  if (grade === "F") return "destructive"
  return "outline"
}

export function statusBadgeVariant(
  status: ApplicationStatus
): "default" | "secondary" | "outline" | "destructive" {
  return STATUS_META[status].badgeVariant
}

export function formatSignedWeight(weight: number): string {
  const formatted = Number.isInteger(weight) ? String(weight) : weight.toFixed(1)
  return weight > 0 ? `+${formatted}` : formatted
}

export function weightBadgeVariant(
  weight: number
): "default" | "secondary" | "destructive" {
  if (weight < 0) return "destructive"
  if (weight >= 5) return "default"
  return "secondary"
}
