import * as React from "react"
import {
  AlertTriangleIcon,
  CheckCircle2Icon,
  ChevronDownIcon,
  ChevronUpIcon,
  RadioIcon,
  TerminalIcon,
  XIcon,
} from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader } from "@/components/ui/card"
import { Collapsible, CollapsibleContent } from "@/components/ui/collapsible"
import { Progress } from "@/components/ui/progress"
import { Spinner } from "@/components/ui/spinner"
import { toast } from "@/components/ui/toast"
import {
  ApiError,
  type IngestProgressEventView,
  fetchUserIngestStatus,
  getUserIngestStreamUrl,
  startUserIngest,
} from "@/lib/api"

type LiveIngestStage = IngestProgressEventView["stage"]

export interface StartIngestOptions {
  trackId?: string | null
  ingestorIds?: string[] | null
}

export interface LiveIngestController {
  status: "idle" | "running" | "completed" | "error"
  isRunning: boolean
  starting: boolean
  reconnecting: boolean
  panelOpen: boolean
  setPanelOpen: (open: boolean) => void
  progress: number
  stageLabel: string
  activeIngestorId: string | null
  events: IngestProgressEventView[]
  summaryMetrics: Record<string, unknown> | null
  errorMessage: string | null
  start: (options?: StartIngestOptions) => Promise<void>
  dismiss: () => void
}

interface ScopedIngestState {
  ownerUserId: string | null
  status: "idle" | "running" | "completed" | "error"
  starting: boolean
  reconnecting: boolean
  panelOpen: boolean
  progress: number
  activeIngestorId: string | null
  events: IngestProgressEventView[]
  summaryMetrics: Record<string, unknown> | null
  errorMessage: string | null
}

const SSE_STAGES: LiveIngestStage[] = [
  "cleaning",
  "scraping",
  "ingestor_done",
  "recalculating",
  "done",
  "error",
  "idle",
]

const STAGE_BADGE_LABELS: Record<LiveIngestStage, string> = {
  cleaning: "Limpieza",
  scraping: "Buscando",
  ingestor_done: "Portal",
  recalculating: "Puntajes",
  done: "Listo",
  error: "Error",
  idle: "Espera",
}

const MAX_RECONNECT_ATTEMPTS = 3

function makeIdleState(ownerUserId: string | null): ScopedIngestState {
  return {
    ownerUserId,
    status: "idle",
    starting: false,
    reconnecting: false,
    panelOpen: false,
    progress: 0,
    activeIngestorId: null,
    events: [],
    summaryMetrics: null,
    errorMessage: null,
  }
}

function eventKey(evt: IngestProgressEventView): string {
  return `${evt.timestamp}|${evt.stage}|${evt.ingestor_id ?? ""}|${evt.current}|${evt.message}`
}

function computeProgress(evt: IngestProgressEventView): number {
  const total = evt.total ?? 0
  const current = evt.current ?? 0
  switch (evt.stage) {
    case "cleaning":
      return 12
    case "scraping":
      return total > 0
        ? Math.min(85, Math.round(15 + ((Math.max(1, current) - 0.5) / total) * 70))
        : 45
    case "ingestor_done":
      return total > 0 ? Math.min(88, Math.round(15 + (current / total) * 70)) : 80
    case "recalculating":
      return 94
    case "done":
      return 100
    case "error":
      return 100
    case "idle":
      return 0
  }
}

function formatStageHeadline(
  evt: IngestProgressEventView | null,
  status: LiveIngestController["status"]
): string {
  if (!evt) {
    if (status === "running") return "Limpiando vencidas…"
    if (status === "completed") return "Búsqueda completada"
    if (status === "error") return "Búsqueda detenida con error"
    return "Sin búsqueda activa"
  }
  const stepSuffix = evt.total > 0 ? ` (${evt.current}/${evt.total})` : ""
  switch (evt.stage) {
    case "cleaning":
      return "Limpiando vencidas…"
    case "scraping":
      return evt.ingestor_id
        ? `Buscando en ${evt.ingestor_id}${stepSuffix}…`
        : `Buscando ofertas${stepSuffix}…`
    case "ingestor_done":
      return evt.ingestor_id
        ? `Portal ${evt.ingestor_id} procesado${stepSuffix}`
        : `Portal procesado${stepSuffix}`
    case "recalculating":
      return "Recalculando puntajes…"
    case "done":
      return "Búsqueda completada"
    case "error":
      return "Error durante la búsqueda"
    case "idle":
      return "En espera"
  }
}

