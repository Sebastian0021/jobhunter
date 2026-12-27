import {
  ActivityIcon,
  BriefcaseBusinessIcon,
  MonitorIcon,
  MoonIcon,
  RefreshCwIcon,
  SparklesIcon,
  SunIcon,
} from "lucide-react"

import { useTheme } from "@/components/theme-provider"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import type { ScraperHealthResponse, TrackSummary } from "@/lib/api"

interface TopBarProps {
  tracks: TrackSummary[]
  selectedTrackId: string | null
  onSelectTrack: (trackId: string | null) => void
  health: ScraperHealthResponse | null
  batchScoring: boolean
  refreshing: boolean
  onRunBatchScore: () => void
  onRefresh: () => void
  onOpenScrapersTab: () => void
}

const ALL_TRACKS_VALUE = "__all__"

export function TopBar({
  tracks,
  selectedTrackId,
  onSelectTrack,
  health,
  batchScoring,
  refreshing,
  onRunBatchScore,
  onRefresh,
  onOpenScrapersTab,
}: TopBarProps) {
  const { theme, setTheme } = useTheme()

  const activeTrack = tracks.find((t) => t.track_id === selectedTrackId) ?? null
  const pendingCount = activeTrack
    ? activeTrack.pending_score_count
    : tracks.reduce((sum, item) => sum + item.pending_score_count, 0)

  const trackSelectItems = [
    { label: "Todos los perfiles", value: ALL_TRACKS_VALUE },
    ...tracks.map((track) => ({
      label: `${track.display_name} (${track.matched_jobs_count})`,
      value: track.track_id,
    })),
  ]

  const healthVariant =
    health?.status === "degraded"
      ? "destructive"
      : health?.status === "ok"
        ? "secondary"
        : "outline"

  const healthLabel =
    health?.status === "degraded"
      ? "Conectores con alertas"
      : health?.status === "ok"
        ? "Conectores activos"
        : "Conectores en espera"

  return (
    <header className="border-b bg-card">
      <div className="mx-auto flex w-full max-w-7xl flex-wrap items-center justify-between gap-4 px-4 py-3 sm:px-6">
        <div className="flex min-w-0 items-center gap-3">
          <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground">
            <BriefcaseBusinessIcon className="size-4" aria-hidden="true" />
          </div>
          <div className="flex min-w-0 flex-col">
            <h1 className="font-heading text-xl leading-none font-semibold tracking-tight text-foreground">
              job-hunter
            </h1>
            <p className="truncate text-xs text-muted-foreground">
              Centro personal de ofertas, CVs verificados y seguimiento
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {tracks.length > 0 && (
            <Select
              items={trackSelectItems}
              value={selectedTrackId ?? ALL_TRACKS_VALUE}
              onValueChange={(value) => {
                if (!value || value === ALL_TRACKS_VALUE) {
                  onSelectTrack(null)
                } else {
                  onSelectTrack(value)
                }
              }}
            >
              <SelectTrigger className="w-56" aria-label="Seleccionar perfil de búsqueda">
                <SelectValue />
              </SelectTrigger>
              <SelectContent alignItemWithTrigger={false}>
                <SelectGroup>
                  {trackSelectItems.map((item) => (
                    <SelectItem key={item.value} value={item.value}>
                      {item.label}
                    </SelectItem>
                  ))}
                </SelectGroup>
              </SelectContent>
            </Select>
          )}

          {tracks.length > 0 && (
            <Button
              size="sm"
              variant="secondary"
              disabled={batchScoring || pendingCount === 0}
              onClick={onRunBatchScore}
            >
              {batchScoring ? (
                <Spinner data-icon="inline-start" />
              ) : (
                <SparklesIcon data-icon="inline-start" />
              )}
              {pendingCount > 0 ? `Evaluar pendientes (${pendingCount})` : "Todo evaluado"}
            </Button>
          )}

          <Button
            size="sm"
            variant="ghost"
            onClick={onOpenScrapersTab}
            aria-label="Ver estado de conectores"
          >
            <ActivityIcon data-icon="inline-start" />
            <Badge variant={healthVariant}>{healthLabel}</Badge>
          </Button>

          <Button
            size="icon-sm"
            variant="outline"
            disabled={refreshing}
            onClick={onRefresh}
            aria-label="Actualizar datos"
          >
            {refreshing ? <Spinner /> : <RefreshCwIcon />}
          </Button>

          <ToggleGroup
            size="sm"
            variant="outline"
            spacing={0}
            aria-label="Tema de interfaz"
            value={[theme]}
            onValueChange={(next) => {
              const chosen = next[0]
              if (chosen === "light" || chosen === "dark" || chosen === "system") {
                setTheme(chosen)
              }
            }}
          >
            <ToggleGroupItem value="light" aria-label="Modo claro">
              <SunIcon />
            </ToggleGroupItem>
            <ToggleGroupItem value="dark" aria-label="Modo oscuro">
              <MoonIcon />
            </ToggleGroupItem>
            <ToggleGroupItem value="system" aria-label="Seguir sistema">
              <MonitorIcon />
            </ToggleGroupItem>
          </ToggleGroup>
        </div>
      </div>
    </header>
  )
}
