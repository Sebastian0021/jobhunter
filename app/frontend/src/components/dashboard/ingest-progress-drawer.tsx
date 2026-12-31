import * as React from "react"
import { cn } from "cn"
import {
  AlertTriangleIcon,
  CheckCircle2Icon,
  ChevronDownIcon,
  ChevronUpIcon,
  RadioIcon,
  SearchIcon,
  TerminalIcon,
  XIcon,
} from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader } from "@/components/ui/card"
import { Collapsible, CollapsibleContent } from "@/components/ui/collapsible"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSet,
} from "@/components/ui/field"
import { Progress } from "@/components/ui/progress"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { toast } from "@/components/ui/toast"
import {
  ApiError,
  type IngestProgressEventView,
  type TrackSummary,
  fetchUserIngestStatus,
  getUserIngestStreamUrl,
  startUserIngest,
} from "@/lib/api"

type LiveIngestStage = IngestProgressEventView["stage"]

export interface StartIngestOptions {
  trackId?: string | null
  trackIds?: string[] | null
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

function readEventWarning(evt: IngestProgressEventView): string | null {
  if (evt.stage !== "ingestor_done") return null
  const raw = evt.metrics?.warning
  if (typeof raw !== "string") return null
  const trimmed = raw.trim()
  return trimmed.length > 0 ? trimmed : null
}

function readEventPortalError(evt: IngestProgressEventView): string | null {
  if (evt.stage !== "ingestor_done") return null
  if (evt.metrics?.status !== "error") return null
  const raw = evt.metrics?.error
  if (typeof raw === "string" && raw.trim().length > 0) return raw.trim()
  return evt.message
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
  const partialWarningsRef = React.useRef<string[]>([])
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
            const warningText = readEventWarning(parsed)
            if (warningText) {
              partialWarningsRef.current.push(warningText)
            }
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
              const warningCount = partialWarningsRef.current.length
              if (warningCount > 0) {
                const warningSuffix =
                  warningCount === 1
                    ? "1 portal con aviso de límite."
                    : `${warningCount} portales con avisos de límite.`
                toast.add({
                  title: "Búsqueda completada con avisos",
                  description:
                    totalFetched !== null && totalNew !== null
                      ? `${totalFetched} ofertas leídas, ${totalNew} nuevas. ${warningSuffix}`
                      : `${parsed.message} ${warningSuffix}`,
                  type: "warning",
                })
              } else {
                toast.add({
                  title: "Búsqueda completada",
                  description:
                    totalFetched !== null && totalNew !== null
                      ? `${totalFetched} ofertas leídas, ${totalNew} nuevas incorporadas.`
                      : parsed.message,
                  type: "success",
                })
              }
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
    partialWarningsRef.current = []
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
        const hasTrackIds = Boolean(options?.trackIds && options.trackIds.length > 0)
        await startUserIngest(userId, {
          track_id: hasTrackIds ? null : (options?.trackId ?? null),
          track_ids: hasTrackIds ? options?.trackIds ?? null : null,
          ingestor_ids: options?.ingestorIds ?? null,
          clean_before: true,
          recalculate_after: true,
        })
        seenKeysRef.current.clear()
        partialWarningsRef.current = []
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
          partialWarningsRef.current = []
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

  const partialWarnings: Array<{ ingestorId: string; message: string }> = []
  const portalErrors: Array<{ ingestorId: string; message: string }> = []
  for (const evt of controller.events) {
    const warning = readEventWarning(evt)
    if (warning) {
      partialWarnings.push({ ingestorId: evt.ingestor_id ?? "portal", message: warning })
    }
    const portalError = readEventPortalError(evt)
    if (portalError) {
      portalErrors.push({ ingestorId: evt.ingestor_id ?? "portal", message: portalError })
    }
  }
  const hasPartialWarnings = partialWarnings.length > 0
  const hasPortalErrors = portalErrors.length > 0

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
            ) : controller.status === "completed" && hasPartialWarnings ? (
              <AlertTriangleIcon
                className="size-4 shrink-0 text-amber-600 dark:text-amber-400"
                aria-hidden="true"
              />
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
                {hasPartialWarnings && (
                  <Badge
                    variant="outline"
                    className="border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300"
                  >
                    <AlertTriangleIcon data-icon="inline-start" />
                    {partialWarnings.length === 1
                      ? "1 aviso"
                      : `${partialWarnings.length} avisos`}
                  </Badge>
                )}
                {hasPortalErrors && controller.status !== "error" && (
                  <Badge variant="destructive">
                    <AlertTriangleIcon data-icon="inline-start" />
                    {portalErrors.length === 1
                      ? "1 portal con error"
                      : `${portalErrors.length} portales con error`}
                  </Badge>
                )}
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

      {hasPartialWarnings && (
        <CardContent className="pt-0 pb-3">
          <Alert className="border-amber-500/40 bg-amber-500/10 text-amber-900 dark:text-amber-200">
            <AlertTriangleIcon className="text-amber-600 dark:text-amber-400" />
            <AlertTitle>Avisos parciales de límite de consultas</AlertTitle>
            <AlertDescription className="text-amber-900/90 dark:text-amber-200/90">
              <ul className="flex flex-col gap-1">
                {partialWarnings.map((item, idx) => (
                  <li key={`${item.ingestorId}-${idx}`}>
                    <span className="font-mono font-medium">{item.ingestorId}:</span>{" "}
                    {item.message}
                  </li>
                ))}
              </ul>
            </AlertDescription>
          </Alert>
        </CardContent>
      )}

      {hasPortalErrors && !controller.errorMessage && (
        <CardContent className="pt-0 pb-3">
          <Alert variant="destructive">
            <AlertTriangleIcon />
            <AlertTitle>Portales con error durante la búsqueda</AlertTitle>
            <AlertDescription>
              <ul className="flex flex-col gap-1">
                {portalErrors.map((item, idx) => (
                  <li key={`${item.ingestorId}-${idx}`}>
                    <span className="font-mono font-medium">{item.ingestorId}:</span>{" "}
                    {item.message}
                  </li>
                ))}
              </ul>
            </AlertDescription>
          </Alert>
        </CardContent>
      )}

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
                  const isErrorRow =
                    evt.stage === "error" ||
                    (evt.stage === "ingestor_done" && evt.metrics?.status === "error")
                  const isWarningRow = !isErrorRow && Boolean(readEventWarning(evt))
                  const badgeVariant = isErrorRow
                    ? "destructive"
                    : evt.stage === "done"
                      ? "default"
                      : "secondary"
                  return (
                    <div
                      key={`${eventKey(evt)}-${index}`}
                      className={cn(
                        "flex flex-wrap items-baseline gap-2 border-b border-border/50 pb-1 last:border-b-0 last:pb-0",
                        isErrorRow && "rounded-md bg-destructive/10 px-2 py-1",
                        isWarningRow && "rounded-md bg-amber-500/10 px-2 py-1"
                      )}
                    >
                      <span className="shrink-0 text-muted-foreground">
                        {formatTime(evt.timestamp)}
                      </span>
                      {isWarningRow ? (
                        <Badge
                          variant="outline"
                          className="border-amber-500/40 bg-amber-500/15 font-mono text-amber-800 dark:text-amber-300"
                        >
                          Aviso
                        </Badge>
                      ) : (
                        <Badge variant={badgeVariant} className="font-mono">
                          {isErrorRow ? "Error" : STAGE_BADGE_LABELS[evt.stage]}
                        </Badge>
                      )}
                      <span
                        className={cn(
                          "min-w-0 flex-1 text-foreground",
                          isWarningRow && "text-amber-900 dark:text-amber-200",
                          isErrorRow && "text-destructive"
                        )}
                      >
                        {evt.message}
                      </span>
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

type IngestScopeMode = "current" | "all_active" | "custom"

interface IngestLaunchDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  tracks: TrackSummary[]
  activeTrack: TrackSummary | null
  availableIngestors: string[]
  starting: boolean
  onLaunch: (options: StartIngestOptions) => Promise<void>
}

const ALL_PORTALS_VALUE = "__all__"

export function IngestLaunchDialog({
  open,
  onOpenChange,
  tracks,
  activeTrack,
  availableIngestors,
  starting,
  onLaunch,
}: IngestLaunchDialogProps) {
  const enabledTracks = React.useMemo(() => tracks.filter((t) => t.enabled), [tracks])

  const [scope, setScope] = React.useState<IngestScopeMode>(() =>
    activeTrack ? "current" : "all_active"
  )
  const [selectedTrackIds, setSelectedTrackIds] = React.useState<string[]>(() =>
    enabledTracks.map((t) => t.track_id)
  )
  const [portalChoice, setPortalChoice] = React.useState<string>(ALL_PORTALS_VALUE)

  React.useEffect(() => {
    if (!open) return
    setScope(activeTrack ? "current" : "all_active")
    setSelectedTrackIds(
      enabledTracks.length > 0
        ? enabledTracks.map((t) => t.track_id)
        : activeTrack
          ? [activeTrack.track_id]
          : tracks.map((t) => t.track_id)
    )
    setPortalChoice(ALL_PORTALS_VALUE)
  }, [activeTrack, enabledTracks, open, tracks])

  const portalSelectItems = React.useMemo(
    () => [
      { label: "Todos los portales habilitados", value: ALL_PORTALS_VALUE },
      ...availableIngestors.map((id) => ({ label: id, value: id })),
    ],
    [availableIngestors]
  )

  const toggleTrackSelection = (trackId: string, checked: boolean) => {
    setSelectedTrackIds((prev) =>
      checked ? Array.from(new Set([...prev, trackId])) : prev.filter((id) => id !== trackId)
    )
  }

  const canLaunch =
    tracks.length > 0 &&
    ((scope === "current" && Boolean(activeTrack)) ||
      (scope === "all_active" && enabledTracks.length > 0) ||
      (scope === "custom" && selectedTrackIds.length > 0))

  const handleConfirm = async () => {
    if (!canLaunch) return
    const ingestorIds = portalChoice === ALL_PORTALS_VALUE ? null : [portalChoice]
    let options: StartIngestOptions
    if (scope === "current" && activeTrack) {
      options = { trackIds: [activeTrack.track_id], ingestorIds }
    } else if (scope === "custom") {
      options = { trackIds: selectedTrackIds, ingestorIds }
    } else {
      options = { trackId: null, trackIds: null, ingestorIds }
    }
    onOpenChange(false)
    await onLaunch(options)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Buscar ofertas en vivo</DialogTitle>
          <DialogDescription>
            Elegí qué perfiles y portales querés consultar ahora. Las ofertas vencidas sin
            seguimiento se purgan antes de actualizar puntajes.
          </DialogDescription>
        </DialogHeader>

        <FieldGroup className="gap-4">
          <Field>
            <FieldLabel>Alcance de perfiles</FieldLabel>
            <ToggleGroup
              size="sm"
              variant="outline"
              spacing={0}
              aria-label="Alcance de perfiles a buscar"
              value={[scope]}
              onValueChange={(next) => {
                const chosen = next[0]
                if (chosen === "current" || chosen === "all_active" || chosen === "custom") {
                  setScope(chosen)
                }
              }}
            >
              <ToggleGroupItem value="current" disabled={!activeTrack}>
                Perfil actual
              </ToggleGroupItem>
              <ToggleGroupItem value="all_active">
                Todos los activos ({enabledTracks.length})
              </ToggleGroupItem>
              <ToggleGroupItem value="custom">Elegir perfiles</ToggleGroupItem>
            </ToggleGroup>
          </Field>

          {scope === "current" && activeTrack && (
            <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
              <span className="text-muted-foreground">Se consultarán las búsquedas de:</span>
              <Badge variant="secondary">{activeTrack.display_name}</Badge>
            </div>
          )}

          {scope === "all_active" && (
            <div className="flex flex-wrap items-center gap-1.5 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
              {enabledTracks.length === 0 ? (
                <span className="text-destructive">
                  No hay perfiles activos. Activá al menos uno o elegí perfiles manualmente.
                </span>
              ) : (
                <>
                  <span className="text-muted-foreground">Perfiles activos:</span>
                  {enabledTracks.map((track) => (
                    <Badge key={track.track_id} variant="secondary">
                      {track.display_name}
                    </Badge>
                  ))}
                </>
              )}
            </div>
          )}

          {scope === "custom" && (
            <FieldSet className="gap-2">
              <FieldLegend variant="label" className="mb-0">
                Perfiles a consultar ({selectedTrackIds.length}/{tracks.length})
              </FieldLegend>
              <FieldDescription>
                Marcá uno o más perfiles para esta corrida puntual.
              </FieldDescription>
              <div className="flex max-h-48 flex-col gap-2 overflow-y-auto pt-1">
                {tracks.map((track) => {
                  const checked = selectedTrackIds.includes(track.track_id)
                  return (
                    <Field
                      key={track.track_id}
                      orientation="horizontal"
                      className="justify-between rounded-lg border px-3 py-2"
                    >
                      <FieldContent>
                        <FieldLabel htmlFor={`ingest-track-${track.track_id}`} className="text-xs">
                          <span>{track.display_name}</span>
                          {!track.enabled && <Badge variant="outline">Pausado</Badge>}
                        </FieldLabel>
                      </FieldContent>
                      <Switch
                        id={`ingest-track-${track.track_id}`}
                        checked={checked}
                        onCheckedChange={(next) => toggleTrackSelection(track.track_id, next)}
                      />
                    </Field>
                  )
                })}
              </div>
              {selectedTrackIds.length === 0 && (
                <p className="text-xs text-destructive">
                  Seleccioná al menos un perfil para iniciar la búsqueda.
                </p>
              )}
            </FieldSet>
          )}

          <Field>
            <FieldLabel htmlFor="ingest-portal-select">Portal</FieldLabel>
            <FieldDescription>
              Corré todos los conectores habilitados o enfocate en un único portal.
            </FieldDescription>
            <Select
              items={portalSelectItems}
              value={portalChoice}
              onValueChange={(value) => {
                if (value) setPortalChoice(value)
              }}
            >
              <SelectTrigger id="ingest-portal-select" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent alignItemWithTrigger={false}>
                <SelectGroup>
                  {portalSelectItems.map((item) => (
                    <SelectItem key={item.value} value={item.value}>
                      {item.label}
                    </SelectItem>
                  ))}
                </SelectGroup>
              </SelectContent>
            </Select>
          </Field>
        </FieldGroup>

        <DialogFooter>
          <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
            Cancelar
          </Button>
          <Button
            type="button"
            disabled={starting || !canLaunch}
            onClick={() => void handleConfirm()}
          >
            {starting ? (
              <Spinner data-icon="inline-start" />
            ) : (
              <SearchIcon data-icon="inline-start" />
            )}
            Iniciar búsqueda
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
