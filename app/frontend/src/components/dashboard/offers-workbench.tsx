import * as React from "react"
import { InboxIcon, InfoIcon, PlusIcon, SearchIcon, XIcon } from "lucide-react"

import { ManualOfferDialog } from "@/components/dashboard/manual-offer-dialog"
import {
  ApplicationStatusBadge,
  CvStatusBadges,
  TrackColorDot,
  UnifiedScoreBadge,
} from "@/components/dashboard/offer-badges"
import { OfferDossier } from "@/components/dashboard/offer-dossier"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@/components/ui/input-group"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Skeleton } from "@/components/ui/skeleton"
import { Switch } from "@/components/ui/switch"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type {
  JobDetailResponse,
  JobListItem,
  TrackSummary,
  UserSummary,
} from "@/lib/api"
import {
  type OffersStatusFilter,
  WORK_MODE_LABELS,
  formatSalaryRange,
  formatShortDate,
  formatSignedWeight,
  weightBadgeVariant,
} from "@/lib/format"
import { cn } from "@/lib/utils"

interface OffersWorkbenchProps {
  userId: string
  user: UserSummary
  tracks: TrackSummary[]
  items: JobListItem[]
  total: number
  loading: boolean
  activeTrack: TrackSummary | null
  availableSources: string[]
  search: string
  onSearchChange: (value: string) => void
  statusFilter: OffersStatusFilter
  onStatusFilterChange: (value: OffersStatusFilter) => void
  sourceFilter: string
  onSourceFilterChange: (value: string) => void
  maxAgeDays: string
  onMaxAgeDaysChange: (value: string) => void
  minLexicalScore: string
  onMinLexicalScoreChange: (value: string) => void
  prefilterOnly: boolean
  onPrefilterOnlyChange: (value: boolean) => void
  selectedJobId: number | null
  onSelectJob: (jobId: number) => void
  selectedDetail: JobDetailResponse | null
  detailLoading: boolean
  onMutated: () => Promise<void>
  onDetailUpdated: (detail: JobDetailResponse) => void
  onJobMovedOut?: (jobId: number) => void
  onJobRejected?: (jobId: number) => void
  onManualOfferCreated: (created: JobDetailResponse, chosenTrackId: string | null) => Promise<void>
}

const ALL_VALUE = "all"

const STATUS_FILTER_ITEMS: { label: string; value: OffersStatusFilter }[] = [
  { label: "Por postular", value: "pending" },
  { label: "Solo nuevas", value: "new" },
  { label: "Guardadas", value: "shortlisted" },
  { label: "CV listo", value: "prepared" },
  { label: "Todas (incl. postuladas)", value: "applied_all" },
]

const MAX_AGE_ITEMS = [
  { label: "Publicado: Todos", value: ALL_VALUE },
  { label: "Últimos 3 días", value: "3" },
  { label: "Últimos 7 días", value: "7" },
  { label: "Últimos 14 días", value: "14" },
  { label: "Últimos 30 días", value: "30" },
]

