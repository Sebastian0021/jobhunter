import * as React from "react"
import { cn } from "cn"
import {
  CheckIcon,
  GlobeIcon,
  InfoIcon,
  MapPinIcon,
  PlusIcon,
  RefreshCwIcon,
  SaveIcon,
  SlidersHorizontalIcon,
  Trash2Icon,
} from "lucide-react"

import {
  type ChipInterceptResult,
  ChipListEditor,
  normalizeChipToken,
} from "@/components/dashboard/chip-list-editor"
import { TrackColorDot } from "@/components/dashboard/offer-badges"
import {
  ExperienceAndTtlCard,
  type SaveRecalcSummary,
  type ScoringDraft,
  ScoringFormulaCard,
  UserAndTrackSettingsCard,
} from "@/components/dashboard/scoring-settings-cards"
import {
  TrackConditionsCard,
  TrackCvSettingsCard,
} from "@/components/dashboard/track-profile-settings-cards"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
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
  Field,
  FieldDescription,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSeparator,
  FieldSet,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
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
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { toast } from "@/components/ui/toast"
import {
  type LocationPresetView,
  type MasterFacts,
  type TrackScoringConfigView,
  type TrackScoringUpdateRequest,
  type TrackSummary,
  type UserSummary,
  fetchUserTrackScoring,
  updateUserTrackScoring,
} from "@/lib/api"
import { formatSignedWeight, weightBadgeVariant } from "@/lib/format"

interface KeywordScoringEditorProps {
  user: UserSummary
  activeTrack: TrackSummary | null
  masterFacts: MasterFacts | null
  masterFactsLoading: boolean
  onSaved: () => Promise<void>
  onUserUpdated: (updated: UserSummary) => void
}

const WEIGHT_PRESETS = [
  { label: "Crítica +8", value: "8" },
  { label: "Alta +5", value: "5" },
  { label: "Media +3", value: "3" },
  { label: "Plus +1", value: "1" },
  { label: "Penalizar -3", value: "-3" },
]

const PORTAL_PREVIEW_LABELS: Record<string, string> = {
  computrabajo: "Computrabajo",
  indeed_cffi: "Indeed",
  linkedin_guest: "LinkedIn",
}

const PORTAL_PREVIEW_ORDER = ["computrabajo", "indeed_cffi", "linkedin_guest"]

const NON_GEOGRAPHIC_LOCATION_TOKENS = new Set([
  "hibrido",
  "hybrid",
  "presencial",
  "onsite",
  "on-site",
  "in-person",
  "semi-presencial",
  "semipresencial",
  "full-time",
  "part-time",
])

const COMPOSITE_LOCATION_ALIASES: Record<string, string[]> = {
  "buenos-aires-amba": ["caba", "gba"],
  "buenos aires": ["caba", "gba"],
  "buenos aires (caba + gba)": ["caba", "gba"],
  amba: ["caba", "gba"],
  "solo caba (capital federal)": ["caba"],
  "solo gba (gran buenos aires)": ["gba"],
}

function resolveSmartLocationPresetIds(
  raw: string,
  presets: LocationPresetView[]
): string[] {
  const normalized = normalizeChipToken(raw)
  if (!normalized) return []

  const availableIds = new Set(presets.map((preset) => preset.id))
  const aliasIds = COMPOSITE_LOCATION_ALIASES[normalized]
  if (aliasIds) {
    const validAliasIds = aliasIds.filter((id) => availableIds.has(id))
    if (validAliasIds.length > 0) return validAliasIds
  }

  for (const preset of presets) {
    if (
      normalized === normalizeChipToken(preset.id) ||
      normalized === normalizeChipToken(preset.label)
    ) {
      return [preset.id]
    }
  }

  for (const preset of presets) {
    if ((preset.synonyms ?? []).some((syn) => normalizeChipToken(syn) === normalized)) {
      return [preset.id]
    }
  }

  return []
}

function formatPortalPreview(
  preview: Record<string, string[]>
): Array<{ portalKey: string; portalLabel: string; summary: string }> {
  const keys = [
    ...PORTAL_PREVIEW_ORDER.filter((key) => key in preview),
    ...Object.keys(preview).filter((key) => !PORTAL_PREVIEW_ORDER.includes(key)),
  ]
  return keys.map((portalKey) => {
    const rawValues = preview[portalKey] ?? []
    const cleaned = rawValues.map((item) => item.trim()).filter((item) => item.length > 0)
    const summary = cleaned.length === 0 ? "Sin filtro de zona" : cleaned.join(", ")
    return {
      portalKey,
      portalLabel: PORTAL_PREVIEW_LABELS[portalKey] ?? portalKey,
      summary,
    }
  })
}

