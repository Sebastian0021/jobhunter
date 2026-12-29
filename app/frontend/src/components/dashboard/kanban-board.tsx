import * as React from "react"
import { ExternalLinkIcon, FileDownIcon, KanbanSquareIcon } from "lucide-react"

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
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Skeleton } from "@/components/ui/skeleton"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { toast } from "@/components/ui/toast"
import {
  type ApplicationStatus,
  type KanbanApplicationItem,
  getUserCvPdfUrl,
  updateUserApplication,
} from "@/lib/api"
import {
  ACTIVE_KANBAN_STATUSES,
  ALL_APPLICATION_STATUSES,
  APPLICATION_STATUS_LABELS,
  CLOSED_KANBAN_STATUSES,
  formatShortDate,
  gradeBadgeVariant,
  resolveCvPdfLinks,
} from "@/lib/format"

interface KanbanBoardProps {
  userId: string
  items: KanbanApplicationItem[]
  loading: boolean
  onInspectOffer: (jobId: number, trackId: string) => void
  onUpdated: () => Promise<void>
}

export function KanbanBoard({
  userId,
  items,
  loading,
  onInspectOffer,
  onUpdated,
}: KanbanBoardProps) {
  const [viewMode, setViewMode] = React.useState<"active" | "closed">("active")
  const [updatingKey, setUpdatingKey] = React.useState<string | null>(null)

  const columns = viewMode === "active" ? ACTIVE_KANBAN_STATUSES : CLOSED_KANBAN_STATUSES
  const statusItems = ALL_APPLICATION_STATUSES.map((st) => ({
    label: APPLICATION_STATUS_LABELS[st],
    value: st,
  }))

  const handleStatusChange = async (
    item: KanbanApplicationItem,
    nextStatus: ApplicationStatus
  ) => {
    const key = `${item.job.id}:${item.application.track_id}`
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

  if (loading) {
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
                Prepará un CV o preseleccioná una oferta desde el explorador para empezar a
                seguir tu embudo acá.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">
          {items.length} {items.length === 1 ? "postulación registrada" : "postulaciones registradas"}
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
          <ToggleGroupItem value="closed">Descartadas y archivadas</ToggleGroupItem>
        </ToggleGroup>
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        {columns.map((columnStatus) => {
          const columnItems = items.filter((i) => i.application.status === columnStatus)
          return (
            <section
              key={columnStatus}
              className="flex flex-col gap-3 rounded-xl border bg-muted/35 p-3"
            >
              <div className="flex items-center justify-between px-1">
                <h3 className="text-sm font-medium text-foreground">
                  {APPLICATION_STATUS_LABELS[columnStatus]}
                </h3>
                <Badge variant="outline" className="font-mono">
                  {columnItems.length}
                </Badge>
              </div>

              {columnItems.length === 0 ? (
                <p className="px-1 py-4 text-xs text-muted-foreground">Sin elementos en esta etapa.</p>
              ) : (
                <div className="flex flex-col gap-2.5">
                  {columnItems.map((item) => {
                    const cardKey = `${item.job.id}:${item.application.track_id}`
                    const isBusy = updatingKey === cardKey
                    const fallbackPdfUrl = item.application.has_cv_pdf
                      ? (item.application.cv_download_url ??
                        getUserCvPdfUrl(userId, item.job.id, item.application.track_id))
                      : null
                    const pdfLinks = resolveCvPdfLinks(item.application, fallbackPdfUrl)

                    return (
                      <Card key={cardKey} size="sm">
                        <CardHeader>
                          <div className="flex items-start justify-between gap-2">
                            <button
                              type="button"
                              onClick={() =>
                                onInspectOffer(item.job.id, item.application.track_id)
                              }
                              className="text-left hover:underline"
                            >
                              <CardTitle>{item.job.title}</CardTitle>
                            </button>
                            {item.match?.score_grade && (
                              <Badge
                                variant={gradeBadgeVariant(item.match.score_grade)}
                                className="font-mono"
                              >
                                {item.match.score_grade}
                              </Badge>
                            )}
                          </div>
                          <CardDescription>
                            {item.job.company} ·{" "}
                            <span className="font-mono">{item.application.track_id}</span>
                          </CardDescription>
                        </CardHeader>

                        <CardContent className="flex flex-col gap-2.5">
                          {item.application.notes && (
                            <p className="line-clamp-2 text-xs text-muted-foreground">
                              {item.application.notes}
                            </p>
                          )}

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
                            <SelectTrigger size="sm" className="w-full" aria-label="Cambiar etapa">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent alignItemWithTrigger={false}>
                              <SelectGroup>
                                {statusItems.map((opt) => (
                                  <SelectItem key={opt.value} value={opt.value}>
                                    {opt.label}
                                  </SelectItem>
                                ))}
                              </SelectGroup>
                            </SelectContent>
                          </Select>
                        </CardContent>

                        <CardFooter className="justify-between gap-2">
                          <span className="font-mono text-xs text-muted-foreground">
                            {formatShortDate(
                              item.application.applied_at ?? item.application.updated_at
                            )}
                          </span>
                          <div className="flex flex-wrap items-center gap-1">
                            {pdfLinks.map((variant) => (
                              <Button
                                key={variant.lang}
                                size="xs"
                                variant="ghost"
                                render={<a href={variant.url} target="_blank" rel="noreferrer" />}
                                nativeButton={false}
                              >
                                <FileDownIcon data-icon="inline-start" />
                                {variant.label ? `PDF ${variant.label}` : "PDF"}
                              </Button>
                            ))}
                            <Button
                              size="xs"
                              variant="ghost"
                              render={<a href={item.job.url} target="_blank" rel="noreferrer" />}
                              nativeButton={false}
                              aria-label="Abrir oferta en portal"
                            >
                              <ExternalLinkIcon />
                            </Button>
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
    </div>
  )
}
