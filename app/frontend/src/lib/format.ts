/** Agnostic formatting helpers (zero hardcoded currencies, countries, or profiles). */
import type {
  ApplicationStatus,
  ApplicationSummaryView,
  CvLanguageOption,
  QaViolationView,
  SalaryPeriod,
  ScoreGrade,
} from "@/lib/api"

export const APPLICATION_STATUS_LABELS: Record<ApplicationStatus, string> = {
  new: "Nueva",
  shortlisted: "Preseleccionada",
  prepared: "CV preparado",
  applied: "Postulada",
  replied: "Con respuesta",
  interview: "Entrevista",
  offer: "Oferta recibida",
  rejected: "Descartada",
  archived: "Archivada",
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

export function formatAiScoreLabel(
  grade: ScoreGrade | null | undefined,
  numeric: number | null | undefined
): string | null {
  const rounded = numeric != null ? Math.round(numeric) : null
  if (grade && rounded != null) return `IA ${grade} · ${rounded}`
  if (grade) return `IA ${grade}`
  if (rounded != null) return `IA ${rounded}`
  return null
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
  if (status === "offer" || status === "interview" || status === "applied") {
    return "default"
  }
  if (status === "prepared" || status === "replied" || status === "shortlisted") {
    return "secondary"
  }
  if (status === "rejected") return "destructive"
  return "outline"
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