function mergeTrackLocations(presetIds: string[], manualLocations: string[]): string[] {
  const merged: string[] = []
  const seen = new Set<string>()
  for (const raw of [...presetIds, ...manualLocations]) {
    const trimmed = raw.trim()
    if (!trimmed) continue
    const key = normalizeChipToken(trimmed)
    if (!key || seen.has(key)) continue
    seen.add(key)
    merged.push(trimmed)
  }
  return merged
}

function toDraft(config: TrackScoringConfigView): ScoringDraft {
  const scoring = config.lexical_scoring
  const cv = config.cv_settings
  const salary = config.salary_expectation
  const answers = config.form_answers
  return {
    display_name: config.display_name,
    color: config.color ?? null,
    purpose: config.purpose ?? "",
    enabled: config.enabled,
    is_default: config.is_default,
    cv_enabled: config.cv_enabled ?? null,
    experience_level: config.experience_level ?? "any",
    work_modes: [...(config.work_modes ?? [])],
    salary_expectation: {
      min: salary?.min ?? null,
      max: salary?.max ?? null,
      currency: salary?.currency ?? "",
      period: salary?.period ?? "monthly",
    },
    availability: config.availability ?? "",
    form_answers: {
      introduction: answers?.introduction ?? "",
      salary_note: answers?.salary_note ?? "",
      availability_note: answers?.availability_note ?? "",
    },
    cv_settings: {
      theme: cv?.theme ?? "classic",
      max_pages: cv?.max_pages ?? 1,
      locale: cv?.locale ?? "",
      default_language: cv?.default_language ?? "es",
      underline_links: cv?.underline_links ?? true,
      evidence_tags: [...(cv?.evidence_tags ?? [])],
      excluded_evidence_ids: [...(cv?.excluded_evidence_ids ?? [])],
    },
    ingestors: [...(config.ingestors ?? [])],
    search_queries: [...(config.search_queries ?? [])],
    target_roles: [...(config.target_roles ?? [])],
    required_keywords: [...(config.required_keywords ?? [])],
    preferred_keywords: [...(config.preferred_keywords ?? [])],
    dealbreakers: [...(config.dealbreakers ?? [])],
    locations: [...(config.locations ?? [])],
    lexical_scoring: {
      keyword_weights: { ...(scoring?.keyword_weights ?? {}) },
      default_preferred_weight: scoring?.default_preferred_weight ?? 3,
      default_role_weight: scoring?.default_role_weight ?? 5,
      remote_keywords: [...(scoring?.remote_keywords ?? [])],
      source_bonuses: { ...(scoring?.source_bonuses ?? {}) },
      min_score: scoring?.min_score ?? 0,
      enforce_locations: scoring?.enforce_locations ?? false,
      required_keywords_mode: scoring?.required_keywords_mode ?? "all",
      max_active_days: scoring?.max_active_days ?? 14,
      enforce_max_active_days: scoring?.enforce_max_active_days ?? false,
      max_freshness_score: scoring?.max_freshness_score ?? 5,
      max_years_experience: scoring?.max_years_experience ?? null,
      experience_years_mode: scoring?.experience_years_mode ?? "discard",
      experience_years_penalty: scoring?.experience_years_penalty ?? -5,
      apply_experience_filter_by_source: {
        ...(scoring?.apply_experience_filter_by_source ?? {}),
      },
    },
  }
}

