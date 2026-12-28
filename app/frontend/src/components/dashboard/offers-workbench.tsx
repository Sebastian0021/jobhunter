import * as React from "react"
import { FileCheck2Icon, InboxIcon, SearchIcon, XIcon } from "lucide-react"

import { OfferDossier } from "@/components/dashboard/offer-dossier"
import { Badge } from "@/components/ui/badge"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field"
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
  ScoreGrade,
  TrackSummary,
} from "@/lib/api"
import {
  APPLICATION_STATUS_LABELS,
  WORK_MODE_LABELS,
  formatSalaryRange,
  formatSignedWeight,
  gradeBadgeVariant,
  statusBadgeVariant,
  weightBadgeVariant,
} from "@/lib/format"
import { cn } from "@/lib/utils"

interface OffersWorkbenchProps {
  items: JobListItem[]
  total: number
  loading: boolean
  activeTrack: TrackSummary | null
  search: string
  onSearchChange: (value: string) => void
  gradeFilter: ScoreGrade | "all"
  onGradeFilterChange: (value: ScoreGrade | "all") => void
  prefilterOnly: boolean
  onPrefilterOnlyChange: (value: boolean) => void
  selectedJobId: number | null
  onSelectJob: (jobId: number) => void
  selectedDetail: JobDetailResponse | null
  detailLoading: boolean
  onMutated: () => Promise<void>
}

const GRADE_ITEMS = [
  { label: "Todos los grados", value: "all" },
  { label: "Grado A", value: "A" },
  { label: "Grado B", value: "B" },
  { label: "Grado C", value: "C" },
  { label: "Grado D", value: "D" },
  { label: "Grado F", value: "F" },
]

export function OffersWorkbench({
  items,
  total,
  loading,
  activeTrack,
  search,
  onSearchChange,
  gradeFilter,
  onGradeFilterChange,
  prefilterOnly,
  onPrefilterOnlyChange,
  selectedJobId,
  onSelectJob,
  selectedDetail,
  detailLoading,
  onMutated,
}: OffersWorkbenchProps) {
  const [mobileSheetOpen, setMobileSheetOpen] = React.useState(false)

  const handleChooseJob = (jobId: number) => {
    onSelectJob(jobId)
    if (window.matchMedia("(max-width: 1023px)").matches) {
      setMobileSheetOpen(true)
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="rounded-xl border bg-card p-4">
        <FieldGroup className="grid grid-cols-1 gap-3 md:grid-cols-[1fr_auto_auto]">
          <Field>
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

          {activeTrack && (
            <Field className="w-auto">
              <FieldLabel htmlFor="grade-filter" className="sr-only">
                Grado ATS
              </FieldLabel>
              <Select
                items={GRADE_ITEMS}
                value={gradeFilter}
                onValueChange={(value) => {
                  if (value) onGradeFilterChange(value as ScoreGrade | "all")
                }}
              >
                <SelectTrigger id="grade-filter" className="w-44">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent alignItemWithTrigger={false}>
                  <SelectGroup>
                    {GRADE_ITEMS.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>
          )}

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
                    Probá cambiar la búsqueda, incluir ofertas fuera del prefiltro o ejecutar una
                    nueva ingesta de conectores.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            </div>
          ) : (
            <div className="flex flex-col gap-2">
              {items.map(({ job, match, application }) => {
                const isSelected = job.id === selectedJobId
                const salary = formatSalaryRange(job.salary_min, job.salary_max, job.currency)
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
                      {match?.score_grade ? (
                        <Badge
                          variant={gradeBadgeVariant(match.score_grade)}
                          className="shrink-0 font-mono"
                        >
                          {match.score_grade}
                          {match.score_numeric != null ? ` ${Math.round(match.score_numeric)}` : ""}
                        </Badge>
                      ) : match?.lexical_score != null ? (
                        <Badge variant="outline" className="shrink-0 font-mono">
                          Léxico {Math.round(match.lexical_score)}
                        </Badge>
                      ) : null}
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
                      {application?.has_cv_pdf && (
                        <Badge variant="secondary">
                          <FileCheck2Icon data-icon="inline-start" />
                          PDF
                        </Badge>
                      )}
                    </div>
                  </button>
                )
              })}
            </div>
          )}
        </div>

        <div className="hidden lg:block">
          <OfferDossier
            key={`desktop:${selectedDetail?.job.id ?? "none"}:${activeTrack?.track_id ?? "all"}:${selectedDetail?.applications[0]?.updated_at ?? ""}`}
            detail={selectedDetail}
            loading={detailLoading}
            activeTrack={activeTrack}
            onMutated={onMutated}
          />
        </div>
      </div>

      <Sheet open={mobileSheetOpen} onOpenChange={setMobileSheetOpen}>
        <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-xl">
          <SheetHeader>
            <SheetTitle>{selectedDetail?.job.title ?? "Detalle de oferta"}</SheetTitle>
            <SheetDescription>
              {selectedDetail?.job.company ?? "Inspección y preparación de postulación"}
            </SheetDescription>
          </SheetHeader>
          <div className="px-4 pb-6">
            <OfferDossier
              key={`mobile:${selectedDetail?.job.id ?? "none"}:${activeTrack?.track_id ?? "all"}:${selectedDetail?.applications[0]?.updated_at ?? ""}`}
              detail={selectedDetail}
              loading={detailLoading}
              activeTrack={activeTrack}
              onMutated={onMutated}
            />
          </div>
        </SheetContent>
      </Sheet>
    </div>
  )
}