export function OffersWorkbench({
  userId,
  user,
  tracks,
  items,
  total,
  loading,
  activeTrack,
  availableSources,
  search,
  onSearchChange,
  statusFilter,
  onStatusFilterChange,
  sourceFilter,
  onSourceFilterChange,
  maxAgeDays,
  onMaxAgeDaysChange,
  minLexicalScore,
  onMinLexicalScoreChange,
  prefilterOnly,
  onPrefilterOnlyChange,
  selectedJobId,
  onSelectJob,
  selectedDetail,
  detailLoading,
  onMutated,
  onDetailUpdated,
  onJobMovedOut,
  onJobRejected,
  onManualOfferCreated,
}: OffersWorkbenchProps) {
  const [mobileSheetOpen, setMobileSheetOpen] = React.useState(false)
  const [manualDialogOpen, setManualDialogOpen] = React.useState(false)

  const cvEnabled = activeTrack ? activeTrack.effective_cv_enabled : user.cv_enabled
  const hideMovedOut = statusFilter !== "applied_all"

  const handleManualCreated = async (
    created: JobDetailResponse,
    chosenTrackId: string | null
  ) => {
    await onManualOfferCreated(created, chosenTrackId)
    if (window.matchMedia("(max-width: 1023px)").matches) {
      setMobileSheetOpen(true)
    }
  }

  const sourceSelectItems = React.useMemo(
    () => [
      { label: "Todos los portales", value: ALL_VALUE },
      ...availableSources.map((src) => ({ label: src, value: src })),
    ],
    [availableSources]
  )

  const handleChooseJob = (jobId: number) => {
    onSelectJob(jobId)
    if (window.matchMedia("(max-width: 1023px)").matches) {
      setMobileSheetOpen(true)
    }
  }

  const handleMovedOut = React.useCallback(
    (jobId: number) => {
      onJobMovedOut?.(jobId)
      if (items.length <= 1) {
        setMobileSheetOpen(false)
      }
    },
    [items.length, onJobMovedOut]
  )

  const renderDossier = (slot: "desktop" | "mobile") => (
    <OfferDossier
      key={`${slot}:${userId}:${selectedDetail?.job.id ?? "none"}:${activeTrack?.track_id ?? "all"}`}
      userId={userId}
      user={user}
      tracks={tracks}
      detail={selectedDetail}
      loading={detailLoading}
      activeTrack={activeTrack}
      hideMovedOut={hideMovedOut}
      onMutated={onMutated}
      onDetailUpdated={onDetailUpdated}
      onJobMovedOut={handleMovedOut}
      onJobRejected={onJobRejected ?? handleMovedOut}
    />
  )

  return (
    <div className="flex flex-col gap-4">
      <div className="rounded-xl border bg-card p-4">
        <FieldGroup className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <Field className="min-w-60 flex-1">
              <FieldLabel htmlFor="offers-search" className="sr-only">
                Buscar ofertas
              </FieldLabel>
              <InputGroup>
                <InputGroupAddon align="inline-start">
                  <SearchIcon />
                </InputGroupAddon>
                <InputGroupInput
                  id="offers-search"
                  value={search}
                  onChange={(event) => onSearchChange(event.target.value)}
                  placeholder="Filtrar por cargo, empresa, ubicación o portal..."
                />
                {search && (
                  <InputGroupAddon align="inline-end">
                    <InputGroupButton
                      size="icon-xs"
                      aria-label="Limpiar búsqueda"
                      onClick={() => onSearchChange("")}
                    >
                      <XIcon />
                    </InputGroupButton>
                  </InputGroupAddon>
                )}
              </InputGroup>
            </Field>

            <Button variant="outline" onClick={() => setManualDialogOpen(true)}>
              <PlusIcon data-icon="inline-start" />
              Oferta manual
            </Button>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <Field className="w-auto">
              <FieldLabel htmlFor="status-filter" className="sr-only">
                Estado
              </FieldLabel>
              <Select
                items={STATUS_FILTER_ITEMS}
                value={statusFilter}
                onValueChange={(value) => {
                  if (value) onStatusFilterChange(value as OffersStatusFilter)
                }}
              >
                <SelectTrigger id="status-filter" className="w-48" aria-label="Filtrar por estado">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent alignItemWithTrigger={false}>
                  <SelectGroup>
                    {STATUS_FILTER_ITEMS.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>

            <Field className="w-auto">
              <FieldLabel htmlFor="source-filter" className="sr-only">
                Portal
              </FieldLabel>
              <Select
                items={sourceSelectItems}
                value={sourceFilter}
                onValueChange={(value) => {
                  if (value) onSourceFilterChange(value)
                }}
              >
                <SelectTrigger id="source-filter" className="w-44" aria-label="Filtrar por portal">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent alignItemWithTrigger={false}>
                  <SelectGroup>
                    {sourceSelectItems.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>

            <Field className="w-auto">
              <FieldLabel htmlFor="max-age-filter" className="sr-only">
                Publicado hace
              </FieldLabel>
              <Select
                items={MAX_AGE_ITEMS}
                value={maxAgeDays}
                onValueChange={(value) => {
                  if (value) onMaxAgeDaysChange(value)
                }}
              >
                <SelectTrigger
                  id="max-age-filter"
                  className="w-44"
                  aria-label="Filtrar por antigüedad"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent alignItemWithTrigger={false}>
                  <SelectGroup>
                    {MAX_AGE_ITEMS.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>

            <Field className="w-32">
              <FieldLabel htmlFor="min-score-filter" className="sr-only">
                Puntaje mínimo
              </FieldLabel>
              <Input
                id="min-score-filter"
                type="number"
                min={0}
                max={100}
                step={1}
                value={minLexicalScore}
                onChange={(event) => onMinLexicalScoreChange(event.target.value)}
                placeholder="Puntaje mín."
                aria-label="Puntaje mínimo"
              />
            </Field>

            {activeTrack && (
              <div className="flex items-center gap-2 sm:ml-auto">
                <Switch
                  id="include-filtered-switch"
                  checked={!prefilterOnly}
                  onCheckedChange={(checked) => onPrefilterOnlyChange(!checked)}
                />
                <Label
                  htmlFor="include-filtered-switch"
                  className="cursor-pointer text-xs font-normal text-muted-foreground"
                >
                  Incluir descartadas por filtros
                </Label>
                <Tooltip>
                  <TooltipTrigger
                    render={
                      <button
                        type="button"
                        aria-label="Qué incluye este interruptor"
                        className="inline-flex text-muted-foreground transition-colors hover:text-foreground"
                      />
                    }
                  >
                    <InfoIcon className="size-3.5" />
                  </TooltipTrigger>
                  <TooltipContent>
                    Muestra también ofertas que no pasaron el prefiltro automático de tu perfil
                    (ubicación, términos excluidos o puntaje mínimo).
                  </TooltipContent>
                </Tooltip>
              </div>
            )}
          </div>
        </FieldGroup>
      </div>

      <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(320px,410px)_1fr]">
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2 px-1 text-xs text-muted-foreground">
            <span className="shrink-0 whitespace-nowrap">
              {loading && items.length === 0
                ? "Cargando ofertas..."
                : `${total} ${total === 1 ? "oferta" : "ofertas"}`}
            </span>
            {activeTrack && (
              <span className="inline-flex items-center gap-1.5 truncate">
                <TrackColorDot trackId={activeTrack.track_id} color={activeTrack.color} />
                <span className="truncate font-medium text-foreground/80">
                  {activeTrack.display_name}
                </span>
              </span>
            )}
          </div>

          {loading && items.length === 0 ? (
            <div className="flex flex-col gap-2">
              <Skeleton className="h-24 w-full rounded-xl" />
              <Skeleton className="h-24 w-full rounded-xl" />
              <Skeleton className="h-24 w-full rounded-xl" />
            </div>
          ) : items.length === 0 ? (
            <div className="rounded-xl border bg-card py-10">
              <Empty>
                <EmptyHeader>
                  <EmptyMedia variant="icon">
                    <InboxIcon />
                  </EmptyMedia>
                  <EmptyTitle>No hay ofertas con estos filtros</EmptyTitle>
                  <EmptyDescription>
                    Probá cambiar el filtro de estado, ampliar la antigüedad, bajar el puntaje
                    mínimo o cargar una oferta manual.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            </div>
          ) : (
            <div className="flex flex-col gap-2">
              {items.map(({ job, match, application, is_new: isNew }) => {
                const isSelected = job.id === selectedJobId
                const salary = formatSalaryRange(job.salary_min, job.salary_max, job.currency)
                const matchedTerms = (match?.lexical_breakdown?.matched_terms ?? []).slice(0, 3)

                return (
                  <button
                    key={job.id}
                    type="button"
                    onClick={() => handleChooseJob(job.id)}
                    className={cn(
                      "flex w-full flex-col gap-2 rounded-xl border p-3.5 text-left transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
                      isSelected
                        ? "border-primary bg-accent/55"
                        : isNew
                          ? "bg-card hover:border-foreground/20 hover:bg-muted/40"
                          : "bg-card/60 hover:border-foreground/20 hover:bg-muted/40"
                    )}
                  >
                    <div className="flex items-start justify-between gap-2.5">
                      <div className="flex min-w-0 flex-1 items-start gap-2">
                        {isNew && (
                          <span
                            aria-label="Oferta nueva"
                            title="Nueva desde la última búsqueda"
                            className="mt-1.5 size-2 shrink-0 rounded-full bg-primary"
                          />
                        )}
                        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                          <span
                            className={cn(
                              "truncate font-heading text-base leading-snug",
                              isNew || isSelected
                                ? "font-medium text-foreground"
                                : "font-normal text-foreground/85"
                            )}
                          >
                            {job.title}
                          </span>
                          <span className="truncate text-xs text-muted-foreground">
                            {job.company}
                            {job.location ? ` · ${job.location}` : ""}
                          </span>
                        </div>
                      </div>
                      <UnifiedScoreBadge match={match} />
                    </div>

                    {matchedTerms.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1">
                        {matchedTerms.map((hit) => (
                          <Badge
                            key={`${hit.category}:${hit.term}`}
                            variant={weightBadgeVariant(hit.weight)}
                          >
                            <span>{hit.term}</span>
                            <span className="font-mono">{formatSignedWeight(hit.weight)}</span>
                          </Badge>
                        ))}
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-1.5">
                      {application && application.status !== "new" && (
                        <ApplicationStatusBadge status={application.status} />
                      )}
                      <CvStatusBadges application={application} cvEnabled={cvEnabled} />
                      <span className="text-[11px] text-muted-foreground">
                        {job.source_id}
                        {job.work_mode
                          ? ` · ${WORK_MODE_LABELS[job.work_mode] ?? job.work_mode}`
                          : ""}
                        {salary ? ` · ${salary}` : ""}
                      </span>
                      <span className="ml-auto font-mono text-[11px] text-muted-foreground">
                        {formatShortDate(job.published_at ?? job.ingested_at)}
                      </span>
                    </div>
                  </button>
                )
              })}
            </div>
          )}
        </div>

        <div className="hidden lg:sticky lg:top-4 lg:block lg:max-h-[calc(100vh-2rem)] lg:overflow-y-auto">
          {renderDossier("desktop")}
        </div>
      </div>

      <Sheet open={mobileSheetOpen} onOpenChange={setMobileSheetOpen}>
        <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-xl">
          <SheetHeader>
            <SheetTitle>{selectedDetail?.job.title ?? "Detalle de oferta"}</SheetTitle>
            <SheetDescription>
              {selectedDetail?.job.company ?? "Inspección y acciones de la oferta"}
            </SheetDescription>
          </SheetHeader>
          <div className="px-4 pb-6">{renderDossier("mobile")}</div>
        </SheetContent>
      </Sheet>

      <ManualOfferDialog
        open={manualDialogOpen}
        onOpenChange={setManualDialogOpen}
        userId={userId}
        tracks={tracks}
        defaultTrackId={activeTrack?.track_id ?? null}
        onCreated={handleManualCreated}
      />
    </div>
  )
}
