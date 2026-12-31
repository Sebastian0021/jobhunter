import * as React from "react"
import {
  ActivityIcon,
  ArrowUpCircleIcon,
  BriefcaseBusinessIcon,
  MonitorIcon,
  MoonIcon,
  RefreshCwIcon,
  SparklesIcon,
  SunIcon,
  UsersIcon,
} from "lucide-react"

import { TrackColorDot } from "@/components/dashboard/offer-badges"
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
import type { ScraperHealthResponse, TrackSummary, UserSummary } from "@/lib/api"

interface TopBarProps {
  users: UserSummary[]
  activeUser: UserSummary
  onSelectUser: (userId: string) => void
  onOpenUserPicker: () => void
  tracks: TrackSummary[]
  selectedTrackId: string | null
  onSelectTrack: (trackId: string | null) => void
  health: ScraperHealthResponse | null
  refreshing: boolean
  onRefresh: () => void
  onOpenScrapersTab: () => void
  updateAvailable?: boolean
  onOpenUpdateDialog?: () => void
  aiNativeActive?: boolean
  onOpenAiSettings?: () => void
  /** Slot para el botón principal "Buscar ofertas" con progreso en vivo (SSE). */
  searchSlot?: React.ReactNode
}

const ALL_TRACKS_VALUE = "__all__"
const SWITCH_USER_SCREEN_VALUE = "__picker__"

export function TopBar({
  users,
  activeUser,
  onSelectUser,
  onOpenUserPicker,
  tracks,
  selectedTrackId,
  onSelectTrack,
  health,
  refreshing,
  onRefresh,
  onOpenScrapersTab,
  updateAvailable = false,
  onOpenUpdateDialog,
  aiNativeActive = false,
  onOpenAiSettings,
  searchSlot,
}: TopBarProps) {
  const { theme, setTheme } = useTheme()

  const userSelectItems = [
    ...users.map((user) => ({
      label: user.display_name,
      value: user.user_id,
    })),
    { label: "Cambiar usuario…", value: SWITCH_USER_SCREEN_VALUE },
  ]

  const selectedTrack = React.useMemo(
    () => tracks.find((track) => track.track_id === selectedTrackId) ?? null,
    [tracks, selectedTrackId]
  )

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
              Búsqueda multi-portal, filtros claros y seguimiento
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Select
            items={userSelectItems}
            value={activeUser.user_id}
            onValueChange={(value) => {
              if (!value) return
              if (value === SWITCH_USER_SCREEN_VALUE) {
                onOpenUserPicker()
              } else if (value !== activeUser.user_id) {
                onSelectUser(value)
              }
            }}
          >
            <SelectTrigger className="w-44" aria-label="Cambiar de usuario">
              <UsersIcon className="size-3.5 text-muted-foreground" aria-hidden="true" />
              <SelectValue />
            </SelectTrigger>
            <SelectContent alignItemWithTrigger={false}>
              <SelectGroup>
                {userSelectItems.map((item) => (
                  <SelectItem key={item.value} value={item.value}>
                    {item.label}
                  </SelectItem>
                ))}
              </SelectGroup>
            </SelectContent>
          </Select>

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
                {selectedTrack && (
                  <TrackColorDot trackId={selectedTrack.track_id} color={selectedTrack.color} />
                )}
                <SelectValue />
              </SelectTrigger>
              <SelectContent alignItemWithTrigger={false}>
                <SelectGroup>
                  <SelectItem value={ALL_TRACKS_VALUE}>Todos los perfiles</SelectItem>
                  {tracks.map((track) => (
                    <SelectItem key={track.track_id} value={track.track_id}>
                      <TrackColorDot trackId={track.track_id} color={track.color} />
                      <span className="truncate">
                        {track.display_name} ({track.matched_jobs_count})
                      </span>
                    </SelectItem>
                  ))}
                </SelectGroup>
              </SelectContent>
            </Select>
          )}

          {searchSlot}

          <Button
            size="sm"
            variant="ghost"
            onClick={onOpenScrapersTab}
            aria-label="Ver estado de conectores"
          >
            <ActivityIcon data-icon="inline-start" />
            <Badge variant={healthVariant}>{healthLabel}</Badge>
          </Button>

          {onOpenAiSettings && (
            <Button type="button" size="sm" variant="outline" onClick={onOpenAiSettings} aria-label="Configurar IA">
              <SparklesIcon data-icon="inline-start" />
              <span className="hidden sm:inline">Configurar IA</span>
              <span className={aiNativeActive ? "size-2 rounded-full bg-emerald-500" : "size-2 rounded-full bg-muted-foreground/40"} aria-hidden="true" />
            </Button>
          )}

          {onOpenUpdateDialog && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={onOpenUpdateDialog}
              title={
                updateAvailable
                  ? "Hay una actualización disponible"
                  : "Buscar actualizaciones"
              }
              aria-label={
                updateAvailable
                  ? "Buscar actualizaciones (hay una versión disponible)"
                  : "Buscar actualizaciones"
              }
            >
              <ArrowUpCircleIcon data-icon="inline-start" />
              <span className="hidden sm:inline">Buscar actualizaciones</span>
              {updateAvailable && (
                <span className="size-2 rounded-full bg-primary" aria-hidden="true" />
              )}
            </Button>
          )}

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
