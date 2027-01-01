import * as React from "react"
import {
  AlertTriangleIcon,
  ArchiveIcon,
  BanIcon,
  BookmarkIcon,
  CheckIcon,
  ChevronDownIcon,
  ClipboardCopyIcon,
  DownloadIcon,
  ExternalLinkIcon,
  FileDownIcon,
  FileTextIcon,
  LanguagesIcon,
  MailIcon,
  MapPinIcon,
  MessageSquareTextIcon,
  MoreHorizontalIcon,
  SendIcon,
  ShieldAlertIcon,
  ShieldCheckIcon,
  SparklesIcon,
} from "lucide-react"

import { OfferChatSheet } from "@/components/ai/offer-chat-sheet"
import {
  ApplicationStatusBadge,
  TrackColorDot,
  UnifiedScoreBadge,
} from "@/components/dashboard/offer-badges"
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
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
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
  MOVED_OUT_STATUSES,
  STATUS_META,
  WORK_MODE_LABELS,
  formatAnswerLabel,
  formatSalaryRange,
  formatShortDate,
  formatSignedWeight,
  getVariantQaWarnings,
  resolveCvPdfLinks,
  resolveCvQaWarningGroups,
  weightBadgeVariant,
} from "@/lib/format"
import { cn } from "@/lib/utils"

interface OfferDossierProps {
  userId: string
  user: UserSummary
  tracks: TrackSummary[]
  detail: JobDetailResponse | null
  loading: boolean
  activeTrack: TrackSummary | null
  hideMovedOut?: boolean
  onMutated: () => Promise<void>
  onDetailUpdated?: (detail: JobDetailResponse) => void
  onJobMovedOut?: (jobId: number) => void
  onJobRejected?: (jobId: number) => void
}

const CV_LANGUAGE_OPTIONS: CvLanguageOption[] = ["es", "en", "both"]

