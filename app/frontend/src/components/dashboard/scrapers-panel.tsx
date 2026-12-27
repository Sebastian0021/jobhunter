import { ActivityIcon, AlertTriangleIcon, CheckCircle2Icon } from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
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
}

const RUN_STATUS_LABELS: Record<string, string> = {
  success: "Correcto",
  zero_results: "Sin resultados",
  error: "Error",
  running: "En curso",
}

export function ScrapersPanel({ health, loading }: ScrapersPanelProps) {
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

  return (
    <div className="flex flex-col gap-4">
      {!health.healthy && (
        <Alert variant="destructive">
          <AlertTriangleIcon />
          <AlertTitle>Hay conectores habilitados con fallos recientes</AlertTitle>
          <AlertDescription>
            Revisá el detalle del error en la tabla inferior. Uptime Kuma v2 puede monitorear este
            estado en <code className="font-mono">/health/scrapers?strict=true</code>.
          </AlertDescription>
        </Alert>
      )}

      <Card>
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle>Estado de conectores de ingesta</CardTitle>
              <CardDescription>
                {health.active_tracks} perfiles activos · {health.total_jobs} ofertas almacenadas
                en SQLite
              </CardDescription>
            </div>
            <Badge
              variant={
                health.status === "degraded"
                  ? "destructive"
                  : health.status === "ok"
                    ? "secondary"
                    : "outline"
              }
            >
              {health.healthy ? (
                <CheckCircle2Icon data-icon="inline-start" />
              ) : (
                <AlertTriangleIcon data-icon="inline-start" />
              )}
              Estado: {health.status}
            </Badge>
          </div>
        </CardHeader>

        <CardContent>
          {health.ingestors.length === 0 ? (
            <Empty className="py-10">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <ActivityIcon />
                </EmptyMedia>
                <EmptyTitle>Sin conectores configurados</EmptyTitle>
                <EmptyDescription>
                  Habilitá tus fuentes de ofertas en <code className="font-mono">data/config.yaml</code>{" "}
                  o mediante el onboarding de Hermes en Telegram.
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
                </TableRow>
              </TableHeader>
              <TableBody>
                {health.ingestors.map((item) => {
                  const statusVariant =
                    item.last_status === "error"
                      ? "destructive"
                      : item.last_status === "success"
                        ? "secondary"
                        : "outline"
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
                        <Badge variant={statusVariant}>
                          {item.last_status
                            ? (RUN_STATUS_LABELS[item.last_status] ?? item.last_status)
                            : "Sin ejecuciones"}
                        </Badge>
                      </TableCell>
                      <TableCell className="font-mono text-xs text-muted-foreground">
                        {formatShortDate(item.last_finished_at ?? item.last_started_at)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {item.items_fetched} / {item.items_new}
                      </TableCell>
                      <TableCell className="max-w-xs truncate text-xs text-muted-foreground">
                        {item.error_message
                          ? `${item.error_message} (${item.consecutive_errors}x)`
                          : `${item.total_runs} ejecuciones`}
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
