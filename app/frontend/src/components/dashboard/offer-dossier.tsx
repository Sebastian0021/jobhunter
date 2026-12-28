import * as React from "react"
import {
  CheckCircle2Icon,
  ClipboardCopyIcon,
  ExternalLinkIcon,
  FileDownIcon,
  FileTextIcon,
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
import { toast } from "@/components/ui/toast"
import {
  ApiError,
  type ApplicationStatus,
  type JobDetailResponse,
  type QaViolationView,
  type TrackSummary,
  getCvPdfUrl,
  prepareJobCv,
  scoreJobForTrack,
  updateApplication,
} from "@/lib/api"
import {
  ALL_APPLICATION_STATUSES,
  APPLICATION_STATUS_LABELS,
  WORK_MODE_LABELS,
  formatAnswerLabel,
  formatSalaryRange,
  formatShortDate,
  formatSignedWeight,
  gradeBadgeVariant,
  statusBadgeVariant,
  weightBadgeVariant,
} from "@/lib/format"

interface OfferDossierProps {
  detail: JobDetailResponse | null
  loading: boolean
  activeTrack: TrackSummary | null
  onMutated: () => Promise<void>
}

export function OfferDossier({
  detail,
  loading,
  activeTrack,
  onMutated,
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

  const [scoring, setScoring] = React.useState(false)
  const [preparing, setPreparing] = React.useState(false)
  const [savingApp, setSavingApp] = React.useState(false)
  const [notes, setNotes] = React.useState(() => currentApp?.notes ?? "")
  const [statusValue, setStatusValue] = React.useState<ApplicationStatus>(
    () => currentApp?.status ?? "shortlisted"
  )
  const [evidenceCount, setEvidenceCount] = React.useState<number | null>(null)
  const [qaViolations, setQaViolations] = React.useState<QaViolationView[]>([])
  const [actionError, setActionError] = React.useState<string | null>(null)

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
                Elegí cualquier vacante de la lista para revisar su compatibilidad ATS, generar
                el CV verificado en PDF y copiar las respuestas listas para postular.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        </CardContent>
      </Card>
    )
  }

  const { job } = detail
  const salaryLabel = formatSalaryRange(job.salary_min, job.salary_max, job.currency)
  const pdfUrl =
    currentApp?.has_cv_pdf && trackId ? (currentApp.cv_download_url ?? getCvPdfUrl(job.id, trackId)) : null

  const statusSelectItems = ALL_APPLICATION_STATUSES.map((st) => ({
    label: APPLICATION_STATUS_LABELS[st],
    value: st,
  }))

  const handleScore = async () => {
    if (!trackId) return
    setScoring(true)
    setActionError(null)
    try {
      const match = await scoreJobForTrack(job.id, trackId)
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

  const handlePrepareCv = async () => {
    if (!trackId) return
    setPreparing(true)
    setQaViolations([])
    setActionError(null)
    try {
      const result = await prepareJobCv(job.id, trackId)
      setEvidenceCount(result.evidence_ids_used.length)
      toast.add({
        title: "CV verificado y listo para descargar",
        description: `${result.evidence_ids_used.length} evidencias validadas sin alucinaciones.`,
        type: "success",
      })
      await onMutated()
    } catch (err) {
      if (err instanceof ApiError && err.status === 422 && err.violations.length > 0) {
        setQaViolations(err.violations)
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
      await updateApplication(job.id, trackId, {
        status: nextStatus,
        notes: notes.trim() || null,
      })
      setStatusValue(nextStatus)
      toast.add({
        title:
          nextStatus === "applied"
            ? "Postulación confirmada"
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

  const handleCopyAnswer = async (label: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      toast.add({ title: `Copiado: ${label}`, type: "success" })
    } catch {
      toast.add({
        title: "No se pudo acceder al portapapeles",
        description: "Seleccioná el texto manualmente para copiarlo.",
        type: "warning",
      })
    }
  }

  const formAnswerEntries = Object.entries(currentApp?.form_answers ?? {}).filter(
    ([, val]) => val.trim().length > 0
  )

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

          <div className="flex shrink-0 items-center gap-2">
            {currentMatch?.score_grade && (
              <Badge variant={gradeBadgeVariant(currentMatch.score_grade)}>
                Grado {currentMatch.score_grade}
                {currentMatch.score_numeric != null
                  ? ` · ${Math.round(currentMatch.score_numeric)}`
                  : ""}
              </Badge>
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
            disabled={!trackId || preparing}
            onClick={handlePrepareCv}
          >
            {preparing ? (
              <Spinner data-icon="inline-start" />
            ) : (
              <ShieldCheckIcon data-icon="inline-start" />
            )}
            {pdfUrl ? "Regenerar CV y respuestas" : "Preparar CV y respuestas"}
          </Button>

          <Button
            variant="secondary"
            disabled={!trackId || scoring}
            onClick={handleScore}
          >
            {scoring ? (
              <Spinner data-icon="inline-start" />
            ) : (
              <SparklesIcon data-icon="inline-start" />
            )}
            {currentMatch?.scored_at ? "Recalificar oferta" : "Calificar oferta"}
          </Button>

          {pdfUrl && (
            <Button
              variant="outline"
              render={<a href={pdfUrl} target="_blank" rel="noreferrer" />}
              nativeButton={false}
            >
              <FileDownIcon data-icon="inline-start" />
              Descargar PDF
            </Button>
          )}

          <Button
            variant="ghost"
            render={<a href={job.url} target="_blank" rel="noreferrer" />}
            nativeButton={false}
          >
            Abrir portal
            <ExternalLinkIcon data-icon="inline-end" />
          </Button>
        </div>

        {!trackId && (
          <Alert>
            <AlertTitle>Seleccioná un perfil para operar</AlertTitle>
            <AlertDescription>
              Elegí un perfil activo en la barra superior para calificar esta oferta o compilar un
              CV a medida.
            </AlertDescription>
          </Alert>
        )}

        {qaViolations.length > 0 && (
          <Alert variant="destructive">
            <ShieldAlertIcon />
            <AlertTitle>Bloqueado por compuerta anti-alucinación (qa_cv_gate)</AlertTitle>
            <AlertDescription>
              <div className="flex flex-col gap-1.5 pt-1">
                <p>No se generó ningún PDF porque el borrador intentó incluir datos sin evidencia:</p>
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
                  Desglose del match léxico ($0)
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
                        Fuente{" "}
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

        {currentMatch && (
          <section className="flex flex-col gap-3 rounded-lg border bg-muted/40 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-medium text-foreground">Evaluación ATS (IA)</h3>
              <span className="font-mono text-xs text-muted-foreground">
                {currentMatch.scored_at
                  ? `Evaluada ${formatShortDate(currentMatch.scored_at)}`
                  : "Pendiente de evaluación IA"}
              </span>
            </div>

            {currentMatch.scored_at && currentMatch.rationale && (
              <p className="max-w-[70ch] text-sm leading-relaxed text-muted-foreground">
                {currentMatch.rationale}
              </p>
            )}

            <div className="flex flex-col gap-2">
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
          </section>
        )}

        {(pdfUrl || formAnswerEntries.length > 0) && (
          <section className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-medium text-foreground">
                Kit listo para postular
              </h3>
              {evidenceCount != null && (
                <Badge variant="secondary" className="font-mono">
                  {evidenceCount} evidencias verificadas
                </Badge>
              )}
            </div>

            {formAnswerEntries.length > 0 && (
              <div className="flex flex-col gap-2">
                {formAnswerEntries.map(([key, value]) => {
                  const label = formatAnswerLabel(key)
                  return (
                    <div
                      key={key}
                      className="flex flex-col gap-2 rounded-lg border bg-background p-3"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-medium text-muted-foreground">{label}</span>
                        <Button
                          size="xs"
                          variant="ghost"
                          onClick={() => handleCopyAnswer(label, value)}
                        >
                          <ClipboardCopyIcon data-icon="inline-start" />
                          Copiar
                        </Button>
                      </div>
                      <p className="max-w-[70ch] text-sm leading-relaxed whitespace-pre-wrap text-foreground">
                        {value}
                      </p>
                    </div>
                  )
                })}
              </div>
            )}
          </section>
        )}

        {trackId && (
          <>
            <Separator />
            <section className="flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-medium text-foreground">Seguimiento y notas</h3>
                {currentApp?.applied_at && (
                  <span className="font-mono text-xs text-muted-foreground">
                    Postulada {formatShortDate(currentApp.applied_at)}
                  </span>
                )}
              </div>

              <FieldGroup className="gap-3">
                <Field>
                  <FieldLabel htmlFor="dossier-status">Etapa en Kanban</FieldLabel>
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
                    placeholder="Contacto de recruiting, fecha de seguimiento o comentarios del proceso..."
                    rows={3}
                  />
                </Field>
              </FieldGroup>

              <div className="flex flex-wrap items-center gap-2">
                <Button
                  variant="default"
                  disabled={savingApp}
                  onClick={() => handleSaveApplication("applied")}
                >
                  {savingApp ? (
                    <Spinner data-icon="inline-start" />
                  ) : (
                    <CheckCircle2Icon data-icon="inline-start" />
                  )}
                  Confirmar postulación
                </Button>
                <Button
                  variant="outline"
                  disabled={savingApp}
                  onClick={() => handleSaveApplication(statusValue)}
                >
                  Guardar cambios
                </Button>
              </div>
            </section>
          </>
        )}

        <Separator />

        <section className="flex flex-col gap-2">
          <h3 className="text-sm font-medium text-foreground">Descripción de la oferta</h3>
          <div className="max-w-[72ch] text-sm leading-relaxed whitespace-pre-wrap text-muted-foreground">
            {detail.description_raw}
          </div>
        </section>
      </CardContent>

      <CardFooter className="justify-between text-xs text-muted-foreground">
        <span>Ingestada {formatShortDate(job.ingested_at)}</span>
        <span className="font-mono">ID #{job.id}</span>
      </CardFooter>
    </Card>
  )
}
