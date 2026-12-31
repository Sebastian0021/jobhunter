import * as React from "react"
import { FileCheck2Icon, InboxIcon, PlusIcon, SearchIcon, XIcon } from "lucide-react"

import { ManualOfferDialog } from "@/components/dashboard/manual-offer-dialog"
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
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import type {
  JobDetailResponse,
  JobListItem,
  QaViolationView,
  TrackSummary,
  UserSummary,
} from "@/lib/api"
import {
  APPLICATION_STATUS_LABELS,
  WORK_MODE_LABELS,
  formatAiScoreLabel,
  formatSalaryRange,
  formatShortDate,
  formatSignedWeight,
  gradeBadgeVariant,
  statusBadgeVariant,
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
  onManualOfferCreated: (created: JobDetailResponse, chosenTrackId: string | null) => Promise<void>
}

const ALL_VALUE = "all"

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
  onManualOfferCreated,
}: OffersWorkbenchProps) {
  const [mobileSheetOpen, setMobileSheetOpen] = React.useState(false)
  const [manualDialogOpen, setManualDialogOpen] = React.useState(false)
  const [qaWarningsByKey, setQaWarningsByKey] = React.useState<
    Record<string, QaViolationView[]>
  >({})

  const selectedTrackIdForQa =
    activeTrack?.track_id ??
    selectedDetail?.matches[0]?.track_id ??
    selectedDetail?.applications[0]?.track_id ??
    "all"
  const qaWarningsKey = selectedDetail
    ? `${userId}:${selectedDetail.job.id}:${selectedTrackIdForQa}`
    : null
  const currentQaWarnings = qaWarningsKey ? (qaWarningsByKey[qaWarningsKey] ?? []) : []

  const handleQaWarningsChange = React.useCallback(
    (warnings: QaViolationView[]) => {
      if (!qaWarningsKey) return
      setQaWarningsByKey((prev) => {
        if (warnings.length === 0) {
          if (!(qaWarningsKey in prev)) return prev
          const next = { ...prev }
          delete next[qaWarningsKey]
          return next
        }
        return { ...prev, [qaWarningsKey]: warnings }
      })
    },
    [qaWarningsKey]
  )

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

            <Field className="w-36">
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
              <ToggleGroup
                size="sm"
                variant="outline"
                spacing={0}
                aria-label="Filtro de preselección léxica"
                value={[prefilterOnly ? "passed" : "all"]}
                onValueChange={(next) => {
                  if (next[0] === "passed") onPrefilterOnlyChange(true)
                  if (next[0] === "all") onPrefilterOnlyChange(false)
                }}
              >
                <ToggleGroupItem value="passed">Solo aptas</ToggleGroupItem>
                <ToggleGroupItem value="all">Todas</ToggleGroupItem>
              </ToggleGroup>
            )}
          </div>
        </FieldGroup>
      </div>

      <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(320px,410px)_1fr]">
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between px-1 text-xs text-muted-foreground">
            <span>
              {loading
                ? "Cargando ofertas..."
                : `${total} ${total === 1 ? "oferta" : "ofertas"}`}
            </span>
            {activeTrack && (
              <span className="truncate font-mono">{activeTrack.track_id}</span>
            )}
          </div>

          {loading ? (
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
                    Probá ampliar la antigüedad, bajar el puntaje mínimo, ver todas las ofertas o
                    cargar una oferta manual.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            </div>
          ) : (
            <div className="flex flex-col gap-2">
              {items.map(({ job, match, application }) => {
                const isSelected = job.id === selectedJobId
                const salary = formatSalaryRange(job.salary_min, job.salary_max, job.currency)
                const aiScoreLabel = formatAiScoreLabel(match?.score_grade, match?.score_numeric)
                return (
                  <button
                    key={job.id}
                    type="button"
                    onClick={() => handleChooseJob(job.id)}
                    className={cn(
                      "flex w-full flex-col gap-2 rounded-xl border bg-card p-3.5 text-left transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
                      isSelected
                        ? "border-primary bg-accent/50"
                        : "hover:border-foreground/20 hover:bg-muted/40"
                    )}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                        <span className="truncate font-heading text-base font-medium text-foreground">
                          {job.title}
                        </span>
                        <span className="truncate text-xs text-muted-foreground">
                          {job.company}
                          {job.location ? ` · ${job.location}` : ""}
                        </span>
                      </div>
                      {(aiScoreLabel || match?.lexical_score != null) && (
                        <div className="flex shrink-0 items-center gap-1.5">
                          {aiScoreLabel ? (
                            <>
                              <Badge
                                variant={
                                  match?.score_grade
                                    ? gradeBadgeVariant(match.score_grade)
                                    : "secondary"
                                }
                                className="shrink-0 font-mono"
                              >
                                {aiScoreLabel}
                              </Badge>
                              {match?.lexical_score != null && (
                                <Badge
                                  variant="outline"
                                  className="shrink-0 font-mono text-muted-foreground"
                                >
                                  Léx {Math.round(match.lexical_score)}
                                </Badge>
                              )}
                            </>
                          ) : (
                            match?.lexical_score != null && (
                              <Badge variant="outline" className="shrink-0 font-mono">
                                {Math.round(match.lexical_score)} pts
                              </Badge>
                            )
                          )}
                        </div>
                      )}
                    </div>

                    {(match?.lexical_breakdown?.matched_terms?.length ?? 0) > 0 && (
                      <div className="flex flex-wrap items-center gap-1">
                        {(match?.lexical_breakdown?.matched_terms ?? []).slice(0, 3).map((hit) => (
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
                      <Badge variant="outline">{job.source_id}</Badge>
                      {job.work_mode && (
                        <Badge variant="outline">
                          {WORK_MODE_LABELS[job.work_mode] ?? job.work_mode}
                        </Badge>
                      )}
                      {salary && <Badge variant="secondary">{salary}</Badge>}
                      {application && (
                        <Badge variant={statusBadgeVariant(application.status)}>
                          {APPLICATION_STATUS_LABELS[application.status]}
                        </Badge>
                      )}
                      {(activeTrack ? activeTrack.effective_cv_enabled : user.cv_enabled) &&
                        (application?.has_cv_pdf ||
                          Object.keys(application?.cv_variants ?? {}).length > 0) && (
                          <Badge variant="secondary">
                            <FileCheck2Icon data-icon="inline-start" />
                            {Object.keys(application?.cv_variants ?? {}).length > 0
                              ? `PDF ${Object.keys(application?.cv_variants ?? {})
                                  .map((k) => k.toUpperCase())
                                  .sort()
                                  .join("/")}`
                              : "PDF"}
                          </Badge>
                        )}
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
          <OfferDossier
            key={`desktop:${userId}:${selectedDetail?.job.id ?? "none"}:${activeTrack?.track_id ?? "all"}:${selectedDetail?.applications.map((a) => `${a.track_id}:${a.updated_at}:${Object.keys(a.cv_variants ?? {}).join(",")}`).join("|") ?? ""}`}
            userId={userId}
            user={user}
            detail={selectedDetail}
            loading={detailLoading}
            activeTrack={activeTrack}
            qaWarnings={currentQaWarnings}
            onQaWarningsChange={handleQaWarningsChange}
            onMutated={onMutated}
            onDetailUpdated={onDetailUpdated}
          />
        </div>
      </div>

      <Sheet open={mobileSheetOpen} onOpenChange={setMobileSheetOpen}>
        <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-xl">
          <SheetHeader>
            <SheetTitle>{selectedDetail?.job.title ?? "Detalle de oferta"}</SheetTitle>
            <SheetDescription>
              {selectedDetail?.job.company ?? "Inspección y seguimiento de postulación"}
            </SheetDescription>
          </SheetHeader>
          <div className="px-4 pb-6">
            <OfferDossier
              key={`mobile:${userId}:${selectedDetail?.job.id ?? "none"}:${activeTrack?.track_id ?? "all"}:${selectedDetail?.applications.map((a) => `${a.track_id}:${a.updated_at}:${Object.keys(a.cv_variants ?? {}).join(",")}`).join("|") ?? ""}`}
              userId={userId}
              user={user}
              detail={selectedDetail}
              loading={detailLoading}
              activeTrack={activeTrack}
              qaWarnings={currentQaWarnings}
              onQaWarningsChange={handleQaWarningsChange}
              onMutated={onMutated}
              onDetailUpdated={onDetailUpdated}
            />
          </div>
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
