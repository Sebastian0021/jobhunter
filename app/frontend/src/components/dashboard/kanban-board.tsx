import * as React from "react"
import {
  AlertTriangleIcon,
  BriefcaseIcon,
  ExternalLinkIcon,
  FileDownIcon,
  KanbanSquareIcon,
  SaveIcon,
  StickyNoteIcon,
} from "lucide-react"

import {
  ApplicationStatusBadge,
  CvStatusBadges,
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
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Separator } from "@/components/ui/separator"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { toast } from "@/components/ui/toast"
import {
  type ApplicationStatus,
  type KanbanApplicationItem,
  type TrackSummary,
  getUserCvPdfUrl,
  updateUserApplication,
} from "@/lib/api"
import {
  ACTIVE_KANBAN_STATUSES,
  ALL_APPLICATION_STATUSES,
  APPLICATION_STATUS_LABELS,
  CLOSED_KANBAN_STATUSES,
  STATUS_META,
  WORK_MODE_LABELS,
  formatShortDate,
  getVariantQaWarnings,
  hasCvQaWarnings,
  resolveCvPdfLinks,
  resolveCvQaWarningGroups,
  resolveTrackColor,
} from "@/lib/format"
import { cn } from "@/lib/utils"

interface KanbanBoardProps {
  userId: string
  tracks: TrackSummary[]
  items: KanbanApplicationItem[]
  loading: boolean
  onInspectOffer: (jobId: number, trackId: string) => void
  onUpdated: () => Promise<void>
}

function getCardKey(item: KanbanApplicationItem): string {
  return `${item.job.id}:${item.application.track_id}`
}

function stopCardClick(event: React.SyntheticEvent) {
  event.stopPropagation()
}

