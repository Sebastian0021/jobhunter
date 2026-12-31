import * as React from "react"
import {
  ActivityIcon,
  BriefcaseIcon,
  CompassIcon,
  GraduationCapIcon,
  KanbanSquareIcon,
  SearchIcon,
  SlidersHorizontalIcon,
} from "lucide-react"

import { AiSettingsDialog } from "@/components/ai/ai-settings-dialog"
import { CareerBankEditor } from "@/components/dashboard/career-bank-editor"
import {
  IngestLaunchDialog,
  IngestProgressDrawer,
  useLiveIngest,
} from "@/components/dashboard/ingest-progress-drawer"
import { KanbanBoard } from "@/components/dashboard/kanban-board"
import { KeywordScoringEditor } from "@/components/dashboard/keyword-scoring-editor"
import { TrackColorDot } from "@/components/dashboard/offer-badges"
import { OffersWorkbench } from "@/components/dashboard/offers-workbench"
import { ScrapersPanel } from "@/components/dashboard/scrapers-panel"
import { TopBar } from "@/components/dashboard/top-bar"
import { UpdateDialog } from "@/components/dashboard/update-dialog"
import { UserPicker } from "@/components/dashboard/user-picker"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Toaster, toast } from "@/components/ui/toast"
import { TooltipProvider } from "@/components/ui/tooltip"
import {
  ApiError,
  type ApplicationStatus,
  type JobDetailResponse,
  type JobListItem,
  type KanbanApplicationItem,
  type MasterFacts,
  type ScraperHealthResponse,
  type TrackSummary,
  type UserSummary,
  checkSystemUpdates,
  fetchScraperHealth,
  fetchUserApplications,
  fetchUserJobDetail,
  fetchUserJobs,
  fetchUserMasterFacts,
  fetchUserTracks,
  fetchUsers,
} from "@/lib/api"
import { fetchUserAiSettings } from "@/lib/ai-api"
import type { OffersStatusFilter } from "@/lib/format"

type ActiveTab = "offers" | "kanban" | "scoring" | "career" | "scrapers"

const USER_STORAGE_KEY = "jobhunter:selected_user_id"

function readStoredUserId(): string | null {
  try {
    return window.localStorage.getItem(USER_STORAGE_KEY)
  } catch {
    return null
  }
}

function writeStoredUserId(userId: string | null) {
  try {
    if (userId) {
      window.localStorage.setItem(USER_STORAGE_KEY, userId)
    } else {
      window.localStorage.removeItem(USER_STORAGE_KEY)
    }
  } catch {
    // Ignore storage errors in restricted contexts.
  }
}

function filterJobsForStatus(
  items: JobListItem[],
  statusFilter: OffersStatusFilter
): JobListItem[] {
  if (statusFilter === "new") {
    return items.filter((item) => !item.application || item.application.status === "new")
  }
  return items
}

