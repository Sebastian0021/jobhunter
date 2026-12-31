import * as React from "react"
import {
  AlertTriangleIcon,
  BanIcon,
  CheckCircle2Icon,
  ChevronDownIcon,
  ClipboardCopyIcon,
  DownloadIcon,
  ExternalLinkIcon,
  FileDownIcon,
  FileTextIcon,
  LanguagesIcon,
  MailIcon,
  MapPinIcon,
  ShieldAlertIcon,
  ShieldCheckIcon,
  SparklesIcon,
} from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { toast } from "@/components/ui/toast"
import {
  ApiError,
  type ApplicationStatus,
  type CvLanguageOption,
  type JobDetailResponse,
  type QaViolationView,
  type TrackSummary,
  type UserSummary,
  enrichUserJob,
  getUserCvPdfUrl,
  prepareUserJobCv,
  rejectUserJob,
  scoreUserJobForTrack,
  updateUserApplication,
} from "@/lib/api"
import {
  ALL_APPLICATION_STATUSES,
  APPLICATION_STATUS_LABELS,
  CV_LANGUAGE_LABELS,
  WORK_MODE_LABELS,
  formatAiScoreLabel,
  formatAnswerLabel,
  formatSalaryRange,
  formatShortDate,
  formatSignedWeight,
  getVariantQaWarnings,
  gradeBadgeVariant,
  resolveCvPdfLinks,
  resolveCvQaWarningGroups,
  statusBadgeVariant,
  weightBadgeVariant,
} from "@/lib/format"
import { cn } from "@/lib/utils"

interface OfferDossierProps {
  userId: string
  user: UserSummary
  detail: JobDetailResponse | null
  loading: boolean
  activeTrack: TrackSummary | null
  onMutated: () => Promise<void>
  onDetailUpdated?: (detail: JobDetailResponse) => void
  onJobRejected?: (jobId: number) => void
}

const CV_LANGUAGE_OPTIONS: CvLanguageOption[] = ["es", "en", "both"]

