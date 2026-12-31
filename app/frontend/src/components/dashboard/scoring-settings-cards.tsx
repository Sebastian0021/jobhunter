import * as React from "react"
import {
  CheckCircle2Icon,
  ClockIcon,
  InfoIcon,
  SaveIcon,
  ShieldCheckIcon,
  SparklesIcon,
  Trash2Icon,
  UserCogIcon,
} from "lucide-react"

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
  Field,
  FieldContent,
  FieldDescription,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSet,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Separator } from "@/components/ui/separator"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { toast } from "@/components/ui/toast"
import {
  type CleanupResponse,
  type CvLanguageOption,
  type SalaryPeriod,
  type TrackColorKey,
  type TrackScoringConfigView,
  type TrackSummary,
  type UserSummary,
  type WorkMode,
  runUserCleanup,
  updateUser,
} from "@/lib/api"

export type ExperienceLevelValue = TrackScoringConfigView["experience_level"]

export interface ScoringDraft {
  display_name: string
  color: TrackColorKey | null
  purpose: string
  enabled: boolean
  is_default: boolean
  cv_enabled: boolean | null
  experience_level: ExperienceLevelValue
  work_modes: WorkMode[]
  salary_expectation: {
    min: number | null
    max: number | null
    currency: string
    period: SalaryPeriod
  }
  availability: string
  form_answers: {
    introduction: string
    salary_note: string
    availability_note: string
  }
  cv_settings: {
    theme: string
    max_pages: number
    locale: string
    default_language: CvLanguageOption
    underline_links: boolean
    evidence_tags: string[]
    excluded_evidence_ids: string[]
  }
  ingestors: string[]
  search_queries: string[]
  target_roles: string[]
  required_keywords: string[]
  preferred_keywords: string[]
  dealbreakers: string[]
  locations: string[]
  lexical_scoring: {
    keyword_weights: Record<string, number>
    default_preferred_weight: number
    default_role_weight: number
    remote_keywords: string[]
    source_bonuses: Record<string, number>
    min_score: number
    enforce_locations: boolean
    required_keywords_mode: "all" | "any"
    max_active_days: number
    enforce_max_active_days: boolean
    max_freshness_score: number
    max_years_experience: number | null
    experience_years_mode: "discard" | "penalize"
    experience_years_penalty: number
    apply_experience_filter_by_source: Record<string, boolean>
  }
}

export interface SaveRecalcSummary {
  recalculated_matches: number
  passed_matches: number
}

const EXPERIENCE_LEVEL_OPTIONS: Array<{ value: ExperienceLevelValue; label: string }> = [
  { value: "any", label: "Cualquiera" },
  { value: "junior", label: "Junior / Trainee" },
  { value: "mid", label: "Semi-Senior / Mid" },
  { value: "senior", label: "Senior" },
]

const MAX_ACTIVE_DAYS_PRESETS = ["3", "7", "14", "30", "365"]

interface UserAndTrackSettingsCardProps {
  user: UserSummary
  activeTrack: TrackSummary
  draft: ScoringDraft
  availableIngestors: string[]
  onMutateDraft: (updater: (current: ScoringDraft) => ScoringDraft) => void
  onUserUpdated: (updated: UserSummary) => void
}