export function App() {
  const [users, setUsers] = React.useState<UserSummary[]>([])
  const [usersLoading, setUsersLoading] = React.useState(true)
  const [usersError, setUsersError] = React.useState<string | null>(null)
  const [selectedUserId, setSelectedUserId] = React.useState<string | null>(() =>
    readStoredUserId()
  )
  const [showUserPicker, setShowUserPicker] = React.useState(false)

  const [activeTab, setActiveTab] = React.useState<ActiveTab>("offers")
  const [tracks, setTracks] = React.useState<TrackSummary[]>([])
  const [selectedTrackId, setSelectedTrackId] = React.useState<string | null>(null)
  const [health, setHealth] = React.useState<ScraperHealthResponse | null>(null)
  const [masterFactsState, setMasterFactsState] = React.useState<{
    userId: string | null
    data: MasterFacts | null
  }>({ userId: null, data: null })

  const [jobs, setJobs] = React.useState<JobListItem[]>([])
  const [jobsTotal, setJobsTotal] = React.useState(0)
  const [applications, setApplications] = React.useState<KanbanApplicationItem[]>([])

  const [search, setSearch] = React.useState("")
  const [statusFilter, setStatusFilter] = React.useState<OffersStatusFilter>("pending")
  const [sourceFilter, setSourceFilter] = React.useState("all")
  const [maxAgeDays, setMaxAgeDays] = React.useState("all")
  const [minLexicalScore, setMinLexicalScore] = React.useState("")
  const [prefilterOnly, setPrefilterOnly] = React.useState(true)

  const [selectedJobId, setSelectedJobId] = React.useState<number | null>(null)
  const [detailState, setDetailState] = React.useState<{
    key: string | null
    data: JobDetailResponse | null
  }>({ key: null, data: null })

  const [bootLoading, setBootLoading] = React.useState(false)
  const [jobsLoading, setJobsLoading] = React.useState(false)
  const [loadError, setLoadError] = React.useState<string | null>(null)
  const [refreshTick, setRefreshTick] = React.useState(0)
  const [usersTick, setUsersTick] = React.useState(0)
  const [ingestDialogOpen, setIngestDialogOpen] = React.useState(false)
  const [updateDialogOpen, setUpdateDialogOpen] = React.useState(false)
  const [updateAvailable, setUpdateAvailable] = React.useState(false)
  const [aiDialogOpen, setAiDialogOpen] = React.useState(false)
  const [aiNativeActive, setAiNativeActive] = React.useState(false)
  const allowSelectionFallbackRef = React.useRef(false)

  const activeUser = React.useMemo(
    () => users.find((u) => u.user_id === selectedUserId) ?? null,
    [users, selectedUserId]
  )
  const activeUserId = activeUser?.user_id ?? null

  const activeTrack = React.useMemo(
    () => tracks.find((t) => t.track_id === selectedTrackId) ?? null,
    [tracks, selectedTrackId]
  )

  const visibleJobs = React.useMemo(
    () => filterJobsForStatus(jobs, statusFilter),
    [jobs, statusFilter]
  )

  const visibleJobsTotal = statusFilter === "new" ? visibleJobs.length : jobsTotal

  const availableSources = React.useMemo(() => {
    const set = new Set<string>()
    for (const ingestor of health?.ingestors ?? []) {
      set.add(ingestor.ingestor_id)
    }
    for (const item of jobs) {
      if (item.job.source_id) set.add(item.job.source_id)
    }
    set.add("manual")
    return Array.from(set).sort((a, b) => a.localeCompare(b))
  }, [health, jobs])

  const availableIngestors = React.useMemo(
    () =>
      (health?.ingestors ?? [])
        .map((ingestor) => ingestor.ingestor_id)
        .sort((a, b) => a.localeCompare(b)),
    [health]
  )

  const activeDetailKey =
    activeUserId && selectedJobId != null
      ? `${activeUserId}:${selectedJobId}:${selectedTrackId ?? "all"}`
      : null

  React.useEffect(() => {
    if (!activeUserId) { setAiNativeActive(false); return }
    let cancelled = false
    fetchUserAiSettings(activeUserId).then((v) => !cancelled && setAiNativeActive(v.active_engine === "native")).catch(() => !cancelled && setAiNativeActive(false))
    return () => { cancelled = true }
  }, [activeUserId])

  React.useEffect(() => {
    let cancelled = false
    checkSystemUpdates()
      .then((result) => {
        if (!cancelled) setUpdateAvailable(result.update_available)
      })
      .catch(() => {
        // Silent background check: ignore network/offline errors.
      })
    return () => {
      cancelled = true
    }
  }, [])

  React.useEffect(() => {
    let cancelled = false
    fetchUsers()
      .then((userList) => {
        if (cancelled) return
        setUsers(userList)
        setUsersError(null)
        setSelectedUserId((current) => {
          if (current && userList.some((u) => u.user_id === current)) {
            return current
          }
          writeStoredUserId(null)
          return null
        })
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setUsersError(err instanceof Error ? err.message : "No se pudo conectar con la API.")
      })
      .finally(() => {
        if (!cancelled) setUsersLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [usersTick])

  React.useEffect(() => {
    if (!activeUserId || showUserPicker) return
    let cancelled = false
    Promise.all([
      fetchUserTracks(activeUserId),
      fetchScraperHealth(),
      fetchUserMasterFacts(activeUserId).catch(() => null),
    ])
      .then(([trackList, scraperHealth, facts]) => {
        if (cancelled) return
        setTracks(trackList)
        setHealth(scraperHealth)
        setMasterFactsState({ userId: activeUserId, data: facts })
        setLoadError(null)
        setSelectedTrackId((current) => {
          if (current && trackList.some((t) => t.track_id === current)) {
            return current
          }
          const defaultTrack = trackList.find((t) => t.is_default) ?? trackList[0]
          return defaultTrack?.track_id ?? null
        })
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setLoadError(err instanceof Error ? err.message : "No se pudo conectar con la API.")
      })
      .finally(() => {
        if (!cancelled) {
          setBootLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [activeUserId, refreshTick, showUserPicker])

  React.useEffect(() => {
    if (!activeUserId || showUserPicker || bootLoading) return
    let cancelled = false

    const parsedMaxAge = maxAgeDays !== "all" ? Number.parseInt(maxAgeDays, 10) : undefined
    const parsedMinScore =
      minLexicalScore.trim() !== "" && !Number.isNaN(Number(minLexicalScore))
        ? Number(minLexicalScore)
        : undefined
    const applicationStatusParam: ApplicationStatus | undefined =
      statusFilter === "shortlisted" || statusFilter === "prepared"
        ? statusFilter
        : undefined
    const excludeAppliedParam = statusFilter === "pending" || statusFilter === "new"

    Promise.all([
      fetchUserJobs(activeUserId, {
        track_id: selectedTrackId ?? undefined,
        prefilter_only: selectedTrackId ? prefilterOnly : undefined,
        application_status: applicationStatusParam,
        exclude_applied: excludeAppliedParam,
        source_id: sourceFilter !== "all" ? sourceFilter : undefined,
        max_age_days: Number.isFinite(parsedMaxAge) ? parsedMaxAge : undefined,
        min_lexical_score: parsedMinScore,
        search: search.trim() || undefined,
        limit: 100,
      }),
      fetchUserApplications(activeUserId, selectedTrackId ?? undefined),
    ])
      .then(([jobsRes, appsRes]) => {
        if (cancelled) return
        const nextVisible = filterJobsForStatus(jobsRes.items, statusFilter)
        setJobs(jobsRes.items)
        setJobsTotal(jobsRes.total)
        setApplications(appsRes.items)
        setLoadError(null)
        setSelectedJobId((current) => {
          if (current == null) {
            allowSelectionFallbackRef.current = false
            return nextVisible[0]?.job.id ?? null
          }
          if (nextVisible.some((item) => item.job.id === current)) {
            allowSelectionFallbackRef.current = false
            return current
          }
          if (allowSelectionFallbackRef.current) {
            allowSelectionFallbackRef.current = false
            return nextVisible[0]?.job.id ?? null
          }
          return current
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
  }, [
    activeUserId,
    bootLoading,
    maxAgeDays,
    minLexicalScore,
    prefilterOnly,
    refreshTick,
    search,
    selectedTrackId,
    showUserPicker,
    sourceFilter,
    statusFilter,
  ])

  React.useEffect(() => {
    if (!activeUserId || selectedJobId == null || activeDetailKey == null) return
    let cancelled = false
    fetchUserJobDetail(activeUserId, selectedJobId, selectedTrackId ?? undefined)
      .then((detail) => {
        if (!cancelled) setDetailState({ key: activeDetailKey, data: detail })
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setDetailState({ key: activeDetailKey, data: null })
        if (err instanceof ApiError && err.status === 404) {
          allowSelectionFallbackRef.current = true
          setSelectedJobId(null)
          setRefreshTick((tick) => tick + 1)
          return
        }
        toast.add({
          title: "No se pudo cargar el detalle",
          description: err instanceof Error ? err.message : undefined,
          type: "error",
        })
      })
    return () => {
      cancelled = true
    }
  }, [activeDetailKey, activeUserId, refreshTick, selectedJobId, selectedTrackId])

  const handleSelectUser = (userId: string) => {
    allowSelectionFallbackRef.current = true
    writeStoredUserId(userId)
    setSelectedUserId(userId)
    setShowUserPicker(false)
    setBootLoading(true)
    setSelectedTrackId(null)
    setMasterFactsState({ userId: null, data: null })
    setSelectedJobId(null)
    setDetailState({ key: null, data: null })
    setStatusFilter("pending")
    setSourceFilter("all")
    setMaxAgeDays("all")
    setMinLexicalScore("")
    setSearch("")
  }

  const handleSelectTrack = React.useCallback((trackId: string | null) => {
    allowSelectionFallbackRef.current = true
    setSelectedTrackId(trackId)
  }, [])

  const handleStatusFilterChange = React.useCallback((next: OffersStatusFilter) => {
    allowSelectionFallbackRef.current = true
    setStatusFilter(next)
  }, [])

  const triggerRefresh = React.useCallback(async () => {
    setJobsLoading(true)
    setRefreshTick((tick) => tick + 1)
    setUsersTick((tick) => tick + 1)
  }, [])

  const handleJobMovedOut = React.useCallback(
    (movedJobId: number) => {
      const currentIndex = visibleJobs.findIndex((item) => item.job.id === movedJobId)
      const remaining = visibleJobs.filter((item) => item.job.id !== movedJobId)
      const nextJobId =
        remaining.length === 0
          ? null
          : (remaining[
              currentIndex >= 0 ? Math.min(currentIndex, remaining.length - 1) : 0
            ]?.job.id ?? null)

      setJobs((prev) => prev.filter((item) => item.job.id !== movedJobId))
      setJobsTotal((prev) => Math.max(0, prev - 1))
      allowSelectionFallbackRef.current = true
      setSelectedJobId((current) => (current === movedJobId ? nextJobId : current))
      void triggerRefresh()
    },
    [triggerRefresh, visibleJobs]
  )

  const ingest = useLiveIngest({
    userId: !showUserPicker && activeUser ? activeUser.user_id : null,
    onCompleted: triggerRefresh,
  })

  const handleUserUpdated = React.useCallback((updated: UserSummary) => {
    setUsers((prev) => prev.map((item) => (item.user_id === updated.user_id ? updated : item)))
    setRefreshTick((tick) => tick + 1)
  }, [])

  const handleManualOfferCreated = React.useCallback(
    async (created: JobDetailResponse, chosenTrackId: string | null) => {
      const nextTrackId = chosenTrackId ?? selectedTrackId
      if (chosenTrackId && chosenTrackId !== selectedTrackId) {
        setSelectedTrackId(chosenTrackId)
      }
      if (statusFilter === "shortlisted" || statusFilter === "prepared") {
        setStatusFilter("pending")
      }
      setSearch("")
      setMinLexicalScore("")
      setSourceFilter("all")
      setMaxAgeDays("all")
      setSelectedJobId(created.job.id)
      if (activeUser) {
        const nextKey = `${activeUser.user_id}:${created.job.id}:${nextTrackId ?? "all"}`
        setDetailState({ key: nextKey, data: created })
      }
      setRefreshTick((tick) => tick + 1)
    },
    [activeUser, selectedTrackId, statusFilter]
  )

  const handleDetailUpdated = React.useCallback(
    (updatedDetail: JobDetailResponse) => {
      setDetailState((prev) =>
        prev.key === activeDetailKey && updatedDetail.job.id === selectedJobId
          ? { key: prev.key, data: updatedDetail }
          : prev
      )
    },
    [activeDetailKey, selectedJobId]
  )

  const handleInspectFromKanban = React.useCallback((jobId: number, trackId: string) => {
    allowSelectionFallbackRef.current = false
    setSelectedTrackId(trackId)
    setSelectedJobId(jobId)
    setActiveTab("offers")
  }, [])

  if (showUserPicker || !activeUser) {
    return (
      <Toaster>
        <UserPicker
          users={users}
          loading={usersLoading}
          error={usersError}
          onSelectUser={handleSelectUser}
          onRetry={() => {
            setUsersLoading(true)
            setUsersTick((t) => t + 1)
          }}
        />
      </Toaster>
    )
  }

  const detailLoading = activeDetailKey !== null && detailState.key !== activeDetailKey
  const visibleDetail =
    activeDetailKey !== null && detailState.key === activeDetailKey ? detailState.data : null
  const activeMasterFacts =
    masterFactsState.userId === activeUser.user_id ? masterFactsState.data : null
  const activeMasterFactsLoading = masterFactsState.userId !== activeUser.user_id

  return (
    <Toaster>
      <TooltipProvider>
        <div className="flex min-h-svh flex-col bg-background">
          <TopBar
            users={users}
            activeUser={activeUser}
            onSelectUser={handleSelectUser}
            onOpenUserPicker={() => {
              setUsersLoading(true)
              setUsersTick((t) => t + 1)
              setShowUserPicker(true)
            }}
            tracks={tracks}
            selectedTrackId={selectedTrackId}
            onSelectTrack={handleSelectTrack}
            health={health}
            refreshing={bootLoading || jobsLoading}
            onRefresh={() => void triggerRefresh()}
            onOpenScrapersTab={() => setActiveTab("scrapers")}
            updateAvailable={updateAvailable}
            onOpenUpdateDialog={() => setUpdateDialogOpen(true)}
            aiNativeActive={aiNativeActive}
            onOpenAiSettings={() => setAiDialogOpen(true)}
            searchSlot={
              <Button
                type="button"
                size="sm"
                variant="default"
                disabled={ingest.starting || (!ingest.isRunning && tracks.length === 0)}
                onClick={() => {
                  if (ingest.isRunning) {
                    ingest.setPanelOpen(true)
                  } else {
                    setIngestDialogOpen(true)
                  }
                }}
              >
                {ingest.isRunning ? (
                  <Spinner data-icon="inline-start" />
                ) : (
                  <SearchIcon data-icon="inline-start" />
                )}
                {ingest.isRunning ? `Buscando (${ingest.progress}%)` : "Buscar ofertas"}
              </Button>
            }
          />

          <main className="mx-auto flex w-full max-w-7xl flex-1 flex-col gap-5 px-4 py-6 sm:px-6">
            <IngestProgressDrawer controller={ingest} />
            <UpdateDialog
              open={updateDialogOpen}
              onOpenChange={setUpdateDialogOpen}
              onCheckCompleted={(result) => setUpdateAvailable(result.update_available)}
            />
            <AiSettingsDialog open={aiDialogOpen} onOpenChange={setAiDialogOpen} userId={activeUser.user_id} onStatusChanged={(view) => setAiNativeActive(view.active_engine === "native")} />
            <IngestLaunchDialog
              open={ingestDialogOpen}
              onOpenChange={setIngestDialogOpen}
              tracks={tracks}
              activeTrack={activeTrack}
              availableIngestors={availableIngestors}
              starting={ingest.starting}
              onLaunch={ingest.start}
            />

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
                  next === "career" ||
                  next === "scrapers"
                ) {
                  setActiveTab(next)
                }
              }}
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="max-w-full overflow-x-auto">
                  <TabsList>
                    <TabsTrigger value="offers">
                      <BriefcaseIcon />
                      Explorar ofertas
                      <Badge variant="secondary" className="font-mono">
                        {visibleJobsTotal}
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
                      Filtros y Pesos
                    </TabsTrigger>
                    <TabsTrigger value="career">
                      <GraduationCapIcon />
                      Mi Carrera
                    </TabsTrigger>
                    <TabsTrigger value="scrapers">
                      <ActivityIcon />
                      Conectores
                    </TabsTrigger>
                  </TabsList>
                </div>

                {activeTrack && (
                  <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                    <span>Perfil activo:</span>
                    <Badge variant="outline">
                      <TrackColorDot trackId={activeTrack.track_id} color={activeTrack.color} />
                      {activeTrack.display_name}
                    </Badge>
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
                            YAML en{" "}
                            <code className="font-mono">
                              data/users/{activeUser.user_id}/tracks/
                            </code>{" "}
                            tomando como base <code className="font-mono">app/examples/</code>.
                          </EmptyDescription>
                        </EmptyHeader>
                      </Empty>
                    </CardContent>
                  </Card>
                ) : (
                  <OffersWorkbench
                    userId={activeUser.user_id}
                    user={activeUser}
                    tracks={tracks}
                    items={visibleJobs}
                    total={visibleJobsTotal}
                    loading={bootLoading || (jobsLoading && jobs.length === 0)}
                    activeTrack={activeTrack}
                    availableSources={availableSources}
                    search={search}
                    onSearchChange={setSearch}
                    statusFilter={statusFilter}
                    onStatusFilterChange={handleStatusFilterChange}
                    sourceFilter={sourceFilter}
                    onSourceFilterChange={setSourceFilter}
                    maxAgeDays={maxAgeDays}
                    onMaxAgeDaysChange={setMaxAgeDays}
                    minLexicalScore={minLexicalScore}
                    onMinLexicalScoreChange={setMinLexicalScore}
                    prefilterOnly={prefilterOnly}
                    onPrefilterOnlyChange={setPrefilterOnly}
                    selectedJobId={selectedJobId}
                    onSelectJob={setSelectedJobId}
                    selectedDetail={visibleDetail}
                    detailLoading={detailLoading}
                    onMutated={triggerRefresh}
                    onDetailUpdated={handleDetailUpdated}
                    onJobMovedOut={handleJobMovedOut}
                    onJobRejected={handleJobMovedOut}
                    onManualOfferCreated={handleManualOfferCreated}
                  />
                )}
              </TabsContent>

              <TabsContent value="kanban" className="pt-2">
                <KanbanBoard
                  userId={activeUser.user_id}
                  tracks={tracks}
                  items={applications}
                  loading={bootLoading || jobsLoading}
                  onInspectOffer={handleInspectFromKanban}
                  onUpdated={triggerRefresh}
                />
              </TabsContent>

              <TabsContent value="scoring" className="pt-2">
                <KeywordScoringEditor
                  user={activeUser}
                  activeTrack={activeTrack}
                  masterFacts={activeMasterFacts}
                  masterFactsLoading={bootLoading || activeMasterFactsLoading}
                  onSaved={triggerRefresh}
                  onUserUpdated={handleUserUpdated}
                />
              </TabsContent>

              <TabsContent value="career" className="pt-2">
                <CareerBankEditor
                  key={activeUser.user_id}
                  user={activeUser}
                  tracks={tracks}
                  onMasterFactsSaved={(saved) =>
                    setMasterFactsState({ userId: activeUser.user_id, data: saved })
                  }
                />
              </TabsContent>

              <TabsContent value="scrapers" className="pt-2">
                <ScrapersPanel
                  health={health}
                  loading={bootLoading}
                  isRunning={ingest.isRunning}
                  runningIngestorId={ingest.activeIngestorId}
                  onRunAll={() => void ingest.start({ trackId: selectedTrackId })}
                  onRunIngestor={(ingestorId) =>
                    void ingest.start({ trackId: selectedTrackId, ingestorIds: [ingestorId] })
                  }
                />
              </TabsContent>
            </Tabs>
          </main>
        </div>
      </TooltipProvider>
    </Toaster>
  )
}

export default App