export function OfferDossier({
  userId,
  user,
  detail,
  loading,
  activeTrack,
  onMutated,
  onDetailUpdated,
  onJobRejected,
}: OfferDossierProps) {
  const trackId =
    activeTrack?.track_id ??
    detail?.matches[0]?.track_id ??
    detail?.applications[0]?.track_id ??
    null

  const currentMatch = React.useMemo(
    () => (trackId ? detail?.matches.find((m) => m.track_id === trackId) ?? null : null),
    [detail, trackId]
  )

  const currentApp = React.useMemo(
    () => (trackId ? detail?.applications.find((a) => a.track_id === trackId) ?? null : null),
    [detail, trackId]
  )

  const cvEnabled = activeTrack ? activeTrack.effective_cv_enabled : user.cv_enabled
  const defaultCvLanguage: CvLanguageOption = activeTrack?.cv_settings?.default_language ?? "es"

  const fallbackPdfUrl =
    detail && cvEnabled && currentApp?.has_cv_pdf && trackId
      ? (currentApp.cv_download_url ?? getUserCvPdfUrl(userId, detail.job.id, trackId))
      : null
  const cvPdfLinks = cvEnabled ? resolveCvPdfLinks(currentApp, fallbackPdfUrl) : []
  const hasAnyCvPdf = cvPdfLinks.length > 0
  const persistedWarningGroups = React.useMemo(
    () => resolveCvQaWarningGroups(currentApp?.cv_qa_warnings),
    [currentApp?.cv_qa_warnings]
  )

  const [scoring, setScoring] = React.useState(false)
  const [preparing, setPreparing] = React.useState(false)
  const [enriching, setEnriching] = React.useState(false)
  const [savingApp, setSavingApp] = React.useState(false)
  const [rejecting, setRejecting] = React.useState(false)
  const [confirmReject, setConfirmReject] = React.useState(false)
  const [cvLanguage, setCvLanguage] = React.useState<CvLanguageOption>(defaultCvLanguage)
  const [advancedOpen, setAdvancedOpen] = React.useState(() =>
    Boolean(hasAnyCvPdf || persistedWarningGroups.length > 0)
  )
  const [notes, setNotes] = React.useState(() => currentApp?.notes ?? "")
  const [statusValue, setStatusValue] = React.useState<ApplicationStatus>(
    () => currentApp?.status ?? "shortlisted"
  )
  const [evidenceCount, setEvidenceCount] = React.useState<number | null>(null)
  const [qaViolations, setQaViolations] = React.useState<QaViolationView[]>([])
  const [actionError, setActionError] = React.useState<string | null>(null)

  React.useEffect(() => {
    setCvLanguage(defaultCvLanguage)
  }, [defaultCvLanguage])

  React.useEffect(() => {
    setNotes(currentApp?.notes ?? "")
    setStatusValue(currentApp?.status ?? "shortlisted")
    if (hasAnyCvPdf || persistedWarningGroups.length > 0) {
      setAdvancedOpen(true)
    }
  }, [
    currentApp?.updated_at,
    currentApp?.status,
    currentApp?.notes,
    hasAnyCvPdf,
    persistedWarningGroups.length,
  ])

  if (loading) {
    return (
      <Card>
        <CardHeader>
          <Skeleton className="h-6 w-2/3" />
          <Skeleton className="h-4 w-1/2" />
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-36 w-full" />
        </CardContent>
      </Card>
    )
  }

  if (!detail) {
    return (
      <Card>
        <CardContent className="py-12">
          <Empty>
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <FileTextIcon />
              </EmptyMedia>
              <EmptyTitle>Seleccioná una oferta</EmptyTitle>
              <EmptyDescription>
                Elegí cualquier vacante de la lista para revisar su puntaje, abrir el aviso
                original, registrar tu postulación o rechazarla definitivamente.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        </CardContent>
      </Card>
    )
  }

  const { job } = detail
  const salaryLabel = formatSalaryRange(job.salary_min, job.salary_max, job.currency)

  const statusSelectItems = ALL_APPLICATION_STATUSES.map((st) => ({
    label: APPLICATION_STATUS_LABELS[st],
    value: st,
  }))

  const handleCopyText = async (label: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      toast.add({ title: `Copiado: ${label}`, description: text, type: "success" })
    } catch {
      toast.add({
        title: "No se pudo acceder al portapapeles",
        description: "Seleccioná el texto manualmente para copiarlo.",
        type: "warning",
      })
    }
  }

  const handleRejectPermanent = async () => {
    if (!confirmReject) {
      setConfirmReject(true)
      return
    }
    setRejecting(true)
    setActionError(null)
    try {
      await rejectUserJob(userId, job.id, trackId ?? undefined)
      toast.add({
        title: "Oferta rechazada definitivamente",
        description: "No volverá a aparecer en tus próximas búsquedas.",
        type: "success",
      })
      setConfirmReject(false)
      if (onJobRejected) {
        onJobRejected(job.id)
      } else {
        await onMutated()
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "No se pudo rechazar la oferta."
      setActionError(msg)
      toast.add({ title: "Error al rechazar", description: msg, type: "error" })
    } finally {
      setRejecting(false)
    }
  }

  const handleScore = async () => {
    if (!trackId) return
    setScoring(true)
    setActionError(null)
    try {
      const match = await scoreUserJobForTrack(userId, job.id, trackId)
      toast.add({
        title: `Oferta calificada: grado ${match.score_grade ?? "—"}`,
        description: match.score_numeric != null ? `Puntaje ${match.score_numeric}/100` : undefined,
        type: "success",
      })
      await onMutated()
    } catch (err) {
      const msg = err instanceof Error ? err.message : "No se pudo calificar la oferta."
      setActionError(msg)
      toast.add({ title: "Error al calificar", description: msg, type: "error" })
    } finally {
      setScoring(false)
    }
  }

  const handleEnrichDescription = async () => {
    setEnriching(true)
    setActionError(null)
    try {
      const result = await enrichUserJob(userId, job.id, trackId ?? undefined)
      onDetailUpdated?.(result.detail)
      const delta = result.new_length - result.previous_length
      if (result.enriched && delta > 0) {
        toast.add({
          title: "Descripción completa cargada",
          description: `Se sumaron +${delta} caracteres (${result.new_length} en total) y se recalculó el puntaje léxico.`,
          type: "success",
        })
      } else if (result.enriched) {
        toast.add({
          title: "Descripción actualizada",
          description: `${result.new_length} caracteres disponibles · puntaje léxico recalculado.`,
          type: "success",
        })
      } else {
        toast.add({
          title: "La descripción ya estaba completa",
          description: `El portal no devolvió texto adicional (${result.new_length} caracteres).`,
          type: "info",
        })
      }
      await onMutated()
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "No se pudo descargar la descripción completa."
      setActionError(msg)
      toast.add({
        title: "Error al cargar descripción completa",
        description: msg,
        type: "error",
      })
    } finally {
      setEnriching(false)
    }
  }

  const handlePrepareCv = async () => {
    if (!trackId) return
    setPreparing(true)
    setQaViolations([])
    setActionError(null)
    try {
      const result = await prepareUserJobCv(userId, job.id, trackId, cvLanguage)
      const warnings = result.qa_warnings ?? []
      const nextApplications = detail.applications.some(
        (app) => app.track_id === result.application.track_id
      )
        ? detail.applications.map((app) =>
            app.track_id === result.application.track_id ? result.application : app
          )
        : [...detail.applications, result.application]
      onDetailUpdated?.({
        ...detail,
        applications: nextApplications,
      })
      setEvidenceCount(result.evidence_ids_used.length)
      const pageSummary = Object.entries(result.page_counts ?? {})
        .map(([lang, pages]) => `${lang.toUpperCase()} (${pages} pág.)`)
        .join(" · ")
      if (warnings.length > 0) {
        const warnCount = warnings.length
        toast.add({
          title: "PDF generado con observaciones",
          description: pageSummary
            ? `${pageSummary} — Revisá ${warnCount} ${warnCount === 1 ? "advertencia" : "advertencias"} antes de enviar.`
            : `Revisá ${warnCount} ${warnCount === 1 ? "advertencia" : "advertencias"} antes de enviar.`,
          type: "warning",
        })
      } else {
        toast.add({
          title: "CV verificado y listo para descargar",
          description: pageSummary
            ? `${pageSummary} — ${result.evidence_ids_used.length} evidencias validadas.`
            : `${result.evidence_ids_used.length} evidencias validadas sin alucinaciones.`,
          type: "success",
        })
      }
      await onMutated()
    } catch (err) {
      if (err instanceof ApiError && err.status === 422 && err.violations.length > 0) {
        setQaViolations(err.violations)
        setAdvancedOpen(true)
        toast.add({
          title: "Compuerta anti-alucinación activada",
          description: "El borrador fue bloqueado antes de compilar el PDF.",
          type: "error",
        })
      } else {
        const msg = err instanceof Error ? err.message : "No se pudo generar el CV."
        setActionError(msg)
        toast.add({ title: "Error al preparar el CV", description: msg, type: "error" })
      }
    } finally {
      setPreparing(false)
    }
  }

  const handleSaveApplication = async (nextStatus: ApplicationStatus) => {
    if (!trackId) return
    setSavingApp(true)
    setActionError(null)
    try {
      await updateUserApplication(userId, job.id, trackId, {
        status: nextStatus,
        notes: notes.trim() || null,
      })
      setStatusValue(nextStatus)
      toast.add({
        title:
          nextStatus === "applied"
            ? "Postulación registrada"
            : `Estado actualizado a ${APPLICATION_STATUS_LABELS[nextStatus]}`,
        type: "success",
      })
      await onMutated()
    } catch (err) {
      const msg = err instanceof Error ? err.message : "No se pudo actualizar la postulación."
      setActionError(msg)
      toast.add({ title: "Error al guardar estado", description: msg, type: "error" })
    } finally {
      setSavingApp(false)
    }
  }

  const formAnswerEntries = Object.entries(currentApp?.form_answers ?? {}).filter(
    ([, val]) => val.trim().length > 0
  )
  const aiScoreLabel = formatAiScoreLabel(currentMatch?.score_grade, currentMatch?.score_numeric)

  return (
    <Card>
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <CardTitle className="text-xl leading-snug">{job.title}</CardTitle>
            <CardDescription className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-foreground">{job.company}</span>
              {job.location && (
                <span className="inline-flex items-center gap-1">
                  <MapPinIcon className="size-3.5" aria-hidden="true" />
                  {job.location}
                </span>
              )}
              {job.work_mode && (
                <Badge variant="outline">
                  {WORK_MODE_LABELS[job.work_mode] ?? job.work_mode}
                </Badge>
              )}
              {salaryLabel && <Badge variant="secondary">{salaryLabel}</Badge>}
              <Badge variant="outline">{job.source_id}</Badge>
            </CardDescription>
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-2">
            {aiScoreLabel ? (
              <>
                <Badge
                  variant={
                    currentMatch?.score_grade
                      ? gradeBadgeVariant(currentMatch.score_grade)
                      : "secondary"
                  }
                  className="font-mono"
                >
                  {aiScoreLabel}
                </Badge>
                {currentMatch?.lexical_score != null && (
                  <Badge variant="outline" className="font-mono text-muted-foreground">
                    Léx {Math.round(currentMatch.lexical_score)}
                  </Badge>
                )}
              </>
            ) : (
              currentMatch?.lexical_score != null && (
                <Badge variant="outline" className="font-mono">
                  {Math.round(currentMatch.lexical_score)} pts
                </Badge>
              )
            )}
            {currentApp && (
              <Badge variant={statusBadgeVariant(currentApp.status)}>
                {APPLICATION_STATUS_LABELS[currentApp.status]}
              </Badge>
            )}
          </div>
        </div>
      </CardHeader>

      <CardContent className="flex flex-col gap-5">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="default"
            render={<a href={job.url} target="_blank" rel="noreferrer" />}
            nativeButton={false}
          >
            Abrir oferta original
            <ExternalLinkIcon data-icon="inline-end" />
          </Button>

          {trackId && (
            <Button
              variant="secondary"
              disabled={savingApp}
              onClick={() => void handleSaveApplication("applied")}
            >
              {savingApp ? (
                <Spinner data-icon="inline-start" />
              ) : (
                <CheckCircle2Icon data-icon="inline-start" />
              )}
              Me postulé
            </Button>
          )}

          {detail.contact_email && (
            <Button
              variant="outline"
              onClick={() => void handleCopyText("Email de contacto", detail.contact_email!)}
            >
              <MailIcon data-icon="inline-start" />
              Copiar email
            </Button>
          )}

          <Button
            variant="destructive"
            disabled={rejecting}
            onClick={() => void handleRejectPermanent()}
          >
            {rejecting ? (
              <Spinner data-icon="inline-start" />
            ) : (
              <BanIcon data-icon="inline-start" />
            )}
            {confirmReject ? "Confirmar rechazo definitivo" : "Rechazar definitivamente"}
          </Button>

          {confirmReject && !rejecting && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setConfirmReject(false)}
            >
              Cancelar
            </Button>
          )}
        </div>

        {detail.contact_email && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/35 px-3 py-2 text-xs">
            <div className="flex min-w-0 items-center gap-2">
              <MailIcon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
              <span className="text-muted-foreground">Email de contacto:</span>
              <span className="truncate font-mono text-foreground">{detail.contact_email}</span>
            </div>
            <Button
              size="xs"
              variant="ghost"
              onClick={() => void handleCopyText("Email de contacto", detail.contact_email!)}
            >
              <ClipboardCopyIcon data-icon="inline-start" />
              Copiar
            </Button>
          </div>
        )}

        {!trackId && (
          <Alert>
            <AlertTitle>Seleccioná un perfil para operar</AlertTitle>
            <AlertDescription>
              Elegí un perfil activo en la barra superior para registrar tu postulación o guardar
              notas sobre esta oferta.
            </AlertDescription>
          </Alert>
        )}

        {actionError && (
          <Alert variant="destructive">
            <ShieldAlertIcon />
            <AlertTitle>No se pudo completar la acción</AlertTitle>
            <AlertDescription>{actionError}</AlertDescription>
          </Alert>
        )}

        {currentMatch &&
          (currentMatch.lexical_breakdown != null || currentMatch.lexical_score != null) && (
            <section className="flex flex-col gap-3 rounded-lg border bg-card p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-medium text-foreground">
                  Desglose del puntaje
                </h3>
                <Badge variant="outline" className="font-mono">
                  {Math.round(
                    (currentMatch.lexical_breakdown?.total_score ??
                      currentMatch.lexical_score ??
                      0) * 10
                  ) / 10}{" "}
                  / 100
                </Badge>
              </div>

              {(currentMatch.lexical_breakdown?.matched_terms?.length ?? 0) > 0 ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  {(currentMatch.lexical_breakdown?.matched_terms ?? []).map((hit) => (
                    <Badge
                      key={`${hit.category}:${hit.term}`}
                      variant={weightBadgeVariant(hit.weight)}
                    >
                      <span>{hit.term}</span>
                      <span className="font-mono">{formatSignedWeight(hit.weight)}</span>
                    </Badge>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-muted-foreground">
                  Sin palabras clave ponderadas detectadas en esta oferta.
                </p>
              )}

              {currentMatch.lexical_breakdown &&
                (currentMatch.lexical_breakdown.location_bonus !== 0 ||
                  currentMatch.lexical_breakdown.source_bonus !== 0 ||
                  currentMatch.lexical_breakdown.freshness_bonus !== 0) && (
                  <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
                    {currentMatch.lexical_breakdown.location_bonus !== 0 && (
                      <span>
                        Ubicación{" "}
                        <span className="font-mono text-foreground">
                          {formatSignedWeight(currentMatch.lexical_breakdown.location_bonus)}
                        </span>
                      </span>
                    )}
                    {currentMatch.lexical_breakdown.source_bonus !== 0 && (
                      <span>
                        Portal{" "}
                        <span className="font-mono text-foreground">
                          {formatSignedWeight(currentMatch.lexical_breakdown.source_bonus)}
                        </span>
                      </span>
                    )}
                    {currentMatch.lexical_breakdown.freshness_bonus !== 0 && (
                      <span>
                        Frescura{" "}
                        <span className="font-mono text-foreground">
                          {formatSignedWeight(currentMatch.lexical_breakdown.freshness_bonus)}
                        </span>
                      </span>
                    )}
                  </div>
                )}
            </section>
          )}

        {trackId && (
          <section className="flex flex-col gap-3 rounded-lg border bg-muted/25 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-medium text-foreground">Seguimiento en Kanban</h3>
              {currentApp?.applied_at && (
                <span className="font-mono text-xs text-muted-foreground">
                  Postulada {formatShortDate(currentApp.applied_at)}
                </span>
              )}
            </div>

            <FieldGroup className="gap-3">
              <Field>
                <FieldLabel htmlFor="dossier-status">Estado</FieldLabel>
                <Select
                  items={statusSelectItems}
                  value={statusValue}
                  onValueChange={(next) => {
                    if (next) setStatusValue(next as ApplicationStatus)
                  }}
                >
                  <SelectTrigger id="dossier-status" className="w-56">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent alignItemWithTrigger={false}>
                    <SelectGroup>
                      {statusSelectItems.map((item) => (
                        <SelectItem key={item.value} value={item.value}>
                          {item.label}
                        </SelectItem>
                      ))}
                    </SelectGroup>
                  </SelectContent>
                </Select>
              </Field>

              <Field>
                <FieldLabel htmlFor="dossier-notes">Notas personales</FieldLabel>
                <Textarea
                  id="dossier-notes"
                  value={notes}
                  onChange={(event) => setNotes(event.target.value)}
                  placeholder="Contacto de recruiting, fecha de entrevista o comentarios..."
                  rows={2}
                />
              </Field>
            </FieldGroup>

            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                disabled={savingApp}
                onClick={() => void handleSaveApplication(statusValue)}
              >
                {savingApp && <Spinner data-icon="inline-start" />}
                Guardar estado y notas
              </Button>
            </div>
          </section>
        )}

        {cvEnabled && (
          <Collapsible
            open={advancedOpen}
            onOpenChange={setAdvancedOpen}
            className="rounded-lg border bg-muted/20"
          >
            <CollapsibleTrigger
              render={
                <button
                  type="button"
                  className="flex w-full items-center justify-between gap-2 px-4 py-3 text-left text-sm font-medium text-foreground transition-colors hover:bg-muted/40"
                />
              }
            >
              <span className="flex items-center gap-2">
                <SparklesIcon className="size-4 text-muted-foreground" aria-hidden="true" />
                CV PDF y evaluación IA (opcional)
                {aiScoreLabel && (
                  <Badge
                    variant={
                      currentMatch?.score_grade
                        ? gradeBadgeVariant(currentMatch.score_grade)
                        : "secondary"
                    }
                    className="font-mono"
                  >
                    {aiScoreLabel}
                  </Badge>
                )}
              </span>
              <ChevronDownIcon
                className={cn(
                  "size-4 text-muted-foreground transition-transform",
                  advancedOpen && "rotate-180"
                )}
                aria-hidden="true"
              />
            </CollapsibleTrigger>

            <CollapsibleContent className="border-t px-4 py-4">
              <div className="flex flex-col gap-4">
                <div className="flex flex-wrap items-center gap-2">
                  <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                    <LanguagesIcon className="size-3.5" aria-hidden="true" />
                    <span>Idioma del CV:</span>
                  </div>
                  <ToggleGroup
                    size="sm"
                    variant="outline"
                    spacing={0}
                    aria-label="Idioma del CV a generar"
                    value={[cvLanguage]}
                    onValueChange={(next) => {
                      const chosen = next[0]
                      if (chosen === "es" || chosen === "en" || chosen === "both") {
                        setCvLanguage(chosen)
                      }
                    }}
                  >
                    {CV_LANGUAGE_OPTIONS.map((lang) => (
                      <ToggleGroupItem key={lang} value={lang}>
                        {CV_LANGUAGE_LABELS[lang]}
                      </ToggleGroupItem>
                    ))}
                  </ToggleGroup>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    size="sm"
                    variant="default"
                    disabled={!trackId || preparing}
                    onClick={() => void handlePrepareCv()}
                  >
                    {preparing ? (
                      <Spinner data-icon="inline-start" />
                    ) : (
                      <ShieldCheckIcon data-icon="inline-start" />
                    )}
                    {hasAnyCvPdf
                      ? `Regenerar CV (${CV_LANGUAGE_LABELS[cvLanguage]})`
                      : `Preparar CV (${CV_LANGUAGE_LABELS[cvLanguage]})`}
                  </Button>

                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={!trackId || scoring}
                    onClick={() => void handleScore()}
                  >
                    {scoring ? (
                      <Spinner data-icon="inline-start" />
                    ) : (
                      <SparklesIcon data-icon="inline-start" />
                    )}
                    {currentMatch?.scored_at ? "Recalificar con IA" : "Evaluar con IA"}
                  </Button>

                  {cvPdfLinks.map((variant) => {
                    const variantWarnings = getVariantQaWarnings(
                      currentApp?.cv_qa_warnings,
                      variant.lang
                    )
                    const hasVariantWarnings = variantWarnings.length > 0
                    return (
                      <Button
                        key={variant.lang}
                        size="sm"
                        variant="outline"
                        title={
                          hasVariantWarnings
                            ? "Este PDF tiene observaciones para revisar antes de enviar"
                            : undefined
                        }
                        render={<a href={variant.url} target="_blank" rel="noreferrer" />}
                        nativeButton={false}
                      >
                        <FileDownIcon data-icon="inline-start" />
                        {variant.label ? `Descargar PDF (${variant.label})` : "Descargar PDF"}
                        {hasVariantWarnings && (
                          <AlertTriangleIcon
                            data-icon="inline-end"
                            className="text-amber-600 dark:text-amber-400"
                            aria-label="Con observaciones para revisar"
                          />
                        )}
                      </Button>
                    )
                  })}
                </div>

                {preparing && (
                  <div
                    role="status"
                    aria-live="polite"
                    className="flex items-start gap-2.5 rounded-lg border bg-background px-3 py-2.5 text-xs"
                  >
                    <Spinner className="mt-0.5 shrink-0 text-primary" />
                    <div className="flex flex-col gap-0.5">
                      <span className="font-medium text-foreground">
                        Generando CV ({CV_LANGUAGE_LABELS[cvLanguage]})
                      </span>
                      <span className="text-muted-foreground">
                        Redactando borrador ATS con IA → Validando contra Mi Carrera → Compilando
                        PDF offline...
                      </span>
                    </div>
                  </div>
                )}

                {persistedWarningGroups.length > 0 && (
                  <Alert className="border-amber-500/40 bg-amber-500/10 text-amber-950 dark:text-amber-100 [&>svg]:text-amber-600 dark:[&>svg]:text-amber-400">
                    <AlertTriangleIcon />
                    <AlertTitle>Revisar antes de enviar — observaciones detectadas</AlertTitle>
                    <AlertDescription className="text-amber-950/90 dark:text-amber-100/90">
                      <div className="flex flex-col gap-3 pt-1">
                        {persistedWarningGroups.map((group) => {
                          const groupTitle =
                            group.lang.toLowerCase() === "default"
                              ? "PDF"
                              : `PDF (${group.label})`
                          const count = group.warnings.length
                          return (
                            <div key={group.lang} className="flex flex-col gap-1.5">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <Badge
                                  variant="outline"
                                  className="border-amber-500/40 bg-amber-500/15 font-mono text-amber-900 dark:text-amber-200"
                                >
                                  {groupTitle}
                                </Badge>
                                <span className="text-xs opacity-80">
                                  {count} {count === 1 ? "observación" : "observaciones"}
                                </span>
                              </div>
                              <ul className="flex list-disc flex-col gap-1 pl-4">
                                {group.warnings.map((violation, index) => (
                                  <li
                                    key={`${group.lang}-${violation.code}-${index}`}
                                    className="text-xs leading-relaxed"
                                  >
                                    <span>{violation.message}</span>
                                    {violation.field_path && (
                                      <span className="ml-1.5 font-mono text-[11px] opacity-75">
                                        ({violation.field_path})
                                      </span>
                                    )}
                                  </li>
                                ))}
                              </ul>
                            </div>
                          )
                        })}
                      </div>
                    </AlertDescription>
                  </Alert>
                )}

                {qaViolations.length > 0 && (
                  <Alert variant="destructive">
                    <ShieldAlertIcon />
                    <AlertTitle>Bloqueado por compuerta anti-alucinación (qa_cv_gate)</AlertTitle>
                    <AlertDescription>
                      <div className="flex flex-col gap-1.5 pt-1">
                        <p>
                          No se generó ningún PDF porque el borrador intentó incluir datos sin
                          evidencia:
                        </p>
                        <ul className="list-disc pl-4">
                          {qaViolations.map((violation, index) => (
                            <li key={`${violation.code}-${index}`} className="font-mono text-xs">
                              [{violation.code}] {violation.field_path}: {violation.message}
                            </li>
                          ))}
                        </ul>
                      </div>
                    </AlertDescription>
                  </Alert>
                )}

                {currentMatch && (currentMatch.scored_at || currentMatch.rationale) && (
                  <div className="flex flex-col gap-2 rounded-lg border bg-background p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs font-medium text-foreground">Evaluación ATS</span>
                      {currentMatch.scored_at && (
                        <span className="font-mono text-xs text-muted-foreground">
                          {formatShortDate(currentMatch.scored_at)}
                        </span>
                      )}
                    </div>
                    {currentMatch.rationale && (
                      <p className="max-w-[70ch] text-xs leading-relaxed text-muted-foreground">
                        {currentMatch.rationale}
                      </p>
                    )}
                    {currentMatch.ats_keywords_matched.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-xs text-muted-foreground">Coinciden:</span>
                        {currentMatch.ats_keywords_matched.map((kw) => (
                          <Badge key={kw} variant="secondary">
                            {kw}
                          </Badge>
                        ))}
                      </div>
                    )}
                    {currentMatch.ats_keywords_missing.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-xs text-muted-foreground">Faltantes:</span>
                        {currentMatch.ats_keywords_missing.map((kw) => (
                          <Badge key={kw} variant="outline">
                            {kw}
                          </Badge>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {(hasAnyCvPdf || formAnswerEntries.length > 0) && (
                  <div className="flex flex-col gap-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs font-medium text-foreground">
                        Respuestas listas para postular
                      </span>
                      {evidenceCount != null && (
                        <Badge variant="secondary" className="font-mono">
                          {evidenceCount} evidencias verificadas
                        </Badge>
                      )}
                    </div>
                    {formAnswerEntries.map(([key, value]) => {
                      const label = formatAnswerLabel(key)
                      return (
                        <div
                          key={key}
                          className="flex flex-col gap-1.5 rounded-lg border bg-background p-3"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-medium text-muted-foreground">
                              {label}
                            </span>
                            <Button
                              size="xs"
                              variant="ghost"
                              onClick={() => void handleCopyText(label, value)}
                            >
                              <ClipboardCopyIcon data-icon="inline-start" />
                              Copiar
                            </Button>
                          </div>
                          <p className="max-w-[70ch] text-xs leading-relaxed whitespace-pre-wrap text-foreground">
                            {value}
                          </p>
                        </div>
                      )
                    })}
                  </div>
                )}
              </div>
            </CollapsibleContent>
          </Collapsible>
        )}

        <Separator />

        <section className="flex flex-col gap-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-medium text-foreground">Descripción de la oferta</h3>
              <Badge variant="outline" className="font-mono">
                {detail.description_raw.length} caracteres
              </Badge>
            </div>
            <Button
              type="button"
              size="xs"
              variant="outline"
              disabled={enriching}
              onClick={() => void handleEnrichDescription()}
            >
              {enriching ? (
                <Spinner data-icon="inline-start" />
              ) : (
                <DownloadIcon data-icon="inline-start" />
              )}
              Cargar descripción completa
            </Button>
          </div>
          <div className="max-w-[72ch] text-sm leading-relaxed whitespace-pre-wrap text-muted-foreground">
            {detail.description_raw || "Sin descripción detallada disponible."}
          </div>
        </section>
      </CardContent>

      <CardFooter className="justify-between text-xs text-muted-foreground">
        <span>
          {job.published_at
            ? `Publicada ${formatShortDate(job.published_at)}`
            : `Ingestada ${formatShortDate(job.ingested_at)}`}
        </span>
        <span className="font-mono">ID #{job.id}</span>
      </CardFooter>
    </Card>
  )
}