export function UserAndTrackSettingsCard({
  user,
  activeTrack,
  draft,
  availableIngestors,
  onMutateDraft,
  onUserUpdated,
}: UserAndTrackSettingsCardProps) {
  const userKey = `${user.user_id}:${user.display_name}`
  const [userDraft, setUserDraft] = React.useState<{
    key: string
    displayName: string
  } | null>(null)
  const [savingUser, setSavingUser] = React.useState(false)
  const [togglingUserCv, setTogglingUserCv] = React.useState(false)

  const displayName = userDraft?.key === userKey ? userDraft.displayName : user.display_name

  const setDisplayName = (value: string) => setUserDraft({ key: userKey, displayName: value })

  const userTextDirty = displayName.trim() !== user.display_name

  const handleToggleUserCv = async (checked: boolean) => {
    setTogglingUserCv(true)
    try {
      const updated = await updateUser(user.user_id, { cv_enabled: checked })
      onUserUpdated(updated)
      toast.add({
        title: checked ? "Funciones de CV PDF activadas" : "Funciones de CV PDF desactivadas",
        description: `Preferencia guardada para ${updated.display_name}.`,
        type: "success",
      })
    } catch (err) {
      toast.add({
        title: "No se pudo actualizar el usuario",
        description: err instanceof Error ? err.message : undefined,
        type: "error",
      })
    } finally {
      setTogglingUserCv(false)
    }
  }

  const handleSaveUserFields = async () => {
    const cleanName = displayName.trim()
    if (!cleanName) {
      toast.add({ title: "El nombre visible no puede estar vacío", type: "error" })
      return
    }
    setSavingUser(true)
    try {
      const updated = await updateUser(user.user_id, {
        display_name: cleanName,
      })
      onUserUpdated(updated)
      toast.add({
        title: "Ajustes de usuario guardados",
        description: `Nombre visible actualizado a ${updated.display_name}.`,
        type: "success",
      })
    } catch (err) {
      toast.add({
        title: "No se pudo guardar el usuario",
        description: err instanceof Error ? err.message : undefined,
        type: "error",
      })
    } finally {
      setSavingUser(false)
    }
  }

  const cvModeValue =
    draft.cv_enabled === null ? "inherit" : draft.cv_enabled ? "enabled" : "disabled"
  const effectiveCvEnabled = draft.cv_enabled ?? user.cv_enabled

  const isPortalSelected = (portalId: string) =>
    draft.ingestors.length === 0 || draft.ingestors.includes(portalId)

  const handleTogglePortal = (portalId: string, checked: boolean) => {
    onMutateDraft((current) => {
      const baseList =
        current.ingestors.length === 0 ? [...availableIngestors] : [...current.ingestors]
      const next = checked
        ? Array.from(new Set([...baseList, portalId]))
        : baseList.filter((item) => item !== portalId)
      return { ...current, ingestors: next }
    })
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-col gap-1">
            <CardTitle className="flex items-center gap-2">
              <UserCogIcon className="size-4 text-primary" aria-hidden="true" />
              Ajustes del Usuario y del Perfil
            </CardTitle>
            <CardDescription>
              Controlá en un clic las preferencias generales de{" "}
              <span className="font-medium text-foreground">{user.display_name}</span> y las
              opciones activas del perfil{" "}
              <span className="font-medium text-foreground">{activeTrack.display_name}</span>.
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant={draft.enabled ? "secondary" : "outline"}>
              {draft.enabled ? "Perfil activo" : "Perfil pausado"}
            </Badge>
            {draft.is_default && <Badge variant="default">Principal</Badge>}
            <Badge variant="outline">
              {effectiveCvEnabled ? "CV PDF visible" : "Sin CV PDF"}
            </Badge>
          </div>
        </div>
      </CardHeader>

      <CardContent className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-0.5">
            <h3 className="text-sm font-medium text-foreground">
              Preferencias de usuario ({user.user_id})
            </h3>
            <p className="text-xs text-muted-foreground">
              Se guardan en tu archivo de usuario sin afectar a otras personas.
            </p>
          </div>

          <FieldGroup className="gap-4">
            <Field orientation="horizontal" className="justify-between rounded-lg border p-3">
              <FieldContent>
                <FieldLabel htmlFor="user-cv-enabled">Activar funciones de CV PDF</FieldLabel>
                <FieldDescription>
                  Muestra u oculta las herramientas de armado de CV PDF e IA en todos tus perfiles.
                </FieldDescription>
              </FieldContent>
              <Switch
                id="user-cv-enabled"
                checked={user.cv_enabled}
                disabled={togglingUserCv}
                onCheckedChange={(checked) => void handleToggleUserCv(checked)}
              />
            </Field>

            <Field>
              <FieldLabel htmlFor="user-display-name">Nombre visible</FieldLabel>
              <Input
                id="user-display-name"
                value={displayName}
                onChange={(event) => setDisplayName(event.target.value)}
                placeholder="Tu nombre visible"
              />
            </Field>

            <div className="flex justify-end">
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={savingUser || !userTextDirty}
                onClick={() => void handleSaveUserFields()}
              >
                {savingUser ? (
                  <Spinner data-icon="inline-start" />
                ) : (
                  <SaveIcon data-icon="inline-start" />
                )}
                Guardar ajustes de usuario
              </Button>
            </div>
          </FieldGroup>
        </div>

        <div className="flex flex-col gap-4 lg:border-l lg:pl-6">
          <div className="flex flex-col gap-0.5">
            <h3 className="text-sm font-medium text-foreground">
              Opciones del perfil ({activeTrack.display_name})
            </h3>
            <p className="text-xs text-muted-foreground">
              Estos cambios se aplican al presionar “Guardar y recalcular ofertas”.
            </p>
          </div>

          <FieldGroup className="gap-3">
            <Field>
              <FieldLabel htmlFor="track-display-name">Nombre visible del perfil</FieldLabel>
              <Input
                id="track-display-name"
                value={draft.display_name}
                onChange={(event) =>
                  onMutateDraft((cur) => ({ ...cur, display_name: event.target.value }))
                }
                placeholder="ej. Backend & Cloud"
              />
            </Field>

            <Field>
              <FieldLabel htmlFor="track-purpose">Propósito / Orientación del perfil</FieldLabel>
              <FieldDescription>
                Explicá qué tipo de oportunidades buscás con este perfil; orienta el armado del CV
                y las evaluaciones.
              </FieldDescription>
              <Textarea
                id="track-purpose"
                rows={3}
                value={draft.purpose}
                onChange={(event) =>
                  onMutateDraft((cur) => ({ ...cur, purpose: event.target.value }))
                }
                placeholder="ej. Perfil principal enfocado en producto y backend Python remoto; evitar consultoras con guardias 24/7."
              />
            </Field>

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <Field orientation="horizontal" className="justify-between rounded-lg border p-3">
                <FieldContent>
                  <FieldLabel htmlFor="track-enabled">Perfil activo</FieldLabel>
                  <FieldDescription>Incluir en las búsquedas.</FieldDescription>
                </FieldContent>
                <Switch
                  id="track-enabled"
                  checked={draft.enabled}
                  onCheckedChange={(checked) =>
                    onMutateDraft((cur) => ({ ...cur, enabled: checked }))
                  }
                />
              </Field>

              <Field orientation="horizontal" className="justify-between rounded-lg border p-3">
                <FieldContent>
                  <FieldLabel htmlFor="track-default">Perfil principal</FieldLabel>
                  <FieldDescription>Se abre al iniciar sesión.</FieldDescription>
                </FieldContent>
                <Switch
                  id="track-default"
                  checked={draft.is_default}
                  onCheckedChange={(checked) =>
                    onMutateDraft((cur) => ({ ...cur, is_default: checked }))
                  }
                />
              </Field>
            </div>

            <Field className="rounded-lg border bg-muted/20 p-3">
              <FieldLabel className="text-xs">Excepción para este perfil (CV PDF)</FieldLabel>
              <FieldDescription>
                Por defecto sigue el switch general del usuario ({user.cv_enabled ? "activado" : "desactivado"}). Estado efectivo:{" "}
                <span className="font-medium text-foreground">
                  {effectiveCvEnabled ? "activado" : "desactivado"}
                </span>
                .
              </FieldDescription>
              <ToggleGroup
                size="sm"
                variant="outline"
                spacing={0}
                aria-label="Excepción de CV PDF para este perfil"
                value={[cvModeValue]}
                onValueChange={(next) => {
                  const chosen = next[0]
                  if (!chosen) return
                  onMutateDraft((cur) => ({
                    ...cur,
                    cv_enabled: chosen === "inherit" ? null : chosen === "enabled",
                  }))
                }}
              >
                <ToggleGroupItem value="inherit">
                  Heredar ({user.cv_enabled ? "Sí" : "No"})
                </ToggleGroupItem>
                <ToggleGroupItem value="enabled">Activado</ToggleGroupItem>
                <ToggleGroupItem value="disabled">Desactivado</ToggleGroupItem>
              </ToggleGroup>
            </Field>

            {availableIngestors.length > 0 && (
              <FieldSet className="gap-2">
                <FieldLegend variant="label" className="mb-0">
                  Portales activos para este perfil
                </FieldLegend>
                <FieldDescription>
                  Activá o apagá portales puntuales sin tocar archivos YAML.
                </FieldDescription>
                <div className="grid grid-cols-1 gap-2 pt-1 sm:grid-cols-2">
                  {availableIngestors.map((portalId) => {
                    const checked = isPortalSelected(portalId)
                    return (
                      <Field
                        key={portalId}
                        orientation="horizontal"
                        className="justify-between rounded-lg border px-3 py-2"
                      >
                        <FieldLabel
                          htmlFor={`portal-switch-${portalId}`}
                          className="font-mono text-xs"
                        >
                          {portalId}
                        </FieldLabel>
                        <Switch
                          id={`portal-switch-${portalId}`}
                          checked={checked}
                          onCheckedChange={(next) => handleTogglePortal(portalId, next)}
                        />
                      </Field>
                    )
                  })}
                </div>
              </FieldSet>
            )}
          </FieldGroup>
        </div>
      </CardContent>
    </Card>
  )
}