function formatTime(iso: string): string {
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return "--:--:--"
  return new Intl.DateTimeFormat(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(parsed)
}

function readNumberMetric(metrics: Record<string, unknown> | null, key: string): number | null {
  if (!metrics) return null
  const val = metrics[key]
  return typeof val === "number" && Number.isFinite(val) ? val : null
}

export function useLiveIngest({
  userId,
  onCompleted,
}: {
  userId: string | null
  onCompleted: () => Promise<void>
}): LiveIngestController {
  const [rawState, setRawState] = React.useState<ScopedIngestState>(() => makeIdleState(userId))

  const esRef = React.useRef<EventSource | null>(null)
  const reconnectTimerRef = React.useRef<number | null>(null)
  const reconnectAttemptsRef = React.useRef(0)
  const seenKeysRef = React.useRef<Set<string>>(new Set())
  const completedNotifiedRef = React.useRef(false)
  const onCompletedRef = React.useRef(onCompleted)

  React.useEffect(() => {
    onCompletedRef.current = onCompleted
  }, [onCompleted])

  const closeStreamResources = React.useCallback(() => {
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current)
      reconnectTimerRef.current = null
    }
    if (esRef.current) {
      esRef.current.close()
      esRef.current = null
    }
  }, [])

  const updateForUser = React.useCallback(
    (uid: string, updater: (prev: ScopedIngestState) => ScopedIngestState) => {
      setRawState((prev) => {
        const base = prev.ownerUserId === uid ? prev : makeIdleState(uid)
        return updater(base)
      })
    },
    []
  )

  const connectStream = React.useCallback(
    (uid: string) => {
      const openStream = () => {
        closeStreamResources()
        const source = new EventSource(getUserIngestStreamUrl(uid))
        esRef.current = source

        const handlePayload = (rawData: string) => {
          let parsed: IngestProgressEventView
          try {
            parsed = JSON.parse(rawData) as IngestProgressEventView
          } catch {
            return
          }

          reconnectAttemptsRef.current = 0
          const key = eventKey(parsed)
          const isNew = !seenKeysRef.current.has(key)
          if (isNew) {
            seenKeysRef.current.add(key)
          }

          const nextProgress = computeProgress(parsed)

          if (parsed.stage === "done") {
            closeStreamResources()
            const metrics = parsed.metrics ?? null
            updateForUser(uid, (prev) => ({
              ...prev,
              status: "completed",
              reconnecting: false,
              progress: 100,
              activeIngestorId: null,
              summaryMetrics: metrics,
              events: isNew ? [...prev.events, parsed] : prev.events,
            }))
            if (!completedNotifiedRef.current) {
              completedNotifiedRef.current = true
              const totalNew = readNumberMetric(metrics, "total_new")
              const totalFetched = readNumberMetric(metrics, "total_fetched")
              toast.add({
                title: "Búsqueda completada",
                description:
                  totalFetched !== null && totalNew !== null
                    ? `${totalFetched} ofertas leídas · ${totalNew} nuevas incorporadas.`
                    : parsed.message,
                type: "success",
              })
              void onCompletedRef.current()
            }
            return
          }

          if (parsed.stage === "error") {
            closeStreamResources()
            updateForUser(uid, (prev) => ({
              ...prev,
              status: "error",
              reconnecting: false,
              progress: 100,
              activeIngestorId: null,
              errorMessage: parsed.message,
              events: isNew ? [...prev.events, parsed] : prev.events,
            }))
            if (!completedNotifiedRef.current) {
              completedNotifiedRef.current = true
              toast.add({
                title: "La búsqueda terminó con error",
                description: parsed.message,
                type: "error",
              })
              void onCompletedRef.current()
            }
            return
          }

          if (parsed.stage === "idle") {
            closeStreamResources()
            updateForUser(uid, (prev) => ({
              ...prev,
              status: prev.status === "running" ? "idle" : prev.status,
              reconnecting: false,
              activeIngestorId: null,
              events: isNew ? [...prev.events, parsed] : prev.events,
            }))
            return
          }

          updateForUser(uid, (prev) => ({
            ...prev,
            status: "running",
            reconnecting: false,
            progress: nextProgress,
            activeIngestorId: parsed.stage === "scraping" ? (parsed.ingestor_id ?? null) : null,
            events: isNew ? [...prev.events, parsed] : prev.events,
          }))
        }

        const onNamedEvent = (event: MessageEvent<string>) => {
          if (typeof event.data === "string") {
            handlePayload(event.data)
          }
        }

        for (const stageName of SSE_STAGES) {
          source.addEventListener(stageName, onNamedEvent as EventListener)
        }
        source.onmessage = onNamedEvent

        source.onerror = () => {
          if (esRef.current !== source) return
          source.close()
          esRef.current = null

          void fetchUserIngestStatus(uid)
            .then((latest) => {
              if (latest.status === "completed") {
                updateForUser(uid, (prev) => ({
                  ...prev,
                  status: "completed",
                  progress: 100,
                  activeIngestorId: null,
                  reconnecting: false,
                }))
                if (!completedNotifiedRef.current) {
                  completedNotifiedRef.current = true
                  void onCompletedRef.current()
                }
                return
              }
              if (latest.status === "error") {
                updateForUser(uid, (prev) => ({
                  ...prev,
                  status: "error",
                  activeIngestorId: null,
                  reconnecting: false,
                  errorMessage: latest.error_message ?? "Error en la búsqueda.",
                }))
                return
              }
              if (
                latest.status === "running" &&
                reconnectAttemptsRef.current < MAX_RECONNECT_ATTEMPTS
              ) {
                reconnectAttemptsRef.current += 1
                updateForUser(uid, (prev) => ({ ...prev, reconnecting: true }))
                reconnectTimerRef.current = window.setTimeout(() => {
                  openStream()
                }, 1200)
                return
              }
              updateForUser(uid, (prev) => ({
                ...prev,
                reconnecting: false,
                status: "error",
                activeIngestorId: null,
                errorMessage: "Se interrumpió la conexión en tiempo real con el servidor.",
              }))
            })
            .catch(() => {
              updateForUser(uid, (prev) => ({
                ...prev,
                reconnecting: false,
                status: "error",
                activeIngestorId: null,
                errorMessage: "No se pudo reconectar al progreso de búsqueda.",
              }))
            })
        }
      }

      openStream()
    },
    [closeStreamResources, updateForUser]
  )

  // Attach automatically if a background search is already active when loading or changing users.
  React.useEffect(() => {
    closeStreamResources()
    seenKeysRef.current.clear()
    completedNotifiedRef.current = false
    reconnectAttemptsRef.current = 0

    if (!userId) return
    let cancelled = false
    fetchUserIngestStatus(userId)
      .then((current) => {
        if (cancelled) return
        if (current.status === "running") {
          updateForUser(userId, (prev) => ({
            ...prev,
            status: "running",
            panelOpen: true,
            progress: current.last_event ? computeProgress(current.last_event) : 8,
          }))
          connectStream(userId)
        }
      })
      .catch(() => {
        // Ignore silent status check errors on mount.
      })

    return () => {
      cancelled = true
      closeStreamResources()
    }
  }, [closeStreamResources, connectStream, updateForUser, userId])

  const state = rawState.ownerUserId === userId ? rawState : makeIdleState(userId)

  const setPanelOpen = React.useCallback(
    (open: boolean) => {
      if (!userId) return
      updateForUser(userId, (prev) => ({ ...prev, panelOpen: open }))
    },
    [updateForUser, userId]
  )

  const start = React.useCallback(
    async (options?: StartIngestOptions) => {
      if (!userId) return
      if (state.status === "running") {
        setPanelOpen(true)
        return
      }
      updateForUser(userId, (prev) => ({
        ...prev,
        starting: true,
        errorMessage: null,
        panelOpen: true,
      }))

      try {
        await startUserIngest(userId, {
          track_id: options?.trackId ?? null,
          ingestor_ids: options?.ingestorIds ?? null,
          clean_before: true,
          recalculate_after: true,
        })
        seenKeysRef.current.clear()
        completedNotifiedRef.current = false
        reconnectAttemptsRef.current = 0
        updateForUser(userId, () => ({
          ownerUserId: userId,
          status: "running",
          starting: false,
          reconnecting: false,
          panelOpen: true,
          progress: 6,
          activeIngestorId: options?.ingestorIds?.[0] ?? null,
          events: [],
          summaryMetrics: null,
          errorMessage: null,
        }))
        connectStream(userId)
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          seenKeysRef.current.clear()
          completedNotifiedRef.current = false
          reconnectAttemptsRef.current = 0
          updateForUser(userId, () => ({
            ownerUserId: userId,
            status: "running",
            starting: false,
            reconnecting: false,
            panelOpen: true,
            progress: 10,
            activeIngestorId: null,
            events: [],
            summaryMetrics: null,
            errorMessage: null,
          }))
          toast.add({
            title: "Ya había una búsqueda en curso",
            description: "Te conectamos automáticamente al progreso en vivo.",
            type: "info",
          })
          connectStream(userId)
        } else {
          const msg = err instanceof Error ? err.message : "No se pudo iniciar la búsqueda."
          updateForUser(userId, (prev) => ({
            ...prev,
            starting: false,
            status: "error",
            errorMessage: msg,
          }))
          toast.add({ title: "No se pudo iniciar la búsqueda", description: msg, type: "error" })
        }
      }
    },
    [connectStream, setPanelOpen, state.status, updateForUser, userId]
  )

  const dismiss = React.useCallback(() => {
    setPanelOpen(false)
  }, [setPanelOpen])

  const lastEvent = state.events.length > 0 ? state.events[state.events.length - 1] : null
  const stageLabel = formatStageHeadline(lastEvent, state.status)

  return {
    status: state.status,
    isRunning: state.status === "running" || state.starting,
    starting: state.starting,
    reconnecting: state.reconnecting,
    panelOpen: state.panelOpen,
    setPanelOpen,
    progress: state.progress,
    stageLabel,
    activeIngestorId: state.activeIngestorId,
    events: state.events,
    summaryMetrics: state.summaryMetrics,
    errorMessage: state.errorMessage,
    start,
    dismiss,
  }
}

