import { cn } from "cn"
import { ActivityIcon, AlertTriangleIcon, CheckCircle2Icon, PlayIcon, SearchIcon } from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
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
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import type { ScraperHealthResponse } from "@/lib/api"
import { formatShortDate } from "@/lib/format"

interface ScrapersPanelProps {
  health: ScraperHealthResponse | null
  loading: boolean
  isRunning: boolean
  runningIngestorId: string | null
  onRunAll: () => void
  onRunIngestor: (ingestorId: string) => void
}

const RUN_STATUS_LABELS: Record<string, string> = {
  success: "Correcto",
  zero_results: "Sin resultados",
  error: "Error",
  running: "En curso",
}

export function ScrapersPanel({
  health,
  loading,
  isRunning,
  runningIngestorId,
  onRunAll,
  onRunIngestor,
}: ScrapersPanelProps) {
  if (loading && !health) {
    return (
      <Card>
        <CardHeader>
          <Skeleton className="h-6 w-1/3" />
          <Skeleton className="h-4 w-1/2" />
        </CardHeader>
        <CardContent>
          <Skeleton className="h-40 w-full" />
        </CardContent>
      </Card>
    )
  }

  if (!health) {
    return (
      <Alert variant="destructive">
        <AlertTriangleIcon />
        <AlertTitle>No se pudo consultar /health/scrapers</AlertTitle>
        <AlertDescription>
          Verificá que el backend FastAPI esté ejecutándose y accesible desde esta interfaz.
        </AlertDescription>
      </Alert>
    )
  }

  // Ocultar conectores imap_eml inactivos de la vista operativa y de alertas.
  const visibleIngestors = health.ingestors.filter(
    (item) => !(item.ingestor_type === "imap_eml" && !item.enabled)
  )
  const hasVisibleErrors = visibleIngestors.some(
    (item) => item.enabled && item.last_status === "error"
  )
  const hasPartialWarnings = visibleIngestors.some(
    (item) => item.enabled && item.last_status !== "error" && Boolean(item.error_message)
  )
  const hasEnabledIngestors = visibleIngestors.some((item) => item.enabled)

  return (
    <div className="flex flex-col gap-4">
      {hasVisibleErrors && (
        <Alert variant="destructive">
          <AlertTriangleIcon />
          <AlertTitle>Hay conectores habilitados con fallos recientes</AlertTitle>
          <AlertDescription>
            Revisá el detalle del error en la tabla inferior o reintentá un portal puntual. Uptime
            Kuma v2 monitorea este estado en{" "}
            <code className="font-mono">/health/scrapers?strict=true</code>.
          </AlertDescription>
        </Alert>
      )}

      {hasPartialWarnings && (
        <Alert className="border-amber-500/40 bg-amber-500/10 text-amber-900 dark:text-amber-200">
          <AlertTriangleIcon className="text-amber-600 dark:text-amber-400" />
          <AlertTitle>Algunos conectores tuvieron avisos parciales</AlertTitle>
          <AlertDescription className="text-amber-900/90 dark:text-amber-200/90">
            Se obtuvieron ofertas, pero uno o más portales limitaron parte de las consultas.
            Revisá la columna de diagnóstico para ver el detalle.
          </AlertDescription>
        </Alert>
      )}

      <Card>
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <CardTitle>Estado de conectores de ingesta</CardTitle>
              <CardDescription>
                {health.active_tracks} perfiles activos · {health.total_jobs} ofertas almacenadas
                en SQLite
              </CardDescription>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {hasVisibleErrors ? (
                <Badge variant="destructive">
                  <AlertTriangleIcon data-icon="inline-start" />
                  Estado: degraded
                </Badge>
              ) : hasPartialWarnings ? (
                <Badge
                  variant="outline"
                  className="border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300"
                >
                  <AlertTriangleIcon data-icon="inline-start" />
                  Estado: con avisos
                </Badge>
              ) : (
                <Badge variant={health.status === "ok" ? "secondary" : "outline"}>
                  <CheckCircle2Icon data-icon="inline-start" />
                  Estado: {health.status}
                </Badge>
              )}

              {hasEnabledIngestors && (
                <Button
                  type="button"
                  size="sm"
                  variant="default"
                  disabled={isRunning}
                  onClick={onRunAll}
                >
                  {isRunning && !runningIngestorId ? (
                    <Spinner data-icon="inline-start" />
                  ) : (
                    <SearchIcon data-icon="inline-start" />
                  )}
                  Buscar en todos
                </Button>
              )}
            </div>
          </div>
        </CardHeader>

        <CardContent>
          {visibleIngestors.length === 0 ? (
            <Empty className="py-10">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <ActivityIcon />
                </EmptyMedia>
                <EmptyTitle>Sin conectores configurados</EmptyTitle>
                <EmptyDescription>
                  Habilitá tus fuentes de ofertas en{" "}
                  <code className="font-mono">data/config.yaml</code> o mediante el onboarding de
                  Hermes en Telegram.
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Conector</TableHead>
                  <TableHead>Tipo</TableHead>
                  <TableHead>Estado</TableHead>
                  <TableHead>Última ejecución</TableHead>
                  <TableHead className="text-right">Obtenidas / Nuevas</TableHead>
                  <TableHead>Diagnóstico</TableHead>
                  <TableHead className="text-right">Acción</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {visibleIngestors.map((item) => {
                  const isErrorStatus = item.last_status === "error"
                  const hasWarningMessage = !isErrorStatus && Boolean(item.error_message)
                  const isSuccessWithWarning =
                    item.last_status === "success" && Boolean(item.error_message)
                  const statusVariant = isErrorStatus
                    ? "destructive"
                    : item.last_status === "success"
                      ? "secondary"
                      : "outline"
                  const isThisRunning = isRunning && runningIngestorId === item.ingestor_id
                  const diagnosticText = item.error_message
                    ? item.consecutive_errors > 0
                      ? `${item.error_message} (${item.consecutive_errors}x)`
                      : item.error_message
                    : `${item.total_runs} ejecuciones`
                  return (
                    <TableRow key={item.ingestor_id}>
                      <TableCell className="font-mono text-xs font-medium">
                        {item.ingestor_id}
                        {!item.enabled && (
                          <Badge variant="outline" className="ml-2">
                            Pausado
                          </Badge>
                        )}
                      </TableCell>
                      <TableCell className="text-muted-foreground">{item.ingestor_type}</TableCell>
                      <TableCell>
                        {isThisRunning ? (
                          <Badge variant="outline">Buscando…</Badge>
                        ) : isSuccessWithWarning ? (
                          <Badge
                            variant="outline"
                            className="border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300"
                          >
                            <AlertTriangleIcon data-icon="inline-start" />
                            Con avisos
                          </Badge>
                        ) : (
                          <Badge variant={statusVariant}>
                            {item.last_status
                              ? (RUN_STATUS_LABELS[item.last_status] ?? item.last_status)
                              : "Sin ejecuciones"}
                          </Badge>
                        )}
                      </TableCell>
                      <TableCell className="font-mono text-xs text-muted-foreground">
                        {formatShortDate(item.last_finished_at ?? item.last_started_at)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {item.items_fetched} / {item.items_new}
                      </TableCell>
                      <TableCell
                        title={item.error_message ?? undefined}
                        className={cn(
                          "max-w-xs truncate text-xs",
                          hasWarningMessage
                            ? "text-amber-700 dark:text-amber-400"
                            : isErrorStatus && item.error_message
                              ? "text-destructive"
                              : "text-muted-foreground"
                        )}
                      >
                        {diagnosticText}
                      </TableCell>
                      <TableCell className="text-right">
                        <Button
                          type="button"
                          size="xs"
                          variant="outline"
                          disabled={!item.enabled || isRunning}
                          onClick={() => onRunIngestor(item.ingestor_id)}
                        >
                          {isThisRunning ? (
                            <Spinner data-icon="inline-start" />
                          ) : (
                            <PlayIcon data-icon="inline-start" />
                          )}
                          {isThisRunning ? "Buscando…" : "Buscar ahora"}
                        </Button>
                      </TableCell>
                    </TableRow>
                  )
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