export function KeywordScoringEditor({
  user,
  activeTrack,
  masterFacts,
  masterFactsLoading,
  onSaved,
  onUserUpdated,
}: KeywordScoringEditorProps) {
  const userId = user.user_id
  const [loadedTrackKey, setLoadedTrackKey] = React.useState<string | null>(null)
  const [draft, setDraft] = React.useState<ScoringDraft | null>(null)
  const [availableIngestors, setAvailableIngestors] = React.useState<string[]>([])
  const [locationPresets, setLocationPresets] = React.useState<LocationPresetView[]>([])
  const [loading, setLoading] = React.useState(false)
  const [saving, setSaving] = React.useState(false)
  const [dirty, setDirty] = React.useState(false)
  const [loadError, setLoadError] = React.useState<string | null>(null)
  const [saveError, setSaveError] = React.useState<string | null>(null)
  const [lastSaveState, setLastSaveState] = React.useState<{
    key: string
    summary: SaveRecalcSummary
  } | null>(null)

  const [newTerm, setNewTerm] = React.useState("")
  const [newWeight, setNewWeight] = React.useState("5")
  const [termError, setTermError] = React.useState<string | null>(null)

  const trackId = activeTrack?.track_id ?? null
  const currentKey = trackId ? `${userId}:${trackId}` : null

  const reloadScoring = React.useCallback(async (uid: string, id: string) => {
    setLoading(true)
    setLoadError(null)
    setSaveError(null)
    try {
      const config = await fetchUserTrackScoring(uid, id)
      setDraft(toDraft(config))
      setAvailableIngestors(config.available_ingestors ?? [])
      setLocationPresets(config.location_presets ?? [])
      setLoadedTrackKey(`${uid}:${id}`)
      setDirty(false)
    } catch (err) {
      setLoadError(
        err instanceof Error ? err.message : "No se pudo cargar la configuración de filtros."
      )
      setDraft(null)
    } finally {
      setLoading(false)
    }
  }, [])

  React.useEffect(() => {
    if (!trackId) return
    let cancelled = false
    fetchUserTrackScoring(userId, trackId)
      .then((config) => {
        if (cancelled) return
        setDraft(toDraft(config))
        setAvailableIngestors(config.available_ingestors ?? [])
        setLocationPresets(config.location_presets ?? [])
        setLoadedTrackKey(`${userId}:${trackId}`)
        setLoadError(null)
        setSaveError(null)
        setDirty(false)
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setLoadError(
          err instanceof Error ? err.message : "No se pudo cargar la configuración de filtros."
        )
        setDraft(null)
        setLoadedTrackKey(`${userId}:${trackId}`)
      })
    return () => {
      cancelled = true
    }
  }, [trackId, userId])

  if (!activeTrack) {
    return (
      <Card>
        <CardContent className="py-12">
          <Empty>
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <SlidersHorizontalIcon />
              </EmptyMedia>
              <EmptyTitle>Seleccioná un perfil para editar filtros y pesos</EmptyTitle>
              <EmptyDescription>
                Elegí un perfil activo en la barra superior para ajustar sus portales, experiencia,
                antigüedad, palabras clave y reglas de ubicación.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        </CardContent>
      </Card>
    )
  }

  if (loading || (`${userId}:${trackId}` !== loadedTrackKey && !loadError)) {
    return (
      <Card>
        <CardHeader>
          <Skeleton className="h-6 w-56" />
          <Skeleton className="h-4 w-80" />
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-48 w-full" />
        </CardContent>
      </Card>
    )
  }

  if (loadError || !draft) {
    return (
      <Alert variant="destructive">
        <AlertTitle>No se pudo cargar la configuración del perfil</AlertTitle>
        <AlertDescription>{loadError ?? "Configuración no disponible."}</AlertDescription>
      </Alert>
    )
  }

  const weightEntries = Object.entries(draft.lexical_scoring.keyword_weights).sort(
    ([termA, weightA], [termB, weightB]) => {
      const diff = Math.abs(weightB) - Math.abs(weightA)
      return diff !== 0 ? diff : termA.localeCompare(termB)
    }
  )

  const presetIdByLower = new Map(
    locationPresets.map((preset) => [preset.id.toLowerCase(), preset.id])
  )
  const presetLabelById = new Map(
    locationPresets.map((preset) => [preset.id, preset.label])
  )
  const activePresetIds = new Set<string>()
  const manualLocations: string[] = []
  for (const rawLocation of draft.locations) {
    const matchedPresetId = presetIdByLower.get(rawLocation.trim().toLowerCase())
    if (matchedPresetId) {
      activePresetIds.add(matchedPresetId)
    } else {
      manualLocations.push(rawLocation)
    }
  }
  const bothCabaAndGbaActive = activePresetIds.has("caba") && activePresetIds.has("gba")

  const handleToggleLocationPreset = (presetId: string) => {
    const nextPresetIds = locationPresets
      .map((preset) => preset.id)
      .filter((id) => (id === presetId ? !activePresetIds.has(id) : activePresetIds.has(id)))
    mutateDraft((cur) => ({
      ...cur,
      locations: mergeTrackLocations(nextPresetIds, manualLocations),
    }))
  }

  const handleInterceptManualLocation = (trimmedValue: string): ChipInterceptResult => {
    const normalized = normalizeChipToken(trimmedValue)
    if (NON_GEOGRAPHIC_LOCATION_TOKENS.has(normalized)) {
      return {
        handled: true,
        notice: `«${trimmedValue}» es una modalidad de trabajo, no una ubicación. Configurala en «Modalidad de trabajo».`,
        clearInput: false,
      }
    }

    const matchedIds = resolveSmartLocationPresetIds(trimmedValue, locationPresets)
    if (matchedIds.length === 0) {
      return { handled: false }
    }

    const newlyActivated = matchedIds.filter((id) => !activePresetIds.has(id))
    if (newlyActivated.length === 0) {
      const coveredLabels = matchedIds
        .map((id) => `«${presetLabelById.get(id) ?? id}»`)
        .join(" y ")
      const zonePhrase =
        matchedIds.length === 1
          ? `la zona inteligente ${coveredLabels}`
          : `las zonas inteligentes ${coveredLabels}`
      return {
        handled: true,
        notice: `«${trimmedValue}» ya está cubierta por ${zonePhrase}. No hace falta agregarla manualmente.`,
        clearInput: false,
      }
    }

    const nextPresetSet = new Set([...activePresetIds, ...matchedIds])
    const orderedPresetIds = locationPresets
      .map((preset) => preset.id)
      .filter((id) => nextPresetSet.has(id))
    mutateDraft((cur) => ({
      ...cur,
      locations: mergeTrackLocations(orderedPresetIds, manualLocations),
    }))

    const activatedLabels = newlyActivated
      .map((id) => `«${presetLabelById.get(id) ?? id}»`)
      .join(" y ")
    const activatedPhrase =
      newlyActivated.length === 1
        ? `Se activó automáticamente la zona inteligente ${activatedLabels}`
        : `Se activaron automáticamente las zonas inteligentes ${activatedLabels}`
    return {
      handled: true,
      notice: `${activatedPhrase} en lugar de agregar «${trimmedValue}» como ubicación manual.`,
      clearInput: true,
    }
  }

  const handleChangeManualLocations = (nextManuals: string[]) => {
    const nextPresetSet = new Set(activePresetIds)
    const cleanManuals: string[] = []
    for (const item of nextManuals) {
      const matchedIds = resolveSmartLocationPresetIds(item, locationPresets)
      if (matchedIds.length > 0) {
        for (const id of matchedIds) nextPresetSet.add(id)
      } else {
        cleanManuals.push(item)
      }
    }
    const orderedPresetIds = locationPresets
      .map((preset) => preset.id)
      .filter((id) => nextPresetSet.has(id))
    mutateDraft((cur) => ({
      ...cur,
      locations: mergeTrackLocations(orderedPresetIds, cleanManuals),
    }))
  }

  const mutateDraft = (updater: (current: ScoringDraft) => ScoringDraft) => {
    setDraft((current) => (current ? updater(current) : current))
    setDirty(true)
    setSaveError(null)
  }

  const validateWeight = (raw: string): number | null => {
    const parsed = Number(raw)
    if (!Number.isFinite(parsed) || parsed === 0 || parsed < -20 || parsed > 20) {
      return null
    }
    return Math.round(parsed * 10) / 10
  }

  const handleAddWeight = () => {
    const term = newTerm.trim()
    if (!term) {
      setTermError("Escribí una palabra o frase.")
      return
    }
    const weight = validateWeight(newWeight)
    if (weight === null) {
      setTermError("El peso debe estar entre -20 y 20, y no puede ser 0.")
      return
    }
    setTermError(null)
    mutateDraft((current) => ({
      ...current,
      lexical_scoring: {
        ...current.lexical_scoring,
        keyword_weights: {
          ...current.lexical_scoring.keyword_weights,
          [term]: weight,
        },
      },
    }))
    setNewTerm("")
  }

  const handleUpdateWeight = (term: string, raw: string) => {
    const weight = validateWeight(raw)
    if (weight === null) return
    mutateDraft((current) => ({
      ...current,
      lexical_scoring: {
        ...current.lexical_scoring,
        keyword_weights: {
          ...current.lexical_scoring.keyword_weights,
          [term]: weight,
        },
      },
    }))
  }

  const handleRemoveWeight = (term: string) => {
    mutateDraft((current) => {
      const next = { ...current.lexical_scoring.keyword_weights }
      delete next[term]
      return {
        ...current,
        lexical_scoring: {
          ...current.lexical_scoring,
          keyword_weights: next,
        },
      }
    })
  }

  const handleSave = async () => {
    if (!trackId) return
    const cleanDisplayName = draft.display_name.trim()
    if (!cleanDisplayName) {
      const msg = "El nombre visible del perfil no puede estar vacío."
      setSaveError(msg)
      toast.add({ title: "Revisá los datos del perfil", description: msg, type: "error" })
      return
    }
    const { min: salMin, max: salMax } = draft.salary_expectation
    if (salMin !== null && salMax !== null && salMin > salMax) {
      const msg = "El salario mínimo no puede ser mayor que el salario máximo."
      setSaveError(msg)
      toast.add({ title: "Revisá la expectativa salarial", description: msg, type: "error" })
      return
    }
    setSaving(true)
    setSaveError(null)
    try {
      const payload: TrackScoringUpdateRequest = {
        ...draft,
        display_name: cleanDisplayName,
        purpose: draft.purpose.trim(),
        availability: draft.availability.trim(),
        cv_settings: {
          ...draft.cv_settings,
          excluded_evidence_ids: Array.from(
            new Set(
              draft.cv_settings.excluded_evidence_ids
                .map((id) => id.trim())
                .filter(Boolean)
            )
          ),
        },
        salary_expectation: {
          ...draft.salary_expectation,
          currency: draft.salary_expectation.currency.trim().toUpperCase(),
        },
        form_answers: {
          introduction: draft.form_answers.introduction.trim(),
          salary_note: draft.form_answers.salary_note.trim(),
          availability_note: draft.form_answers.availability_note.trim(),
        },
      }
      const result = await updateUserTrackScoring(userId, trackId, payload)
      setDraft(toDraft(result.config))
      setAvailableIngestors(result.config.available_ingestors ?? [])
      setLocationPresets(result.config.location_presets ?? [])
      setDirty(false)
      setLastSaveState({
        key: `${userId}:${trackId}`,
        summary: {
          recalculated_matches: result.recalculated_matches,
          passed_matches: result.passed_matches,
        },
      })
      toast.add({
        title: `Filtros guardados (${result.recalculated_matches} ofertas recalculadas)`,
        description: `${result.passed_matches} ofertas pasan ahora tus filtros activos.`,
        type: "success",
      })
      await onSaved()
    } catch (err) {
      const msg = err instanceof Error ? err.message : "No se pudieron guardar los cambios."
      setSaveError(msg)
      toast.add({ title: "Error al guardar", description: msg, type: "error" })
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="flex items-center gap-2 font-heading text-lg font-semibold text-foreground">
            <TrackColorDot
              trackId={activeTrack.track_id}
              color={draft.color}
              className="size-2.5"
            />
            Filtros y Pesos — {activeTrack.display_name}
          </h2>
          <Badge variant={dirty ? "default" : "secondary"} className="font-mono">
            {dirty ? "Cambios sin guardar" : "Sincronizado"}
          </Badge>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={saving || !dirty}
            onClick={() => void reloadScoring(userId, activeTrack.track_id)}
          >
            <RefreshCwIcon data-icon="inline-start" />
            Descartar cambios
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={saving}
            onClick={() => void handleSave()}
          >
            {saving ? (
              <Spinner data-icon="inline-start" />
            ) : (
              <SaveIcon data-icon="inline-start" />
            )}
            Guardar y recalcular ofertas
          </Button>
        </div>
      </div>

      {saveError && (
        <Alert variant="destructive">
          <AlertTitle>No se pudieron guardar los cambios</AlertTitle>
          <AlertDescription>{saveError}</AlertDescription>
        </Alert>
      )}

      <UserAndTrackSettingsCard
        user={user}
        activeTrack={activeTrack}
        draft={draft}
        availableIngestors={availableIngestors}
        onMutateDraft={mutateDraft}
        onUserUpdated={onUserUpdated}
      />

      {(draft.cv_enabled ?? user.cv_enabled) && (
        <TrackCvSettingsCard
          userId={userId}
          activeTrack={activeTrack}
          draft={draft}
          dirty={dirty}
          masterFacts={masterFacts}
          masterFactsLoading={masterFactsLoading}
          onMutateDraft={mutateDraft}
        />
      )}

      <TrackConditionsCard draft={draft} onMutateDraft={mutateDraft} />

      <ScoringFormulaCard
        draft={draft}
        lastSaveSummary={
          lastSaveState && lastSaveState.key === currentKey ? lastSaveState.summary : null
        }
      />

      <ExperienceAndTtlCard
        userId={userId}
        activeTrack={activeTrack}
        draft={draft}
        availableIngestors={availableIngestors}
        onMutateDraft={mutateDraft}
        onCleanupDone={onSaved}
      />

      <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(0,1.4fr)_minmax(300px,1fr)]">
        <Card>
          <CardHeader className="border-b">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex flex-col gap-1">
                <CardTitle>Palabras clave y pesos</CardTitle>
                <CardDescription>
                  Cada término suma o resta al puntaje léxico ($0) de{" "}
                  <span className="font-medium text-foreground">{activeTrack.display_name}</span>.
                  Las evaluaciones IA previas se conservan intactas.
                </CardDescription>
              </div>
              <Badge variant={dirty ? "default" : "secondary"} className="font-mono">
                {dirty ? "Sin guardar" : `${weightEntries.length} términos`}
              </Badge>
            </div>
          </CardHeader>

          <CardContent className="flex flex-col gap-4">
            <FieldGroup className="gap-3">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_110px_auto] sm:items-end">
                <Field data-invalid={Boolean(termError)}>
                  <FieldLabel htmlFor="kw-term">Término</FieldLabel>
                  <Input
                    id="kw-term"
                    value={newTerm}
                    aria-invalid={Boolean(termError)}
                    onChange={(event) => {
                      setNewTerm(event.target.value)
                      if (termError) setTermError(null)
                    }}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.preventDefault()
                        handleAddWeight()
                      }
                    }}
                    placeholder="ej. python, sql, guardia nocturna"
                  />
                </Field>
                <Field data-invalid={Boolean(termError)}>
                  <FieldLabel htmlFor="kw-weight">Peso</FieldLabel>
                  <Input
                    id="kw-weight"
                    type="number"
                    min={-20}
                    max={20}
                    step={0.5}
                    value={newWeight}
                    aria-invalid={Boolean(termError)}
                    onChange={(event) => {
                      setNewWeight(event.target.value)
                      if (termError) setTermError(null)
                    }}
                    className="font-mono"
                  />
                </Field>
                <Button type="button" variant="secondary" onClick={handleAddWeight}>
                  <PlusIcon data-icon="inline-start" />
                  Agregar
                </Button>
              </div>

              {termError && (
                <p className="text-xs text-destructive" role="alert">
                  {termError}
                </p>
              )}

              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs text-muted-foreground">Presets rápidos:</span>
                <ToggleGroup
                  size="sm"
                  variant="outline"
                  spacing={0}
                  aria-label="Presets de peso"
                  value={[newWeight]}
                  onValueChange={(next) => {
                    if (next[0]) setNewWeight(next[0])
                  }}
                >
                  {WEIGHT_PRESETS.map((preset) => (
                    <ToggleGroupItem key={preset.value} value={preset.value}>
                      {preset.label}
                    </ToggleGroupItem>
                  ))}
                </ToggleGroup>
              </div>
            </FieldGroup>

            {weightEntries.length === 0 ? (
              <Empty className="py-8">
                <EmptyHeader>
                  <EmptyTitle>Sin palabras ponderadas</EmptyTitle>
                  <EmptyDescription>
                    Agregá términos positivos para priorizar ofertas o negativos para bajar su
                    posición sin descartarlas.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Término</TableHead>
                    <TableHead>Impacto</TableHead>
                    <TableHead className="w-28">Peso</TableHead>
                    <TableHead className="w-12 text-right">
                      <span className="sr-only">Quitar</span>
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {weightEntries.map(([term, weight]) => (
                    <TableRow key={term}>
                      <TableCell className="font-medium text-foreground">{term}</TableCell>
                      <TableCell>
                        <Badge variant={weightBadgeVariant(weight)} className="font-mono">
                          {weight < 0 ? "Penalización " : ""}
                          {formatSignedWeight(weight)}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          min={-20}
                          max={20}
                          step={0.5}
                          aria-label={`Peso de ${term}`}
                          value={weight}
                          onChange={(event) => handleUpdateWeight(term, event.target.value)}
                          className="h-8 w-24 font-mono"
                        />
                      </TableCell>
                      <TableCell className="text-right">
                        <Button
                          type="button"
                          size="icon-xs"
                          variant="ghost"
                          aria-label={`Eliminar ${term}`}
                          onClick={() => handleRemoveWeight(term)}
                        >
                          <Trash2Icon />
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>

          <CardFooter className="justify-between gap-2 border-t">
            <Button
              type="button"
              variant="ghost"
              disabled={saving || !dirty}
              onClick={() => void reloadScoring(userId, activeTrack.track_id)}
            >
              <RefreshCwIcon data-icon="inline-start" />
              Descartar cambios
            </Button>
            <Button type="button" disabled={saving} onClick={() => void handleSave()}>
              {saving ? (
                <Spinner data-icon="inline-start" />
              ) : (
                <SaveIcon data-icon="inline-start" />
              )}
              Guardar y recalcular ofertas
            </Button>
          </CardFooter>
        </Card>

        <div className="flex flex-col gap-5">
          <Card>
            <CardHeader className="border-b">
              <CardTitle>Consultas y roles</CardTitle>
              <CardDescription>
                Términos que usan los conectores en cada búsqueda.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <FieldGroup className="gap-4">
                <ChipListEditor
                  id="search-queries-input"
                  label="Consultas de búsqueda"
                  description="Frases enviadas a cada portal habilitado."
                  placeholder="ej. desarrollador backend"
                  values={draft.search_queries}
                  onChange={(next) => mutateDraft((cur) => ({ ...cur, search_queries: next }))}
                />
                <ChipListEditor
                  id="target-roles-input"
                  label="Roles objetivo"
                  description="Puestos que reciben peso de rol si no están en la tabla."
                  placeholder="ej. Backend Engineer"
                  values={draft.target_roles}
                  variant="outline"
                  onChange={(next) => mutateDraft((cur) => ({ ...cur, target_roles: next }))}
                />
              </FieldGroup>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="border-b">
              <CardTitle>Exclusiones, ubicación y umbral</CardTitle>
              <CardDescription>
                Reglas duras del prefiltro para ocultar ofertas fuera de tu objetivo.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <FieldGroup className="gap-4">
                <ChipListEditor
                  id="dealbreakers-input"
                  label="Dealbreakers (descarte inmediato)"
                  description="Cualquier oferta que contenga estos términos queda excluida."
                  placeholder="ej. ad honorem"
                  values={draft.dealbreakers}
                  variant="destructive"
                  onChange={(next) => mutateDraft((cur) => ({ ...cur, dealbreakers: next }))}
                />

                <FieldSeparator />

                {locationPresets.length > 0 && (
                  <FieldSet className="gap-2.5">
                    <FieldLegend variant="label" className="mb-0">
                      Zonas inteligentes
                    </FieldLegend>
                    <FieldDescription>
                      Cada zona traduce el filtro exacto para cada portal y suma sinónimos al
                      prefiltro léxico.
                    </FieldDescription>
                    <div className="flex flex-col gap-2">
                      {locationPresets.map((preset) => {
                        const active = activePresetIds.has(preset.id)
                        const previewEntries = formatPortalPreview(preset.portal_preview ?? {})
                        return (
                          <button
                            key={preset.id}
                            type="button"
                            aria-pressed={active}
                            onClick={() => handleToggleLocationPreset(preset.id)}
                            className={cn(
                              "flex w-full cursor-pointer flex-col gap-1.5 rounded-lg border px-3 py-2.5 text-left transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
                              active
                                ? "border-primary bg-primary/8 text-foreground shadow-xs"
                                : "border-border bg-background text-foreground hover:bg-muted/60"
                            )}
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="flex min-w-0 items-center gap-1.5">
                                {preset.is_remote ? (
                                  <GlobeIcon
                                    className={cn(
                                      "size-3.5 shrink-0",
                                      active ? "text-primary" : "text-muted-foreground"
                                    )}
                                    aria-hidden="true"
                                  />
                                ) : (
                                  <MapPinIcon
                                    className={cn(
                                      "size-3.5 shrink-0",
                                      active ? "text-primary" : "text-muted-foreground"
                                    )}
                                    aria-hidden="true"
                                  />
                                )}
                                <span className="text-sm font-medium leading-snug">
                                  {preset.label}
                                </span>
                              </div>
                              <span
                                className={cn(
                                  "inline-flex size-4 shrink-0 items-center justify-center rounded-full border transition-colors",
                                  active
                                    ? "border-primary bg-primary text-primary-foreground"
                                    : "border-border bg-background text-transparent"
                                )}
                                aria-hidden="true"
                              >
                                <CheckIcon className="size-2.5" />
                              </span>
                            </div>
                            <p className="text-xs leading-relaxed text-muted-foreground">
                              {preset.description}
                            </p>
                            {previewEntries.length > 0 && (
                              <div className="flex flex-wrap gap-1 pt-0.5">
                                {previewEntries.map(({ portalKey, portalLabel, summary }) => (
                                  <Badge
                                    key={portalKey}
                                    variant={active ? "secondary" : "outline"}
                                    className="h-auto max-w-full whitespace-normal py-0.5 text-[11px] font-normal"
                                  >
                                    <span className="font-medium">{portalLabel}:</span>{" "}
                                    <span>{summary}</span>
                                  </Badge>
                                ))}
                              </div>
                            )}
                          </button>
                        )
                      })}
                    </div>
                    {bothCabaAndGbaActive && (
                      <Alert className="bg-muted/40">
                        <InfoIcon aria-hidden="true" />
                        <AlertDescription className="text-xs leading-relaxed">
                          Al combinar CABA y GBA, Indeed consolida ambas zonas en una sola búsqueda
                          «Buenos Aires» sin duplicar consultas.
                        </AlertDescription>
                      </Alert>
                    )}
                  </FieldSet>
                )}

                <ChipListEditor
                  id="locations-input"
                  label="Ubicaciones manuales adicionales"
                  description="Opcional: agregá ciudades, provincias o etiquetas libres aparte de las zonas inteligentes."
                  placeholder="ej. Córdoba, Rosario"
                  values={manualLocations}
                  variant="outline"
                  onInterceptAdd={handleInterceptManualLocation}
                  onChange={handleChangeManualLocations}
                />

                <FieldSeparator />

                <Field>
                  <FieldLabel>Exigir ubicación coincidente</FieldLabel>
                  <FieldDescription>
                    Descarta ofertas presenciales fuera de tus ubicaciones (las remotas pasan).
                  </FieldDescription>
                  <ToggleGroup
                    size="sm"
                    variant="outline"
                    spacing={0}
                    aria-label="Exigir ubicación coincidente"
                    value={[draft.lexical_scoring.enforce_locations ? "strict" : "flexible"]}
                    onValueChange={(next) => {
                      if (!next[0]) return
                      mutateDraft((cur) => ({
                        ...cur,
                        lexical_scoring: {
                          ...cur.lexical_scoring,
                          enforce_locations: next[0] === "strict",
                        },
                      }))
                    }}
                  >
                    <ToggleGroupItem value="flexible">Solo sumar bonus</ToggleGroupItem>
                    <ToggleGroupItem value="strict">Filtrar fuera de zona</ToggleGroupItem>
                  </ToggleGroup>
                </Field>

                <Field>
                  <FieldLabel>Modo de keywords requeridas</FieldLabel>
                  <ToggleGroup
                    size="sm"
                    variant="outline"
                    spacing={0}
                    aria-label="Modo de keywords requeridas"
                    value={[draft.lexical_scoring.required_keywords_mode]}
                    onValueChange={(next) => {
                      const mode = next[0]
                      if (mode === "all" || mode === "any") {
                        mutateDraft((cur) => ({
                          ...cur,
                          lexical_scoring: {
                            ...cur.lexical_scoring,
                            required_keywords_mode: mode,
                          },
                        }))
                      }
                    }}
                  >
                    <ToggleGroupItem value="any">Al menos una</ToggleGroupItem>
                    <ToggleGroupItem value="all">Todas</ToggleGroupItem>
                  </ToggleGroup>
                </Field>

                <div className="grid grid-cols-2 gap-3">
                  <Field>
                    <FieldLabel htmlFor="min-score-input">Puntaje mínimo</FieldLabel>
                    <Input
                      id="min-score-input"
                      type="number"
                      min={0}
                      max={100}
                      step={1}
                      value={draft.lexical_scoring.min_score}
                      onChange={(event) => {
                        const val = Number(event.target.value)
                        if (!Number.isFinite(val) || val < 0 || val > 100) return
                        mutateDraft((cur) => ({
                          ...cur,
                          lexical_scoring: { ...cur.lexical_scoring, min_score: val },
                        }))
                      }}
                      className="font-mono"
                    />
                  </Field>

                  <Field>
                    <FieldLabel htmlFor="max-freshness-input">Bonus frescura máx.</FieldLabel>
                    <Input
                      id="max-freshness-input"
                      type="number"
                      min={0}
                      max={20}
                      step={0.5}
                      value={draft.lexical_scoring.max_freshness_score}
                      onChange={(event) => {
                        const val = Number(event.target.value)
                        if (!Number.isFinite(val) || val < 0 || val > 20) return
                        mutateDraft((cur) => ({
                          ...cur,
                          lexical_scoring: { ...cur.lexical_scoring, max_freshness_score: val },
                        }))
                      }}
                      className="font-mono"
                    />
                  </Field>
                </div>
              </FieldGroup>
            </CardContent>
            {dirty && (
              <CardFooter className="flex flex-wrap items-center justify-between gap-2 border-t">
                <span className="text-xs text-muted-foreground">
                  Tenés cambios sin guardar en este perfil.
                </span>
                <Button type="button" size="sm" disabled={saving} onClick={() => void handleSave()}>
                  {saving ? (
                    <Spinner data-icon="inline-start" />
                  ) : (
                    <SaveIcon data-icon="inline-start" />
                  )}
                  Guardar y recalcular ofertas
                </Button>
              </CardFooter>
            )}
          </Card>
        </div>
      </div>
    </div>
  )
}