interface IngestProgressDrawerProps {
  controller: LiveIngestController
}

export function IngestProgressDrawer({ controller }: IngestProgressDrawerProps) {
  const [logsOpen, setLogsOpen] = React.useState(false)
  const logContainerRef = React.useRef<HTMLDivElement | null>(null)

  React.useEffect(() => {
    if (logsOpen && logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight
    }
  }, [controller.events.length, logsOpen])

  if (!controller.panelOpen || (controller.status === "idle" && controller.events.length === 0)) {
    return null
  }

  const lastEvent =
    controller.events.length > 0 ? controller.events[controller.events.length - 1] : null
  const fetchedCount = readNumberMetric(controller.summaryMetrics, "total_fetched")
  const newCount = readNumberMetric(controller.summaryMetrics, "total_new")
  const recalcCount = readNumberMetric(controller.summaryMetrics, "recalculated_matches")
  const removedCount = readNumberMetric(controller.summaryMetrics, "removed_matches")
  const protectedCount = readNumberMetric(controller.summaryMetrics, "protected_kept")

  const statusBadgeVariant =
    controller.status === "error"
      ? "destructive"
      : controller.status === "completed"
        ? "secondary"
        : "default"

  return (
    <Card className="border-primary/25 shadow-xs">
      <CardHeader className="gap-3 pb-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex min-w-0 items-center gap-2.5">
            {controller.status === "running" || controller.starting ? (
              <Spinner className="text-primary" />
            ) : controller.status === "completed" ? (
              <CheckCircle2Icon className="size-4 shrink-0 text-primary" aria-hidden="true" />
            ) : (
              <AlertTriangleIcon
                className="size-4 shrink-0 text-destructive"
                aria-hidden="true"
              />
            )}
            <div className="flex min-w-0 flex-col gap-0.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-heading text-base font-semibold text-foreground">
                  {controller.stageLabel}
                </span>
                <Badge variant={statusBadgeVariant} className="font-mono">
                  {controller.progress}%
                </Badge>
                {controller.reconnecting && (
                  <Badge variant="outline">
                    <RadioIcon data-icon="inline-start" />
                    Reconectando…
                  </Badge>
                )}
              </div>
              {lastEvent && (
                <p className="truncate text-xs text-muted-foreground">{lastEvent.message}</p>
              )}
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              size="xs"
              variant="outline"
              onClick={() => setLogsOpen((prev) => !prev)}
              aria-expanded={logsOpen}
            >
              <TerminalIcon data-icon="inline-start" />
              Logs en vivo ({controller.events.length})
              {logsOpen ? (
                <ChevronUpIcon data-icon="inline-end" />
              ) : (
                <ChevronDownIcon data-icon="inline-end" />
              )}
            </Button>
            <Button
              type="button"
              size="icon-xs"
              variant="ghost"
              onClick={controller.dismiss}
              aria-label="Ocultar panel de progreso"
            >
              <XIcon />
            </Button>
          </div>
        </div>

        <Progress
          value={controller.progress}
          aria-label="Progreso de búsqueda de ofertas"
        />

        {controller.status === "completed" && controller.summaryMetrics && (
          <div className="flex flex-wrap items-center gap-2 pt-0.5 text-xs">
            {fetchedCount !== null && (
              <Badge variant="outline" className="font-mono">
                {fetchedCount} leídas
              </Badge>
            )}
            {newCount !== null && (
              <Badge variant="secondary" className="font-mono">
                +{newCount} nuevas
              </Badge>
            )}
            {recalcCount !== null && (
              <Badge variant="outline" className="font-mono">
                {recalcCount} recalculadas
              </Badge>
            )}
            {removedCount !== null && removedCount > 0 && (
              <Badge variant="outline" className="font-mono">
                {removedCount} vencidas purgadas
              </Badge>
            )}
            {protectedCount !== null && protectedCount > 0 && (
              <Badge variant="secondary" className="font-mono">
                {protectedCount} Kanban protegidas
              </Badge>
            )}
          </div>
        )}
      </CardHeader>

      {controller.errorMessage && (
        <CardContent className="pt-0 pb-3">
          <Alert variant="destructive">
            <AlertTriangleIcon />
            <AlertTitle>Detalle del error</AlertTitle>
            <AlertDescription>{controller.errorMessage}</AlertDescription>
          </Alert>
        </CardContent>
      )}

      <Collapsible open={logsOpen} onOpenChange={setLogsOpen}>
        <CollapsibleContent>
          <CardContent className="border-t pt-3">
            <div
              ref={logContainerRef}
              role="log"
              aria-live="polite"
              className="flex max-h-56 flex-col gap-1.5 overflow-y-auto rounded-lg border bg-muted/40 p-3 font-mono text-xs"
            >
              {controller.events.length === 0 ? (
                <span className="text-muted-foreground">
                  Esperando primeros eventos del servidor…
                </span>
              ) : (
                controller.events.map((evt, index) => {
                  const badgeVariant =
                    evt.stage === "error"
                      ? "destructive"
                      : evt.stage === "done"
                        ? "default"
                        : "secondary"
                  return (
                    <div
                      key={`${eventKey(evt)}-${index}`}
                      className="flex flex-wrap items-baseline gap-2 border-b border-border/50 pb-1 last:border-b-0 last:pb-0"
                    >
                      <span className="shrink-0 text-muted-foreground">
                        {formatTime(evt.timestamp)}
                      </span>
                      <Badge variant={badgeVariant} className="font-mono">
                        {STAGE_BADGE_LABELS[evt.stage]}
                      </Badge>
                      <span className="min-w-0 flex-1 text-foreground">{evt.message}</span>
                    </div>
                  )
                })
              )}
            </div>
          </CardContent>
        </CollapsibleContent>
      </Collapsible>
    </Card>
  )
}