export function KanbanBoard({
  userId,
  tracks,
  items,
  loading,
  onInspectOffer,
  onUpdated,
}: KanbanBoardProps) {
  const [viewMode, setViewMode] = React.useState<"active" | "closed">("active")
  const [updatingKey, setUpdatingKey] = React.useState<string | null>(null)
  const [selectedKey, setSelectedKey] = React.useState<string | null>(null)
  const [notesDraftState, setNotesDraftState] = React.useState<{
    key: string
    value: string
  } | null>(null)
  const [savingNotes, setSavingNotes] = React.useState(false)

  const trackById = React.useMemo(
    () => new Map(tracks.map((track) => [track.track_id, track])),
    [tracks]
  )

  const selectedItem = React.useMemo(
    () => (selectedKey ? (items.find((item) => getCardKey(item) === selectedKey) ?? null) : null),
    [items, selectedKey]
  )

  const selectedNotes = selectedItem?.application.notes ?? ""
  const notesDraft =
    selectedKey && notesDraftState?.key === selectedKey ? notesDraftState.value : selectedNotes

  const columns = viewMode === "active" ? ACTIVE_KANBAN_STATUSES : CLOSED_KANBAN_STATUSES
  const statusItems = React.useMemo(
    () =>
      ALL_APPLICATION_STATUSES.map((st) => ({
        label: APPLICATION_STATUS_LABELS[st],
        value: st,
      })),
    []
  )

  const handleStatusChange = async (
    item: KanbanApplicationItem,
    nextStatus: ApplicationStatus
  ) => {
    const key = getCardKey(item)
    setUpdatingKey(key)
    try {
      await updateUserApplication(userId, item.job.id, item.application.track_id, {
        status: nextStatus,
      })
      toast.add({
        title: `Movida a ${APPLICATION_STATUS_LABELS[nextStatus]}`,
        description: `${item.job.title} — ${item.job.company}`,
        type: "success",
      })
      await onUpdated()
    } catch (err) {
      const msg = err instanceof Error ? err.message : "No se pudo actualizar la etapa."
      toast.add({ title: "Error en Kanban", description: msg, type: "error" })
    } finally {
      setUpdatingKey(null)
    }
  }

  const handleSaveNotes = async () => {
    if (!selectedItem) return
    setSavingNotes(true)
    try {
      await updateUserApplication(
        userId,
        selectedItem.job.id,
        selectedItem.application.track_id,
        {
          status: selectedItem.application.status,
          notes: notesDraft.trim() || null,
        }
      )
      toast.add({
        title: "Notas guardadas",
        description: `${selectedItem.job.title} — ${selectedItem.job.company}`,
        type: "success",
      })
      setNotesDraftState(null)
      await onUpdated()
    } catch (err) {
      const msg = err instanceof Error ? err.message : "No se pudieron guardar las notas."
      toast.add({ title: "Error guardando notas", description: msg, type: "error" })
    } finally {
      setSavingNotes(false)
    }
  }

  if (loading && items.length === 0) {
    return (
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <Skeleton className="h-64 w-full rounded-xl" />
        <Skeleton className="h-64 w-full rounded-xl" />
        <Skeleton className="h-64 w-full rounded-xl" />
      </div>
    )
  }

  if (items.length === 0) {
    return (
      <Card>
        <CardContent className="py-12">
          <Empty>
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <KanbanSquareIcon />
              </EmptyMedia>
              <EmptyTitle>Todavía no hay postulaciones en seguimiento</EmptyTitle>
              <EmptyDescription>
                Guardá una oferta, prepará un CV o marcá &ldquo;Me postulé&rdquo; desde el
                explorador para seguir tu proceso acá.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        </CardContent>
      </Card>
    )
  }

  const selectedTrack = selectedItem
    ? (trackById.get(selectedItem.application.track_id) ?? null)
    : null
  const selectedTrackStyle = selectedItem
    ? resolveTrackColor(selectedItem.application.track_id, selectedTrack?.color)
    : null
  const selectedFallbackPdfUrl =
    selectedItem && selectedItem.application.has_cv_pdf
      ? (selectedItem.application.cv_download_url ??
        getUserCvPdfUrl(userId, selectedItem.job.id, selectedItem.application.track_id))
      : null
  const selectedPdfLinks = selectedItem
    ? resolveCvPdfLinks(selectedItem.application, selectedFallbackPdfUrl)
    : []
  const selectedWarningGroups = selectedItem
    ? resolveCvQaWarningGroups(selectedItem.application.cv_qa_warnings)
    : []
  const notesDirty = notesDraft !== selectedNotes

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">
          {items.length} {items.length === 1 ? "postulación registrada" : "postulaciones registradas"}{" "}
          · Hacé clic en una tarjeta para editar notas o revisar PDFs.
        </p>
        <ToggleGroup
          size="sm"
          variant="outline"
          spacing={0}
          value={[viewMode]}
          onValueChange={(next) => {
            if (next[0] === "active" || next[0] === "closed") {
              setViewMode(next[0])
            }
          }}
        >
          <ToggleGroupItem value="active">Proceso activo</ToggleGroupItem>
          <ToggleGroupItem value="closed">Cerradas</ToggleGroupItem>
        </ToggleGroup>
      </div>

      <div
        className={cn(
          "grid grid-cols-1 gap-4",
          viewMode === "active" ? "md:grid-cols-2 xl:grid-cols-3" : "md:grid-cols-2"
        )}
      >
        {columns.map((columnStatus) => {
          const columnItems = items.filter((i) => i.application.status === columnStatus)
          const columnMeta = STATUS_META[columnStatus]
          const ColumnIcon = columnMeta.icon

          return (
            <section
              key={columnStatus}
              className="flex flex-col gap-3 rounded-xl border bg-muted/35 p-3"
            >
              <div className="flex items-center justify-between gap-2 px-1">
                <div className="flex min-w-0 items-center gap-2">
                  <ColumnIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                  <h3 className="truncate text-sm font-medium text-foreground">
                    {columnMeta.label}
                  </h3>
                </div>
                <Badge variant="outline" className="shrink-0 font-mono">
                  {columnItems.length}
                </Badge>
              </div>

              {columnItems.length === 0 ? (
                <p className="px-1 py-4 text-xs text-muted-foreground">
                  Sin elementos en esta etapa.
                </p>
              ) : (
                <div className="flex flex-col gap-2.5">
                  {columnItems.map((item) => {
                    const cardKey = getCardKey(item)
                    const isBusy = updatingKey === cardKey
                    const track = trackById.get(item.application.track_id) ?? null
                    const trackStyle = resolveTrackColor(item.application.track_id, track?.color)
                    const trackLabel = track?.display_name ?? item.application.track_id
                    const fallbackPdfUrl = item.application.has_cv_pdf
                      ? (item.application.cv_download_url ??
                        getUserCvPdfUrl(userId, item.job.id, item.application.track_id))
                      : null
                    const pdfLinks = resolveCvPdfLinks(item.application, fallbackPdfUrl)

                    return (
                      <Card
                        key={cardKey}
                        size="sm"
                        role="button"
                        tabIndex={0}
                        onClick={() => setSelectedKey(cardKey)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault()
                            setSelectedKey(cardKey)
                          }
                        }}
                        className="cursor-pointer transition-colors hover:border-ring/60 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                      >
                        <CardHeader className="gap-1.5">
                          <div className="flex items-start justify-between gap-2">
                            <CardTitle className="line-clamp-2 text-sm leading-snug">
                              {item.job.title}
                            </CardTitle>
                            <UnifiedScoreBadge match={item.match} />
                          </div>
                          <CardDescription className="flex flex-wrap items-center gap-1.5">
                            <span className="truncate font-medium text-foreground/80">
                              {item.job.company}
                            </span>
                            <Badge
                              variant="outline"
                              className={cn("max-w-full font-normal", trackStyle.badgeClass)}
                            >
                              <TrackColorDot
                                trackId={item.application.track_id}
                                color={track?.color}
                              />
                              <span className="truncate">{trackLabel}</span>
                            </Badge>
                          </CardDescription>
                        </CardHeader>

                        <CardContent className="flex flex-col gap-2.5">
                          {item.application.notes?.trim() && (
                            <div className="flex items-start gap-1.5 rounded-md bg-muted/50 px-2 py-1.5 text-xs text-muted-foreground">
                              <StickyNoteIcon
                                className="mt-0.5 size-3.5 shrink-0"
                                aria-hidden="true"
                              />
                              <p className="line-clamp-2">{item.application.notes}</p>
                            </div>
                          )}

                          {(pdfLinks.length > 0 || hasCvQaWarnings(item.application)) && (
                            <div className="flex flex-wrap items-center gap-1.5">
                              <CvStatusBadges application={item.application} cvEnabled />
                            </div>
                          )}

                          <div onClick={stopCardClick} onKeyDown={stopCardClick}>
                            <Select
                              items={statusItems}
                              value={item.application.status}
                              disabled={isBusy}
                              onValueChange={(next) => {
                                if (next && next !== item.application.status) {
                                  void handleStatusChange(item, next as ApplicationStatus)
                                }
                              }}
                            >
                              <SelectTrigger
                                size="sm"
                                className="w-full"
                                aria-label="Cambiar etapa"
                              >
                                <SelectValue />
                              </SelectTrigger>
                              <SelectContent alignItemWithTrigger={false}>
                                <SelectGroup>
                                  {ALL_APPLICATION_STATUSES.map((st) => {
                                    const meta = STATUS_META[st]
                                    const StatusIcon = meta.icon
                                    return (
                                      <SelectItem key={st} value={st}>
                                        <StatusIcon aria-hidden="true" />
                                        <span>{meta.label}</span>
                                      </SelectItem>
                                    )
                                  })}
                                </SelectGroup>
                              </SelectContent>
                            </Select>
                          </div>
                        </CardContent>

                        <CardFooter className="justify-between gap-2">
                          <span className="font-mono text-xs text-muted-foreground">
                            {formatShortDate(
                              item.application.applied_at ?? item.application.updated_at
                            )}
                          </span>
                          <div
                            className="flex flex-wrap items-center gap-1"
                            onClick={stopCardClick}
                            onKeyDown={stopCardClick}
                          >
                            {pdfLinks.map((variant) => {
                              const variantWarnings = getVariantQaWarnings(
                                item.application.cv_qa_warnings,
                                variant.lang
                              )
                              return (
                                <Button
                                  key={variant.lang}
                                  size="xs"
                                  variant="ghost"
                                  render={
                                    <a href={variant.url} target="_blank" rel="noreferrer" />
                                  }
                                  nativeButton={false}
                                >
                                  <FileDownIcon data-icon="inline-start" />
                                  {variant.label ? `PDF ${variant.label}` : "PDF"}
                                  {variantWarnings.length > 0 && (
                                    <AlertTriangleIcon
                                      data-icon="inline-end"
                                      className="text-amber-600 dark:text-amber-400"
                                      aria-label="PDF con observaciones"
                                    />
                                  )}
                                </Button>
                              )
                            })}
                            {item.job.url && (
                              <Button
                                size="xs"
                                variant="ghost"
                                render={
                                  <a href={item.job.url} target="_blank" rel="noreferrer" />
                                }
                                nativeButton={false}
                                aria-label="Abrir aviso original"
                              >
                                <ExternalLinkIcon />
                              </Button>
                            )}
                          </div>
                        </CardFooter>
                      </Card>
                    )
                  })}
                </div>
              )}
            </section>
          )
        })}
      </div>

      <Sheet
        open={selectedItem !== null}
        onOpenChange={(open) => {
          if (!open) setSelectedKey(null)
        }}
      >
        <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-lg">
          {selectedItem && selectedTrackStyle && (
            <>
              <SheetHeader className="gap-2 pr-10">
                <SheetTitle className="leading-snug">{selectedItem.job.title}</SheetTitle>
                <SheetDescription className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span className="font-medium text-foreground">{selectedItem.job.company}</span>
                  {selectedItem.job.location && <span>· {selectedItem.job.location}</span>}
                  {selectedItem.job.work_mode && (
                    <span>
                      · {WORK_MODE_LABELS[selectedItem.job.work_mode] ?? selectedItem.job.work_mode}
                    </span>
                  )}
                </SheetDescription>
                <div className="flex flex-wrap items-center gap-1.5 pt-1">
                  <Badge
                    variant="outline"
                    className={cn("font-normal", selectedTrackStyle.badgeClass)}
                  >
                    <TrackColorDot
                      trackId={selectedItem.application.track_id}
                      color={selectedTrack?.color}
                    />
                    {selectedTrack?.display_name ?? selectedItem.application.track_id}
                  </Badge>
                  <UnifiedScoreBadge match={selectedItem.match} />
                  <ApplicationStatusBadge status={selectedItem.application.status} />
                </div>
                <p className="font-mono text-xs text-muted-foreground">
                  Actualizado:{" "}
                  {formatShortDate(
                    selectedItem.application.applied_at ?? selectedItem.application.updated_at
                  )}
                </p>
              </SheetHeader>

              <div className="flex flex-col gap-5 px-4 pb-4">
                <FieldGroup>
                  <Field>
                    <FieldLabel htmlFor="kanban-sheet-status">Etapa del proceso</FieldLabel>
                    <Select
                      items={statusItems}
                      value={selectedItem.application.status}
                      disabled={updatingKey === getCardKey(selectedItem)}
                      onValueChange={(next) => {
                        if (next && next !== selectedItem.application.status) {
                          void handleStatusChange(selectedItem, next as ApplicationStatus)
                        }
                      }}
                    >
                      <SelectTrigger id="kanban-sheet-status" className="w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent alignItemWithTrigger={false}>
                        <SelectGroup>
                          {ALL_APPLICATION_STATUSES.map((st) => {
                            const meta = STATUS_META[st]
                            const StatusIcon = meta.icon
                            return (
                              <SelectItem key={st} value={st}>
                                <StatusIcon aria-hidden="true" />
                                <span>{meta.label}</span>
                              </SelectItem>
                            )
                          })}
                        </SelectGroup>
                      </SelectContent>
                    </Select>
                  </Field>

                  <Field>
                    <FieldLabel htmlFor="kanban-sheet-notes">Notas personales</FieldLabel>
                    <Textarea
                      id="kanban-sheet-notes"
                      rows={5}
                      value={notesDraft}
                      onChange={(event) => {
                        if (!selectedKey) return
                        setNotesDraftState({ key: selectedKey, value: event.target.value })
                      }}
                      placeholder="Contacto de RRHH, fechas de entrevista, salario conversado, próximos pasos…"
                    />
                    <FieldDescription>
                      Quedan guardadas en tu seguimiento local para este perfil.
                    </FieldDescription>
                    <div className="flex items-center justify-end gap-2 pt-1">
                      <Button
                        type="button"
                        size="sm"
                        disabled={savingNotes || !notesDirty}
                        onClick={() => void handleSaveNotes()}
                      >
                        {savingNotes ? (
                          <Spinner data-icon="inline-start" />
                        ) : (
                          <SaveIcon data-icon="inline-start" />
                        )}
                        Guardar notas
                      </Button>
                    </div>
                  </Field>
                </FieldGroup>

                <Separator />

                <div className="flex flex-col gap-3">
                  <div className="flex items-center justify-between gap-2">
                    <h4 className="text-sm font-medium text-foreground">CVs PDF generados</h4>
                    <div className="flex items-center gap-1.5">
                      <CvStatusBadges application={selectedItem.application} cvEnabled />
                    </div>
                  </div>

                  {selectedPdfLinks.length > 0 ? (
                    <div className="flex flex-wrap gap-2">
                      {selectedPdfLinks.map((variant) => {
                        const variantWarnings = getVariantQaWarnings(
                          selectedItem.application.cv_qa_warnings,
                          variant.lang
                        )
                        return (
                          <Button
                            key={variant.lang}
                            size="sm"
                            variant="outline"
                            render={<a href={variant.url} target="_blank" rel="noreferrer" />}
                            nativeButton={false}
                          >
                            <FileDownIcon data-icon="inline-start" />
                            {variant.label ? `Descargar PDF ${variant.label}` : "Descargar PDF"}
                            {variantWarnings.length > 0 && (
                              <AlertTriangleIcon
                                data-icon="inline-end"
                                className="text-amber-600 dark:text-amber-400"
                                aria-label="PDF con observaciones"
                              />
                            )}
                          </Button>
                        )
                      })}
                    </div>
                  ) : (
                    <p className="text-xs text-muted-foreground">
                      Todavía no generaste un CV PDF para esta oferta. Podés prepararlo abriéndola
                      en Explorar ofertas.
                    </p>
                  )}

                  {selectedWarningGroups.length > 0 && (
                    <Alert className="border-amber-500/40 bg-amber-500/10 text-amber-900 dark:text-amber-200">
                      <AlertTriangleIcon className="text-amber-600 dark:text-amber-400" />
                      <AlertTitle>Observaciones del control de calidad del CV</AlertTitle>
                      <AlertDescription className="flex flex-col gap-2">
                        {selectedWarningGroups.map((group) => (
                          <div key={group.lang} className="flex flex-col gap-1">
                            <span className="text-xs font-medium">CV {group.label}</span>
                            <ul className="list-disc pl-4 text-xs">
                              {group.warnings.map((warning, idx) => (
                                <li key={`${group.lang}-${warning.code}-${idx}`}>
                                  {warning.message}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ))}
                      </AlertDescription>
                    </Alert>
                  )}
                </div>
              </div>

              <SheetFooter className="border-t sm:flex-row sm:justify-between">
                {selectedItem.job.url && (
                  <Button
                    variant="outline"
                    render={<a href={selectedItem.job.url} target="_blank" rel="noreferrer" />}
                    nativeButton={false}
                  >
                    <ExternalLinkIcon data-icon="inline-start" />
                    Abrir aviso original
                  </Button>
                )}
                <Button
                  type="button"
                  onClick={() => {
                    const { job, application } = selectedItem
                    setSelectedKey(null)
                    onInspectOffer(job.id, application.track_id)
                  }}
                >
                  <BriefcaseIcon data-icon="inline-start" />
                  Abrir en Explorar ofertas
                </Button>
              </SheetFooter>
            </>
          )}
        </SheetContent>
      </Sheet>
    </div>
  )
}
