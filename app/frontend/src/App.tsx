import * as React from "react"
import {
  ActivityIcon,
  BriefcaseIcon,
  CompassIcon,
  KanbanSquareIcon,
  SlidersHorizontalIcon,
} from "lucide-react"

import { KanbanBoard } from "@/components/dashboard/kanban-board"
import { KeywordScoringEditor } from "@/components/dashboard/keyword-scoring-editor"
import { OffersWorkbench } from "@/components/dashboard/offers-workbench"
import { ScrapersPanel } from "@/components/dashboard/scrapers-panel"
import { TopBar } from "@/components/dashboard/top-bar"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Card, CardContent } from "@/components/ui/card"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Toaster, toast } from "@/components/ui/toast"
import {
  type JobDetailResponse,
  type JobListItem,
  type KanbanApplicationItem,
  type ScoreGrade,
  type ScraperHealthResponse,
  type TrackSummary,
  fetchApplications,
  fetchJobDetail,
  fetchJobs,
  fetchScraperHealth,
  fetchTracks,
  runBatchScoring,
} from "@/lib/api"

type ActiveTab = "offers" | "kanban" | "scoring" | "scrapers"

export function App() {
  const [activeTab, setActiveTab] = React.useState<ActiveTab>("offers")
  const [tracks, setTracks] = React.useState<TrackSummary[]>([])
  const [selectedTrackId, setSelectedTrackId] = React.useState<string | null>(null)
  const [health, setHealth] = React.useState<ScraperHealthResponse | null>(null)

  const [jobs, setJobs] = React.useState<JobListItem[]>([])
  const [jobsTotal, setJobsTotal] = React.useState(0)
  const [applications, setApplications] = React.useState<KanbanApplicationItem[]>([])

  const [search, setSearch] = React.useState("")
  const [gradeFilter, setGradeFilter] = React.useState<ScoreGrade | "all">("all")
  const [prefilterOnly, setPrefilterOnly] = React.useState(true)

  const [selectedJobId, setSelectedJobId] = React.useState<number | null>(null)
  const [detailState, setDetailState] = React.useState<{
    key: string | null
    data: JobDetailResponse | null
  }>({ key: null, data: null })

  const [bootLoading, setBootLoading] = React.useState(true)
  const [jobsLoading, setJobsLoading] = React.useState(false)
  const [batchScoring, setBatchScoring] = React.useState(false)
  const [loadError, setLoadError] = React.useState<string | null>(null)
  const [refreshTick, setRefreshTick] = React.useState(0)

  const activeTrack = React.useMemo(
    () => tracks.find((t) => t.track_id === selectedTrackId) ?? null,
    [tracks, selectedTrackId]
  )

  const activeDetailKey =
    selectedJobId != null ? `${selectedJobId}:${selectedTrackId ?? "all"}` : null

  React.useEffect(() => {
    let cancelled = false
    Promise.all([fetchTracks(), fetchScraperHealth()])
      .then(([trackList, scraperHealth]) => {
        if (cancelled) return
        setTracks(trackList)
        setHealth(scraperHealth)
        setLoadError(null)
        setSelectedTrackId((current) => {
          if (current && trackList.some((t) => t.track_id === current)) {
            return current
          }
          return trackList[0]?.track_id ?? null
        })
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setLoadError(err instanceof Error ? err.message : "No se pudo conectar con la API.")
      })
      .finally(() => {
        if (!cancelled) setBootLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [refreshTick])

  React.useEffect(() => {
    if (bootLoading) return
    let cancelled = false
    Promise.all([
      fetchJobs({
        track_id: selectedTrackId ?? undefined,
        prefilter_only: selectedTrackId ? prefilterOnly : undefined,
        grade: selectedTrackId && gradeFilter !== "all" ? gradeFilter : undefined,
        search: search.trim() || undefined,
        limit: 100,
      }),
      fetchApplications(selectedTrackId ?? undefined),
    ])
      .then(([jobsRes, appsRes]) => {
        if (cancelled) return
        setJobs(jobsRes.items)
        setJobsTotal(jobsRes.total)
        setApplications(appsRes.items)
        setLoadError(null)
        setSelectedJobId((current) => {
          if (current && jobsRes.items.some((item) => item.job.id === current)) {
            return current
          }
          return jobsRes.items[0]?.job.id ?? null
        })
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setLoadError(err instanceof Error ? err.message : "Error cargando datos del servidor.")
      })
      .finally(() => {
        if (!cancelled) setJobsLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [bootLoading, gradeFilter, prefilterOnly, refreshTick, search, selectedTrackId])

  React.useEffect(() => {
    if (selectedJobId == null || activeDetailKey == null) return
    let cancelled = false
    fetchJobDetail(selectedJobId, selectedTrackId ?? undefined)
      .then((detail) => {
        if (!cancelled) setDetailState({ key: activeDetailKey, data: detail })
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setDetailState({ key: activeDetailKey, data: null })
        toast.add({
          title: "No se pudo cargar el detalle",
          description: err instanceof Error ? err.message : undefined,
          type: "error",
        })
      })
    return () => {
      cancelled = true
    }
  }, [activeDetailKey, refreshTick, selectedJobId, selectedTrackId])

  const triggerRefresh = React.useCallback(async () => {
    setJobsLoading(true)
    setRefreshTick((tick) => tick + 1)
  }, [])

  const handleBatchScore = async () => {
    setBatchScoring(true)
    try {
      const result = await runBatchScoring(25)
      toast.add({
        title: `Evaluación completada (${result.scored_matches})`,
        description:
          result.scored_matches > 0
            ? "Se actualizaron los grados ATS y palabras clave."
            : "No había ofertas pendientes para calificar.",
        type: "success",
      })
      await triggerRefresh()
    } catch (err) {
      toast.add({
        title: "Error en evaluación en lote",
        description: err instanceof Error ? err.message : undefined,
        type: "error",
      })
    } finally {
      setBatchScoring(false)
    }
  }

  const handleInspectFromKanban = (jobId: number, trackId: string) => {
    setSelectedTrackId(trackId)
    setSelectedJobId(jobId)
    setActiveTab("offers")
  }

  const handleSelectJob = (jobId: number) => {
    setSelectedJobId(jobId)
  }

  const detailLoading = activeDetailKey !== null && detailState.key !== activeDetailKey
  const visibleDetail =
    activeDetailKey !== null && detailState.key === activeDetailKey ? detailState.data : null

  return (
    <Toaster>
      <div className="flex min-h-svh flex-col bg-background">
        <TopBar
          tracks={tracks}
          selectedTrackId={selectedTrackId}
          onSelectTrack={setSelectedTrackId}
          health={health}
          batchScoring={batchScoring}
          refreshing={bootLoading || jobsLoading}
          onRunBatchScore={() => void handleBatchScore()}
          onRefresh={() => void triggerRefresh()}
          onOpenScrapersTab={() => setActiveTab("scrapers")}
        />

        <main className="mx-auto flex w-full max-w-7xl flex-1 flex-col gap-5 px-4 py-6 sm:px-6">
          {loadError && (
            <Alert variant="destructive">
              <AlertTitle>Error de conexión con el servidor</AlertTitle>
              <AlertDescription>{loadError}</AlertDescription>
            </Alert>
          )}

          <Tabs
            value={activeTab}
            onValueChange={(next) => {
              if (
                next === "offers" ||
                next === "kanban" ||
                next === "scoring" ||
                next === "scrapers"
              ) {
                setActiveTab(next)
              }
            }}
          >
            <div className="flex flex-wrap items-center justify-between gap-3">
              <TabsList>
                <TabsTrigger value="offers">
                  <BriefcaseIcon />
                  Explorar ofertas
                  <Badge variant="secondary" className="font-mono">
                    {jobsTotal}
                  </Badge>
                </TabsTrigger>
                <TabsTrigger value="kanban">
                  <KanbanSquareIcon />
                  Tablero Kanban
                  <Badge variant="secondary" className="font-mono">
                    {applications.length}
                  </Badge>
                </TabsTrigger>
                <TabsTrigger value="scoring">
                  <SlidersHorizontalIcon />
                  Palabras y Pesos
                </TabsTrigger>
                <TabsTrigger value="scrapers">
                  <ActivityIcon />
                  Conectores
                </TabsTrigger>
              </TabsList>

              {activeTrack && (
                <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                  <span>Perfil activo:</span>
                  <Badge variant="outline">{activeTrack.display_name}</Badge>
                  {activeTrack.target_roles.slice(0, 2).map((role) => (
                    <Badge key={role} variant="secondary">
                      {role}
                    </Badge>
                  ))}
                </div>
              )}
            </div>

            <TabsContent value="offers" className="pt-2">
              {!bootLoading && tracks.length === 0 ? (
                <Card>
                  <CardContent className="py-12">
                    <Empty>
                      <EmptyHeader>
                        <EmptyMedia variant="icon">
                          <CompassIcon />
                        </EmptyMedia>
                        <EmptyTitle>Todavía no configuraste ningún perfil de búsqueda</EmptyTitle>
                        <EmptyDescription>
                          Iniciá el onboarding con Hermes por Telegram o creá tu primer archivo
                          YAML en <code className="font-mono">data/profiles/tracks/</code> tomando
                          como base <code className="font-mono">app/examples/</code>. Apenas
                          exista, aparecerá automáticamente acá.
                        </EmptyDescription>
                      </EmptyHeader>
                    </Empty>
                  </CardContent>
                </Card>
              ) : (
                <OffersWorkbench
                  items={jobs}
                  total={jobsTotal}
                  loading={bootLoading || jobsLoading}
                  activeTrack={activeTrack}
                  search={search}
                  onSearchChange={setSearch}
                  gradeFilter={gradeFilter}
                  onGradeFilterChange={setGradeFilter}
                  prefilterOnly={prefilterOnly}
                  onPrefilterOnlyChange={setPrefilterOnly}
                  selectedJobId={selectedJobId}
                  onSelectJob={handleSelectJob}
                  selectedDetail={visibleDetail}
                  detailLoading={detailLoading}
                  onMutated={triggerRefresh}
                />
              )}
            </TabsContent>

            <TabsContent value="kanban" className="pt-2">
              <KanbanBoard
                items={applications}
                loading={bootLoading || jobsLoading}
                onInspectOffer={handleInspectFromKanban}
                onUpdated={triggerRefresh}
              />
            </TabsContent>

            <TabsContent value="scoring" className="pt-2">
              <KeywordScoringEditor activeTrack={activeTrack} onSaved={triggerRefresh} />
            </TabsContent>

            <TabsContent value="scrapers" className="pt-2">
              <ScrapersPanel health={health} loading={bootLoading} />
            </TabsContent>
          </Tabs>
        </main>
      </div>
    </Toaster>
  )
}

export default App