interface ScoringFormulaCardProps {
  draft: ScoringDraft
  lastSaveSummary: SaveRecalcSummary | null
}

export function ScoringFormulaCard({ draft, lastSaveSummary }: ScoringFormulaCardProps) {
  const { lexical_scoring: scoring } = draft
  const positiveWeightsCount = Object.values(scoring.keyword_weights).filter((w) => w > 0).length
  const negativeWeightsCount = Object.values(scoring.keyword_weights).filter((w) => w < 0).length

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="flex items-center gap-2">
          <SparklesIcon className="size-4 text-primary" aria-hidden="true" />
          Cómo funciona tu puntaje
        </CardTitle>
        <CardDescription>
          Cada oferta recibe un puntaje de 0 a 100 calculado al instante ($0, sin gastar IA) para
          que las más afines queden arriba de todo.
        </CardDescription>
      </CardHeader>

      <CardContent className="flex flex-col gap-4">
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
          <div className="flex flex-col gap-1 rounded-lg border bg-muted/30 p-3">
            <span className="text-xs font-medium text-foreground">1. Palabras positivas</span>
            <p className="text-xs text-muted-foreground">
              Suman tus términos positivos ({positiveWeightsCount}), roles (+
              {scoring.default_role_weight}) y preferidas (+{scoring.default_preferred_weight}).
            </p>
          </div>
          <div className="flex flex-col gap-1 rounded-lg border bg-muted/30 p-3">
            <span className="text-xs font-medium text-foreground">2. Ubicación y remoto</span>
            <p className="text-xs text-muted-foreground">
              Coincidir con tu zona o ser remoto suma bonus.{" "}
              {scoring.enforce_locations
                ? "Fuera de zona presencial se descarta."
                : "Sin descarte estricto por zona."}
            </p>
          </div>
          <div className="flex flex-col gap-1 rounded-lg border bg-muted/30 p-3">
            <span className="text-xs font-medium text-foreground">3. Frescura</span>
            <p className="text-xs text-muted-foreground">
              Ofertas recientes suman hasta +{scoring.max_freshness_score} pts dentro de los últimos{" "}
              {scoring.max_active_days} días.
            </p>
          </div>
          <div className="flex flex-col gap-1 rounded-lg border bg-muted/30 p-3">
            <span className="text-xs font-medium text-foreground">4. Penalizaciones y filtro</span>
            <p className="text-xs text-muted-foreground">
              Restan {negativeWeightsCount} términos negativos y se oculta debajo de{" "}
              {scoring.min_score} pts o con dealbreakers.
            </p>
          </div>
        </div>

        {lastSaveSummary ? (
          <Alert>
            <CheckCircle2Icon />
            <AlertTitle>Recálculo aplicado sobre tus ofertas</AlertTitle>
            <AlertDescription>
              Se recalcularon{" "}
              <span className="font-mono font-medium text-foreground">
                {lastSaveSummary.recalculated_matches}
              </span>{" "}
              ofertas guardadas y ahora{" "}
              <span className="font-mono font-medium text-foreground">
                {lastSaveSummary.passed_matches}
              </span>{" "}
              pasan todos tus filtros activos.
            </AlertDescription>
          </Alert>
        ) : (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <InfoIcon className="size-3.5 shrink-0" aria-hidden="true" />
            <span>
              Al guardar cualquier ajuste, todas las ofertas del perfil se recalculan
              automáticamente conservando intactas tus evaluaciones IA previas.
            </span>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

interface ExperienceAndTtlCardProps {
  userId: string
  activeTrack: TrackSummary
  draft: ScoringDraft
  availableIngestors: string[]
  onMutateDraft: (updater: (current: ScoringDraft) => ScoringDraft) => void
  onCleanupDone: () => Promise<void>
}

export function ExperienceAndTtlCard({
  userId,
  activeTrack,
  draft,
  availableIngestors,
  onMutateDraft,
  onCleanupDone,
}: ExperienceAndTtlCardProps) {
  const cleanupKey = `${userId}:${activeTrack.track_id}`
  const [cleaning, setCleaning] = React.useState(false)
  const [cleanupState, setCleanupState] = React.useState<{
    key: string
    report: CleanupResponse
  } | null>(null)

  const lastCleanup = cleanupState?.key === cleanupKey ? cleanupState.report : null
  const scoring = draft.lexical_scoring
  const currentDaysStr = String(scoring.max_active_days)

  const handleCleanupNow = async () => {
    setCleaning(true)
    try {
      const report = await runUserCleanup(userId, {
        track_id: activeTrack.track_id,
        max_days_override: scoring.max_active_days,
      })
      setCleanupState({ key: cleanupKey, report })
      toast.add({
        title: `Limpieza completada (${report.removed_matches} vencidas eliminadas)`,
        description: `${report.protected_kept} ofertas en seguimiento quedaron protegidas.`,
        type: "success",
      })
      await onCleanupDone()
    } catch (err) {
      toast.add({
        title: "No se pudo limpiar ofertas vencidas",
        description: err instanceof Error ? err.message : undefined,
        type: "error",
      })
    } finally {
      setCleaning(false)
    }
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-col gap-1">
            <CardTitle className="flex items-center gap-2">
              <ClockIcon className="size-4 text-primary" aria-hidden="true" />
              Experiencia y Antigüedad
            </CardTitle>
            <CardDescription>
              Definí el nivel de experiencia deseado, el tope de años pedidos y cuántos días
              conservar ofertas sin postulación.
            </CardDescription>
          </div>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={cleaning}
            onClick={() => void handleCleanupNow()}
          >
            {cleaning ? (
              <Spinner data-icon="inline-start" />
            ) : (
              <Trash2Icon data-icon="inline-start" />
            )}
            Limpiar vencidas ahora
          </Button>
        </div>
      </CardHeader>

      <CardContent className="flex flex-col gap-5">
        {lastCleanup && (
          <Alert>
            <ShieldCheckIcon />
            <AlertTitle>Resultado de la limpieza ({scoring.max_active_days} días)</AlertTitle>
            <AlertDescription>
              Se eliminaron{" "}
              <span className="font-mono font-medium text-foreground">
                {lastCleanup.removed_matches}
              </span>{" "}
              ofertas vencidas sin seguimiento y quedaron protegidas{" "}
              <span className="font-mono font-medium text-foreground">
                {lastCleanup.protected_kept}
              </span>{" "}
              ofertas de tu tablero Kanban.
            </AlertDescription>
          </Alert>
        )}

        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <FieldGroup className="gap-4">
            <Field>
              <FieldLabel>Nivel de experiencia buscado</FieldLabel>
              <FieldDescription>
                Referencia / metadata del perfil para orientar la búsqueda (no aplica filtro
                automático duro; el corte numérico es el tope de años de experiencia).
              </FieldDescription>
              <ToggleGroup
                size="sm"
                variant="outline"
                spacing={0}
                aria-label="Nivel de experiencia"
                value={[draft.experience_level]}
                onValueChange={(next) => {
                  const chosen = next[0] as ExperienceLevelValue | undefined
                  if (!chosen) return
                  onMutateDraft((cur) => ({ ...cur, experience_level: chosen }))
                }}
              >
                {EXPERIENCE_LEVEL_OPTIONS.map((opt) => (
                  <ToggleGroupItem key={opt.value} value={opt.value}>
                    {opt.label}
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
            </Field>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-[160px_1fr]">
              <Field>
                <FieldLabel htmlFor="max-years-input">Tope de años pedidos</FieldLabel>
                <Input
                  id="max-years-input"
                  type="number"
                  min={0}
                  max={30}
                  step={1}
                  placeholder="Sin tope"
                  value={scoring.max_years_experience ?? ""}
                  onChange={(event) => {
                    const raw = event.target.value.trim()
                    if (raw === "") {
                      onMutateDraft((cur) => ({
                        ...cur,
                        lexical_scoring: { ...cur.lexical_scoring, max_years_experience: null },
                      }))
                      return
                    }
                    const parsed = Number.parseInt(raw, 10)
                    if (!Number.isFinite(parsed) || parsed < 0 || parsed > 30) return
                    onMutateDraft((cur) => ({
                      ...cur,
                      lexical_scoring: { ...cur.lexical_scoring, max_years_experience: parsed },
                    }))
                  }}
                  className="font-mono"
                />
                <FieldDescription>Vacío = sin límite.</FieldDescription>
              </Field>

              <Field>
                <FieldLabel>Si la oferta pide más años</FieldLabel>
                <FieldDescription>
                  Elegí si excluirla directamente o restarle puntos.
                </FieldDescription>
                <ToggleGroup
                  size="sm"
                  variant="outline"
                  spacing={0}
                  aria-label="Acción cuando excede años de experiencia"
                  value={[scoring.experience_years_mode]}
                  onValueChange={(next) => {
                    const mode = next[0]
                    if (mode === "discard" || mode === "penalize") {
                      onMutateDraft((cur) => ({
                        ...cur,
                        lexical_scoring: {
                          ...cur.lexical_scoring,
                          experience_years_mode: mode,
                        },
                      }))
                    }
                  }}
                >
                  <ToggleGroupItem value="discard">Descartar</ToggleGroupItem>
                  <ToggleGroupItem value="penalize">Penalizar</ToggleGroupItem>
                </ToggleGroup>
              </Field>
            </div>

            {scoring.experience_years_mode === "penalize" && (
              <Field className="max-w-xs">
                <FieldLabel htmlFor="exp-penalty-input">Penalización por exceso de años</FieldLabel>
                <Input
                  id="exp-penalty-input"
                  type="number"
                  min={-20}
                  max={0}
                  step={0.5}
                  value={scoring.experience_years_penalty}
                  onChange={(event) => {
                    const val = Number(event.target.value)
                    if (!Number.isFinite(val) || val < -20 || val > 0) return
                    onMutateDraft((cur) => ({
                      ...cur,
                      lexical_scoring: { ...cur.lexical_scoring, experience_years_penalty: val },
                    }))
                  }}
                  className="font-mono"
                />
              </Field>
            )}
          </FieldGroup>

          <FieldGroup className="gap-4 lg:border-l lg:pl-6">
            <Field>
              <FieldLabel htmlFor="ttl-max-days-input">
                Antigüedad máxima de publicación (días)
              </FieldLabel>
              <FieldDescription>
                Se evalúa sobre la fecha real de publicación. Las ofertas guardadas en Kanban nunca
                se borran.
              </FieldDescription>
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  id="ttl-max-days-input"
                  type="number"
                  min={1}
                  max={365}
                  step={1}
                  value={scoring.max_active_days}
                  onChange={(event) => {
                    const val = Number.parseInt(event.target.value, 10)
                    if (!Number.isFinite(val) || val < 1 || val > 365) return
                    onMutateDraft((cur) => ({
                      ...cur,
                      lexical_scoring: { ...cur.lexical_scoring, max_active_days: val },
                    }))
                  }}
                  className="w-24 font-mono"
                />
                <ToggleGroup
                  size="sm"
                  variant="outline"
                  spacing={0}
                  aria-label="Presets de antigüedad en días"
                  value={MAX_ACTIVE_DAYS_PRESETS.includes(currentDaysStr) ? [currentDaysStr] : []}
                  onValueChange={(next) => {
                    const chosen = next[0]
                    if (!chosen) return
                    const parsed = Number.parseInt(chosen, 10)
                    if (!Number.isFinite(parsed)) return
                    onMutateDraft((cur) => ({
                      ...cur,
                      lexical_scoring: { ...cur.lexical_scoring, max_active_days: parsed },
                    }))
                  }}
                >
                  {MAX_ACTIVE_DAYS_PRESETS.map((preset) => (
                    <ToggleGroupItem key={preset} value={preset}>
                      {preset}d
                    </ToggleGroupItem>
                  ))}
                </ToggleGroup>
              </div>
            </Field>

            <Field orientation="horizontal" className="justify-between rounded-lg border p-3">
              <FieldContent>
                <FieldLabel htmlFor="enforce-ttl-switch">
                  Descartar vencidas automáticamente
                </FieldLabel>
                <FieldDescription>
                  Excluye ofertas publicadas hace más de {scoring.max_active_days} días al buscar o
                  recalcular.
                </FieldDescription>
              </FieldContent>
              <Switch
                id="enforce-ttl-switch"
                checked={scoring.enforce_max_active_days}
                onCheckedChange={(checked) =>
                  onMutateDraft((cur) => ({
                    ...cur,
                    lexical_scoring: {
                      ...cur.lexical_scoring,
                      enforce_max_active_days: checked,
                    },
                  }))
                }
              />
            </Field>
          </FieldGroup>
        </div>

        {availableIngestors.length > 0 && (
          <>
            <Separator />
            <FieldSet className="gap-2">
              <FieldLegend variant="label" className="mb-0">
                Aplicar filtro de experiencia por portal
              </FieldLegend>
              <FieldDescription>
                Podés desactivar el chequeo de años de experiencia en portales con avisos breves o
                sin descripción completa.
              </FieldDescription>
              <div className="grid grid-cols-1 gap-2 pt-1 sm:grid-cols-2 lg:grid-cols-4">
                {availableIngestors.map((portalId) => {
                  const active = scoring.apply_experience_filter_by_source[portalId] ?? true
                  return (
                    <Field
                      key={portalId}
                      orientation="horizontal"
                      className="justify-between rounded-lg border px-3 py-2"
                    >
                      <FieldLabel
                        htmlFor={`exp-source-${portalId}`}
                        className="font-mono text-xs"
                      >
                        {portalId}
                      </FieldLabel>
                      <Switch
                        id={`exp-source-${portalId}`}
                        checked={active}
                        onCheckedChange={(checked) =>
                          onMutateDraft((cur) => ({
                            ...cur,
                            lexical_scoring: {
                              ...cur.lexical_scoring,
                              apply_experience_filter_by_source: {
                                ...cur.lexical_scoring.apply_experience_filter_by_source,
                                [portalId]: checked,
                              },
                            },
                          }))
                        }
                      />
                    </Field>
                  )
                })}
              </div>
            </FieldSet>
          </>
        )}
      </CardContent>
    </Card>
  )
}