export function OfferDossier({
  userId,
  user,
  tracks,
  detail,
  loading,
  activeTrack,
  hideMovedOut = false,
  onMutated,
  onDetailUpdated,
  onJobMovedOut,
  onJobRejected,
}: OfferDossierProps) {
  const trackId =
    activeTrack?.track_id ??
    detail?.matches[0]?.track_id ??
    detail?.applications[0]?.track_id ??
    null

  const resolvedTrack = React.useMemo(
    () =>
      activeTrack ??
      (trackId ? tracks.find((item) => item.track_id === trackId) ?? null : null),
    [activeTrack, trackId, tracks]
  )

  const currentMatch = React.useMemo(
    () => (trackId ? detail?.matches.find((m) => m.track_id === trackId) ?? null : null),
    [detail, trackId]
  )

  const currentApp = React.useMemo(
    () => (trackId ? detail?.applications.find((a) => a.track_id === trackId) ?? null : null),
    [detail, trackId]
  )

  const cvEnabled = resolvedTrack ? resolvedTrack.effective_cv_enabled : user.cv_enabled
  const defaultCvLanguage: CvLanguageOption = resolvedTrack?.cv_settings?.default_language ?? "es"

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
  const [rejectDialogOpen, setRejectDialogOpen] = React.useState(false)
  const [chatOpen, setChatOpen] = React.useState(false)
  const [cvLanguageOverride, setCvLanguageOverride] = React.useState<CvLanguageOption | null>(null)
  const [cvPanelOverride, setCvPanelOverride] = React.useState<boolean | null>(null)
  const [evidenceCount, setEvidenceCount] = React.useState<number | null>(null)
  const [qaViolations, setQaViolations] = React.useState<QaViolationView[]>([])
  const [actionError, setActionError] = React.useState<string | null>(null)

  const cvLanguage = cvLanguageOverride ?? defaultCvLanguage
  const cvPanelOpen = cvPanelOverride ?? Boolean(hasAnyCvPdf || persistedWarningGroups.length > 0)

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
                Elegí cualquier vacante de la lista para revisar su afinidad, leer la descripción,
                guardarla o registrar tu postulación.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        </CardContent>
      </Card>
    )
  }

  const { job } = detail
  const salaryLabel = formatSalaryRange(job.salary_min, job.salary_max, job.currency)
  const currentStatus: ApplicationStatus = currentApp?.status ?? "new"
  const isSaved = currentStatus === "shortlisted"
  const isAppliedOrFurther =
    currentStatus === "applied" ||
    currentStatus === "replied" ||
    currentStatus === "interview" ||
    currentStatus === "offer"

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

  const handleConfirmRejectPermanent = async () => {
    setRejecting(true)
    setActionError(null)
    try {
      await rejectUserJob(userId, job.id, trackId ?? undefined)
      toast.add({
        title: "Oferta rechazada definitivamente",
        description: "No volverá a aparecer en tus próximas búsquedas.",
        type: "success",
      })
      setRejectDialogOpen(false)
      if (onJobRejected) {
        onJobRejected(job.id)
      } else if (onJobMovedOut) {
        onJobMovedOut(job.id)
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
        title: `Oferta evaluada con IA: ${match.score_grade ?? "—"}`,
        description: match.score_numeric != null ? `Puntaje ${Math.round(match.score_numeric)}/100` : undefined,
        type: "success",
      })
      await onMutated()
    } catch (err) {
      const msg = err instanceof Error ? err.message : "No se pudo evaluar la oferta con IA."
      setActionError(msg)
      toast.add({ title: "Error al evaluar", description: msg, type: "error" })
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
          description: `Se sumaron +${delta} caracteres (${result.new_length} en total) y se recalculó la afinidad.`,
          type: "success",
        })
      } else if (result.enriched) {
        toast.add({
          title: "Descripción actualizada",
          description: `${result.new_length} caracteres disponibles · afinidad recalculada.`,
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
            ? `${pageSummary} — Revisá ${warnCount} ${warnCount === 1 ? "observación" : "observaciones"} antes de enviar.`
            : `Revisá ${warnCount} ${warnCount === 1 ? "observación" : "observaciones"} antes de enviar.`,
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
        setCvPanelOverride(true)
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

  const handleChangeStatus = async (nextStatus: ApplicationStatus) => {
    if (!trackId) return
    setSavingApp(true)
    setActionError(null)
    try {
      const updated = await updateUserApplication(userId, job.id, trackId, {
        status: nextStatus,
      })
      const shouldMoveOut = Boolean(hideMovedOut && MOVED_OUT_STATUSES.has(nextStatus))
      if (shouldMoveOut && onJobMovedOut) {
        toast.add({
          title:
            nextStatus === "applied"
              ? "Movida al Tablero Kanban"
              : nextStatus === "archived"
                ? "Oferta archivada"
                : `Movida a ${APPLICATION_STATUS_LABELS[nextStatus]}`,
          description: `${job.title} — ${job.company}`,
          type: "success",
        })
        onJobMovedOut(job.id)
        return
      }

      const nextApplications = detail.applications.some(
        (app) => app.track_id === updated.application.track_id
      )
        ? detail.applications.map((app) =>
            app.track_id === updated.application.track_id ? updated.application : app
          )
        : [...detail.applications, updated.application]
      onDetailUpdated?.({
        ...detail,
        applications: nextApplications,
      })

      toast.add({
        title:
          nextStatus === "shortlisted"
            ? "Oferta guardada"
            : nextStatus === "new"
              ? "Quitada de guardadas"
              : nextStatus === "applied"
                ? "Postulación registrada"
                : `Estado actualizado a ${APPLICATION_STATUS_LABELS[nextStatus]}`,
        type: "success",
      })
      await onMutated()
    } catch (err) {
      const msg = err instanceof Error ? err.message : "No se pudo actualizar el estado."
      setActionError(msg)
      toast.add({ title: "Error al actualizar estado", description: msg, type: "error" })
    } finally {
      setSavingApp(false)
    }
  }

  const formAnswerEntries = Object.entries(currentApp?.form_answers ?? {}).filter(
    ([, val]) => val.trim().length > 0
  )

  const hasAffinitySection = Boolean(
    currentMatch &&
      (currentMatch.lexical_breakdown != null ||
        currentMatch.lexical_score != null ||
        currentMatch.scored_at != null ||
        currentMatch.rationale != null)
  )

  return (
    <>
      <Card>
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="flex min-w-0 flex-1 flex-col gap-1.5">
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
                {trackId && (
                  <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
                    <TrackColorDot trackId={trackId} color={resolvedTrack?.color} />
                    <span>{resolvedTrack?.display_name ?? trackId}</span>
                  </span>
                )}
              </CardDescription>
            </div>

            <div className="flex shrink-0 flex-wrap items-center gap-1.5">
              <UnifiedScoreBadge match={currentMatch} />
              {currentApp && currentApp.status !== "new" && (
                <ApplicationStatusBadge status={currentApp.status} />
              )}
            </div>
          </div>
        </CardHeader>

        <CardContent className="flex flex-col gap-5">
          {/* Compact single-row action bar */}
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant={isAppliedOrFurther ? "outline" : "default"}
              render={<a href={job.url} target="_blank" rel="noreferrer" />}
              nativeButton={false}
            >
              Abrir oferta original
              <ExternalLinkIcon data-icon="inline-end" />
            </Button>

            {trackId && (
              <Button
                type="button"
                variant={isSaved ? "secondary" : "outline"}
                disabled={savingApp}
                aria-label={isSaved ? "Quitar de guardadas" : "Guardar para después"}
                aria-pressed={isSaved}
                onClick={() => void handleChangeStatus(isSaved ? "new" : "shortlisted")}
              >
                <BookmarkIcon
                  data-icon="inline-start"
                  className={cn(isSaved && "fill-current text-primary")}
                />
                {isSaved ? "Guardada" : "Guardar"}
              </Button>
            )}

            {trackId && (
              <Button
                type="button"
                variant={isAppliedOrFurther ? "outline" : "secondary"}
                disabled={savingApp}
                onClick={() => void handleChangeStatus("applied")}
              >
                {savingApp ? (
                  <Spinner data-icon="inline-start" />
                ) : (
                  <SendIcon data-icon="inline-start" />
                )}
                {currentStatus === "applied" ? "Postulada" : "Me postulé"}
              </Button>
            )}

            {trackId && (
              <Button type="button" variant="outline" onClick={() => setChatOpen(true)}>
                <MessageSquareTextIcon data-icon="inline-start" />
                Asistente CV (Chat IA)
              </Button>
            )}

            {detail.contact_email && (
              <Tooltip>
                <TooltipTrigger
                  render={
                    <Button
                      type="button"
                      variant="outline"
                      onClick={() =>
                        void handleCopyText("Email de contacto", detail.contact_email!)
                      }
                    />
                  }
                >
                  <MailIcon data-icon="inline-start" />
                  Copiar email
                </TooltipTrigger>
                <TooltipContent>{detail.contact_email}</TooltipContent>
              </Tooltip>
            )}

            <DropdownMenu>
              <DropdownMenuTrigger
                render={
                  <Button
                    type="button"
                    variant="outline"
                    size="icon"
                    className="ml-auto"
                    aria-label="Más acciones"
                  />
                }
              >
                <MoreHorizontalIcon />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuGroup>
                  {trackId && (
                    <DropdownMenuItem
                      disabled={savingApp || currentStatus === "archived"}
                      onClick={() => void handleChangeStatus("archived")}
                    >
                      <ArchiveIcon />
                      Archivar
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuItem
                    variant="destructive"
                    disabled={rejecting}
                    onClick={() => setRejectDialogOpen(true)}
                  >
                    <BanIcon />
                    Rechazar definitivamente
                  </DropdownMenuItem>
                </DropdownMenuGroup>

                {trackId && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuGroup>
                      <DropdownMenuLabel>Cambiar estado manualmente</DropdownMenuLabel>
                      {ALL_APPLICATION_STATUSES.map((statusOption) => {
                        const meta = STATUS_META[statusOption]
                        const StatusIcon = meta.icon
                        const isCurrent = currentStatus === statusOption
                        return (
                          <DropdownMenuItem
                            key={statusOption}
                            disabled={savingApp || isCurrent}
                            onClick={() => void handleChangeStatus(statusOption)}
                          >
                            <StatusIcon />
                            <span>{meta.label}</span>
                            {isCurrent && <CheckIcon className="ml-auto text-muted-foreground" />}
                          </DropdownMenuItem>
                        )
                      })}
                    </DropdownMenuGroup>
                  </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>

          {!trackId && (
            <Alert>
              <AlertTitle>Seleccioná un perfil para operar</AlertTitle>
              <AlertDescription>
                Elegí un perfil activo en la barra superior para guardar, preparar CV o registrar tu
                postulación en esta oferta.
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

          {/* 1. Afinidad */}
          {hasAffinitySection && currentMatch && (
            <section className="flex flex-col gap-3 rounded-lg border bg-muted/20 p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-medium text-foreground">Afinidad</h3>
                <UnifiedScoreBadge match={currentMatch} />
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

              {(currentMatch.scored_at || currentMatch.rationale) && (
                <div className="flex flex-col gap-2 border-t pt-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-medium text-foreground">
                      Evaluación ATS con IA
                    </span>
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
            </section>
          )}

          {/* 2. Descripción de la oferta */}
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

          {/* 3. CV PDF y evaluación IA */}
          {cvEnabled && (
            <>
              <Separator />
              <Collapsible
                open={cvPanelOpen}
                onOpenChange={setCvPanelOverride}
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
                    CV PDF y evaluación IA
                    {persistedWarningGroups.length > 0 && (
                      <Badge
                        variant="outline"
                        className="border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
                      >
                        <AlertTriangleIcon data-icon="inline-start" />
                        Revisar
                      </Badge>
                    )}
                  </span>
                  <ChevronDownIcon
                    className={cn(
                      "size-4 text-muted-foreground transition-transform",
                      cvPanelOpen && "rotate-180"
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
                            setCvLanguageOverride(chosen)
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
                        {currentMatch?.scored_at ? "Re-evaluar con IA" : "Evaluar con IA"}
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
                            Redactando borrador ATS con IA → Validando contra Mi Carrera →
                            Compilando PDF offline...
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
                                <li
                                  key={`${violation.code}-${index}`}
                                  className="font-mono text-xs"
                                >
                                  [{violation.code}] {violation.field_path}: {violation.message}
                                </li>
                              ))}
                            </ul>
                          </div>
                        </AlertDescription>
                      </Alert>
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
            </>
          )}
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

      <Dialog open={rejectDialogOpen} onOpenChange={setRejectDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>¿Rechazar oferta definitivamente?</DialogTitle>
            <DialogDescription>
              <strong>{job.title}</strong> ({job.company}) se quitará de la lista y no volverá a
              aparecer en tus próximas búsquedas.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={rejecting}
              onClick={() => setRejectDialogOpen(false)}
            >
              Cancelar
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={rejecting}
              onClick={() => void handleConfirmRejectPermanent()}
            >
              {rejecting ? (
                <Spinner data-icon="inline-start" />
              ) : (
                <BanIcon data-icon="inline-start" />
              )}
              Rechazar definitivamente
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {trackId && (
        <OfferChatSheet
          open={chatOpen} onOpenChange={setChatOpen} userId={userId} jobId={job.id}
          trackId={trackId} jobTitle={job.title} company={job.company}
          defaultLanguage={cvLanguage === "en" ? "en" : "es"} onOfferMutated={onMutated}
        />
      )}
    </>
  )
}
