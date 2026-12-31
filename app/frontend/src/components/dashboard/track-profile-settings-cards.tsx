import * as React from "react"
import {
  BriefcaseIcon,
  CheckIcon,
  ExternalLinkIcon,
  EyeIcon,
  FileTextIcon,
  InfoIcon,
  PaletteIcon,
  PlusIcon,
  RotateCcwIcon,
  TagIcon,
  XIcon,
} from "lucide-react"

import type { ScoringDraft } from "@/components/dashboard/scoring-settings-cards"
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
  EmptyTitle,
} from "@/components/ui/empty"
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
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import {
  type CvLanguageOption,
  type MasterFacts,
  type SalaryPeriod,
  type TrackColorKey,
  type TrackSummary,
  type WorkMode,
  getUserTrackCvPreviewUrl,
} from "@/lib/api"
import {
  buildCareerScopeSections,
  collectMasterFactsTags,
  evaluateEntryScope,
} from "@/lib/career-scope"
import {
  CV_LANGUAGE_LABELS,
  SALARY_PERIOD_LABELS,
  TRACK_COLOR_KEYS,
  TRACK_COLOR_STYLES,
  WORK_MODE_LABELS,
  resolveTrackColor,
} from "@/lib/format"
import { cn } from "@/lib/utils"

const RENDERCV_THEMES: Array<{ value: string; label: string }> = [
  { value: "classic", label: "Classic — Clásico ATS" },
  { value: "sb2nov", label: "sb2nov — Minimalista técnico" },
  { value: "moderncv", label: "ModernCV — Moderno con acentos" },
  { value: "engineeringresumes", label: "Engineering Resumes — Compacto ingeniería" },
  { value: "engineeringclassic", label: "Engineering Classic — Clásico ingeniería" },
  { value: "harvard", label: "Harvard — Ejecutivo / académico" },
  { value: "ember", label: "Ember — Editorial cálido" },
  { value: "ink", label: "Ink — Contraste tipográfico" },
  { value: "opal", label: "Opal — Limpio contemporáneo" },
]

const CV_LANGUAGE_OPTIONS: CvLanguageOption[] = ["es", "en", "both"]
const WORK_MODE_OPTIONS: WorkMode[] = ["remote", "hybrid", "onsite"]
const SALARY_PERIOD_OPTIONS: SalaryPeriod[] = ["hourly", "monthly", "yearly"]

interface TrackCvSettingsCardProps {
  userId: string
  activeTrack: TrackSummary
  draft: ScoringDraft
  dirty: boolean
  masterFacts: MasterFacts | null
  masterFactsLoading: boolean
  onMutateDraft: (updater: (current: ScoringDraft) => ScoringDraft) => void
}

export function TrackCvSettingsCard({
  userId,
  activeTrack,
  draft,
  dirty,
  masterFacts,
  masterFactsLoading,
  onMutateDraft,
}: TrackCvSettingsCardProps) {
  const cv = draft.cv_settings
  const [scopeModeState, setScopeModeState] = React.useState<{
    trackId: string
    mode: "all" | "tags"
  } | null>(null)
  const [manualTagInput, setManualTagInput] = React.useState("")

  const scopeMode: "all" | "tags" =
    cv.evidence_tags.length > 0
      ? "tags"
      : scopeModeState?.trackId === activeTrack.track_id
        ? scopeModeState.mode
        : "all"

  const resolvedColor = resolveTrackColor(activeTrack.track_id, draft.color)

  const themeSelectItems = RENDERCV_THEMES.some((item) => item.value === cv.theme)
    ? RENDERCV_THEMES
    : [...RENDERCV_THEMES, { value: cv.theme, label: cv.theme }]

  const availableTags = React.useMemo(() => collectMasterFactsTags(masterFacts), [masterFacts])
  const availableTagKeys = React.useMemo(
    () => new Set(availableTags.map((tag) => tag.key)),
    [availableTags]
  )
  const customTags = React.useMemo(
    () =>
      cv.evidence_tags.filter((tag) => {
        const key = tag.trim().toLowerCase()
        return Boolean(key) && !availableTagKeys.has(key)
      }),
    [availableTagKeys, cv.evidence_tags]
  )

  const scopeSections = React.useMemo(() => buildCareerScopeSections(masterFacts), [masterFacts])

  const scopeConfig = React.useMemo(
    () => ({
      evidenceTags: cv.evidence_tags,
      excludedEvidenceIds: cv.excluded_evidence_ids,
    }),
    [cv.evidence_tags, cv.excluded_evidence_ids]
  )

  const scopeCounts = React.useMemo(() => {
    let total = 0
    let included = 0
    let excludedManual = 0
    let excludedByTags = 0
    for (const section of scopeSections) {
      for (const item of section.items) {
        total += 1
        const status = evaluateEntryScope(
          { evidence_id: item.evidenceId, tags: item.tags },
          scopeConfig
        )
        if (status === "included") included += 1
        else if (status === "excluded_manual") excludedManual += 1
        else excludedByTags += 1
      }
    }
    return { total, included, excludedManual, excludedByTags }
  }, [scopeConfig, scopeSections])

  const updateCvSettings = (patch: Partial<ScoringDraft["cv_settings"]>) => {
    onMutateDraft((cur) => ({
      ...cur,
      cv_settings: { ...cur.cv_settings, ...patch },
    }))
  }

  const handleSelectColor = (colorKey: TrackColorKey) => {
    onMutateDraft((cur) => ({ ...cur, color: colorKey }))
  }

  const handleScopeModeChange = (nextMode: "all" | "tags") => {
    setScopeModeState({ trackId: activeTrack.track_id, mode: nextMode })
    if (nextMode === "all" && cv.evidence_tags.length > 0) {
      updateCvSettings({ evidence_tags: [] })
    }
  }

  const handleToggleTag = (tagLabel: string) => {
    const key = tagLabel.trim().toLowerCase()
    if (!key) return
    const exists = cv.evidence_tags.some((existing) => existing.trim().toLowerCase() === key)
    const next = exists
      ? cv.evidence_tags.filter((existing) => existing.trim().toLowerCase() !== key)
      : [...cv.evidence_tags, tagLabel.trim()]
    setScopeModeState({ trackId: activeTrack.track_id, mode: "tags" })
    updateCvSettings({ evidence_tags: next })
  }

  const handleAddManualTag = () => {
    const trimmed = manualTagInput.trim()
    if (!trimmed) return
    const key = trimmed.toLowerCase()
    if (!cv.evidence_tags.some((existing) => existing.trim().toLowerCase() === key)) {
      setScopeModeState({ trackId: activeTrack.track_id, mode: "tags" })
      updateCvSettings({ evidence_tags: [...cv.evidence_tags, trimmed] })
    }
    setManualTagInput("")
  }

  const handleToggleEvidenceIncluded = (evidenceId: string, include: boolean) => {
    const cleanId = evidenceId.trim()
    if (!cleanId) return
    const current = cv.excluded_evidence_ids
    const next = include
      ? current.filter((id) => id !== cleanId)
      : Array.from(new Set([...current, cleanId]))
    updateCvSettings({ excluded_evidence_ids: next })
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex flex-col gap-1">
            <CardTitle className="flex items-center gap-2">
              <FileTextIcon className="size-4 text-primary" aria-hidden="true" />
              Identidad visual y alcance del CV PDF
            </CardTitle>
            <CardDescription>
              Elegí el color distintivo, diseño de PDF y qué bloques de{" "}
              <span className="font-medium text-foreground">Mi Carrera</span> entran en{" "}
              <span className="font-medium text-foreground">{activeTrack.display_name}</span>.
            </CardDescription>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {cv.default_language === "both" ? (
              <>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  render={
                    <a
                      href={getUserTrackCvPreviewUrl(userId, activeTrack.track_id, "es")}
                      target="_blank"
                      rel="noreferrer"
                    />
                  }
                  nativeButton={false}
                >
                  CV de ejemplo ES ($0)
                  <ExternalLinkIcon data-icon="inline-end" />
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  render={
                    <a
                      href={getUserTrackCvPreviewUrl(userId, activeTrack.track_id, "en")}
                      target="_blank"
                      rel="noreferrer"
                    />
                  }
                  nativeButton={false}
                >
                  CV de ejemplo EN ($0)
                  <ExternalLinkIcon data-icon="inline-end" />
                </Button>
              </>
            ) : (
              <Button
                type="button"
                size="sm"
                variant="outline"
                render={
                  <a
                    href={getUserTrackCvPreviewUrl(
                      userId,
                      activeTrack.track_id,
                      cv.default_language
                    )}
                    target="_blank"
                    rel="noreferrer"
                  />
                }
                nativeButton={false}
              >
                Ver / descargar CV de ejemplo ($0)
                <ExternalLinkIcon data-icon="inline-end" />
              </Button>
            )}
          </div>
        </div>
      </CardHeader>

      <CardContent className="flex flex-col gap-5">
        {dirty && (
          <div className="flex items-center gap-2 rounded-lg border bg-muted/35 px-3 py-2 text-xs text-muted-foreground">
            <InfoIcon className="size-3.5 shrink-0" aria-hidden="true" />
            <span>
              La vista previa gratuita usa la configuración guardada. Tocá “Guardar y recalcular
              ofertas” para reflejar los cambios recientes antes de abrir el PDF de ejemplo.
            </span>
          </div>
        )}

        <FieldSet className="gap-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <FieldLegend variant="label" className="mb-0 flex items-center gap-1.5">
              <PaletteIcon className="size-3.5 text-muted-foreground" aria-hidden="true" />
              Color del perfil
            </FieldLegend>
            <Badge variant="outline" className={cn("gap-1.5", resolvedColor.badgeClass)}>
              <span
                aria-hidden="true"
                className={cn("size-2 rounded-full", resolvedColor.dotClass)}
              />
              {resolvedColor.label}
              {draft.color === null ? " (automático)" : ""}
            </Badge>
          </div>
          <FieldDescription>
            Identifica visualmente este perfil en la barra superior, el Tablero Kanban y Mi Carrera.
          </FieldDescription>
          <div className="flex flex-wrap gap-2 pt-0.5" role="group" aria-label="Color del perfil">
            {TRACK_COLOR_KEYS.map((colorKey) => {
              const style = TRACK_COLOR_STYLES[colorKey]
              const isSelected = resolvedColor.key === colorKey
              return (
                <button
                  key={colorKey}
                  type="button"
                  aria-pressed={isSelected}
                  aria-label={`Color ${style.label}`}
                  onClick={() => handleSelectColor(colorKey)}
                  className={cn(
                    "inline-flex cursor-pointer items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
                    isSelected
                      ? cn(style.badgeClass, style.borderClass, "shadow-2xs")
                      : "border-border bg-background text-foreground hover:bg-muted/60"
                  )}
                >
                  <span
                    aria-hidden="true"
                    className={cn("size-2.5 shrink-0 rounded-full", style.dotClass)}
                  />
                  <span>{style.label}</span>
                  {isSelected && <CheckIcon className="size-3 shrink-0" aria-hidden="true" />}
                </button>
              )
            })}
          </div>
        </FieldSet>

        <Separator />

        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <FieldGroup className="gap-4">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <Field>
                <FieldLabel>Páginas máximas</FieldLabel>
                <FieldDescription>
                  Si excede este límite, se compacta automáticamente.
                </FieldDescription>
                <ToggleGroup
                  size="sm"
                  variant="outline"
                  spacing={0}
                  aria-label="Páginas máximas del CV"
                  value={[String(cv.max_pages)]}
                  onValueChange={(next) => {
                    const chosen = next[0]
                    if (chosen === "1" || chosen === "2") {
                      updateCvSettings({ max_pages: Number.parseInt(chosen, 10) })
                    }
                  }}
                >
                  <ToggleGroupItem value="1">1 página</ToggleGroupItem>
                  <ToggleGroupItem value="2">2 páginas</ToggleGroupItem>
                </ToggleGroup>
              </Field>

              <Field>
                <FieldLabel>Idioma por defecto</FieldLabel>
                <FieldDescription>
                  Selección inicial al preparar un CV en cada oferta.
                </FieldDescription>
                <ToggleGroup
                  size="sm"
                  variant="outline"
                  spacing={0}
                  aria-label="Idioma por defecto del CV"
                  value={[cv.default_language]}
                  onValueChange={(next) => {
                    const chosen = next[0]
                    if (chosen === "es" || chosen === "en" || chosen === "both") {
                      updateCvSettings({ default_language: chosen })
                    }
                  }}
                >
                  {CV_LANGUAGE_OPTIONS.map((lang) => (
                    <ToggleGroupItem key={lang} value={lang}>
                      {CV_LANGUAGE_LABELS[lang]}
                    </ToggleGroupItem>
                  ))}
                </ToggleGroup>
              </Field>
            </div>

            <Field>
              <FieldLabel htmlFor="cv-theme-select">Tema visual (RenderCV)</FieldLabel>
              <FieldDescription>
                Tipografía y grilla aplicadas al compilar el PDF con Typst offline.
              </FieldDescription>
              <Select
                items={themeSelectItems}
                value={cv.theme}
                onValueChange={(value) => {
                  if (value) updateCvSettings({ theme: value })
                }}
              >
                <SelectTrigger id="cv-theme-select" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent alignItemWithTrigger={false}>
                  <SelectGroup>
                    {themeSelectItems.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>

            <Field orientation="horizontal" className="justify-between rounded-lg border p-3">
              <FieldContent>
                <FieldLabel htmlFor="cv-underline-links">Subrayar links</FieldLabel>
                <FieldDescription>
                  Resalta visualmente enlaces de contacto, redes y certificaciones en el PDF.
                </FieldDescription>
              </FieldContent>
              <Switch
                id="cv-underline-links"
                checked={cv.underline_links}
                onCheckedChange={(checked) => updateCvSettings({ underline_links: checked })}
              />
            </Field>
          </FieldGroup>

          <FieldGroup className="gap-4 lg:border-l lg:pl-6">
            <Field>
              <FieldLabel>Alcance de Mi Carrera</FieldLabel>
              <FieldDescription>
                Elegí si este perfil usa toda tu trayectoria o solo los bloques marcados con
                determinadas etiquetas.
              </FieldDescription>
              <ToggleGroup
                size="sm"
                variant="outline"
                spacing={0}
                aria-label="Alcance de Mi Carrera"
                value={[scopeMode]}
                onValueChange={(next) => {
                  const chosen = next[0]
                  if (chosen === "all" || chosen === "tags") {
                    handleScopeModeChange(chosen)
                  }
                }}
              >
                <ToggleGroupItem value="all">Usar toda Mi Carrera</ToggleGroupItem>
                <ToggleGroupItem value="tags">Solo ciertas etiquetas</ToggleGroupItem>
              </ToggleGroup>
            </Field>

            {scopeMode === "all" ? (
              <div className="flex items-start gap-2 rounded-lg border bg-muted/25 px-3 py-2.5 text-xs text-muted-foreground">
                <TagIcon className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
                <span>
                  Todos los bloques de <span className="font-medium text-foreground">Mi Carrera</span>{" "}
                  entran en este perfil salvo los que excluyas manualmente en la lista de abajo.
                </span>
              </div>
            ) : (
              <div className="flex flex-col gap-3 rounded-lg border bg-muted/20 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-medium text-foreground">
                    Etiquetas existentes en Mi Carrera
                  </span>
                  <Badge variant="secondary" className="font-mono">
                    {cv.evidence_tags.length} elegidas
                  </Badge>
                </div>

                {masterFactsLoading ? (
                  <div className="flex flex-wrap gap-1.5">
                    <Skeleton className="h-7 w-20 rounded-md" />
                    <Skeleton className="h-7 w-24 rounded-md" />
                    <Skeleton className="h-7 w-16 rounded-md" />
                  </div>
                ) : availableTags.length > 0 ? (
                  <div className="flex flex-wrap gap-1.5" role="group" aria-label="Etiquetas reales de Mi Carrera">
                    {availableTags.map((tag) => {
                      const active = cv.evidence_tags.some(
                        (selected) => selected.trim().toLowerCase() === tag.key
                      )
                      return (
                        <button
                          key={tag.key}
                          type="button"
                          aria-pressed={active}
                          onClick={() => handleToggleTag(tag.label)}
                          className={cn(
                            "inline-flex cursor-pointer items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
                            active
                              ? "border-primary bg-primary text-primary-foreground"
                              : "border-border bg-background text-foreground hover:bg-muted"
                          )}
                        >
                          {active && <CheckIcon className="size-3 shrink-0" aria-hidden="true" />}
                          <span>{tag.label}</span>
                          <span
                            className={cn(
                              "font-mono text-[11px]",
                              active ? "text-primary-foreground/80" : "text-muted-foreground"
                            )}
                          >
                            {tag.count}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                ) : (
                  <p className="text-xs text-muted-foreground">
                    Todavía no cargaste etiquetas en los bloques de Mi Carrera. Podés sumarlas allá o
                    escribir una abajo.
                  </p>
                )}

                {cv.evidence_tags.length === 0 && (
                  <p className="text-xs text-muted-foreground">
                    Elegí al menos una etiqueta; mientras la lista esté vacía, el perfil seguirá
                    usando toda Mi Carrera.
                  </p>
                )}

                {customTags.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-xs text-muted-foreground">Otras etiquetas:</span>
                    {customTags.map((tag) => (
                      <Badge key={tag} variant="secondary">
                        <span>{tag}</span>
                        <button
                          type="button"
                          aria-label={`Quitar etiqueta ${tag}`}
                          onClick={() => handleToggleTag(tag)}
                          className="inline-flex cursor-pointer items-center justify-center rounded-full opacity-75 hover:opacity-100"
                        >
                          <XIcon />
                        </button>
                      </Badge>
                    ))}
                  </div>
                )}

                <div className="flex gap-2">
                  <Input
                    id="cv-manual-tag-input"
                    aria-label="Agregar etiqueta manual"
                    value={manualTagInput}
                    onChange={(event) => setManualTagInput(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.preventDefault()
                        handleAddManualTag()
                      }
                    }}
                    placeholder="Agregar etiqueta manual (ej. cloud)"
                    className="h-8 text-xs"
                  />
                  <Button type="button" size="sm" variant="outline" onClick={handleAddManualTag}>
                    <PlusIcon data-icon="inline-start" />
                    Sumar
                  </Button>
                </div>
              </div>
            )}
          </FieldGroup>
        </div>

        <Separator />

        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="flex flex-col gap-0.5">
              <h3 className="flex items-center gap-2 text-sm font-medium text-foreground">
                <EyeIcon className="size-4 text-primary" aria-hidden="true" />
                Qué ve este perfil en Mi Carrera
              </h3>
              <p className="text-xs text-muted-foreground">
                Apagá el interruptor de cualquier bloque para excluirlo solo de{" "}
                <span className="font-medium text-foreground">{activeTrack.display_name}</span> sin
                borrarlo de Mi Carrera.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge variant="secondary" className="font-mono">
                {scopeCounts.included} / {scopeCounts.total} incluidos
              </Badge>
              {scopeCounts.excludedManual > 0 && (
                <Badge variant="outline" className="font-mono">
                  {scopeCounts.excludedManual} excluidos
                </Badge>
              )}
              {cv.excluded_evidence_ids.length > 0 && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  onClick={() => updateCvSettings({ excluded_evidence_ids: [] })}
                >
                  <RotateCcwIcon data-icon="inline-start" />
                  Restaurar excluidos
                </Button>
              )}
            </div>
          </div>

          {masterFactsLoading ? (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <Skeleton className="h-28 w-full rounded-lg" />
              <Skeleton className="h-28 w-full rounded-lg" />
            </div>
          ) : scopeSections.length === 0 ? (
            <Empty className="py-6">
              <EmptyHeader>
                <EmptyTitle>Todavía no cargaste bloques en Mi Carrera</EmptyTitle>
                <EmptyDescription>
                  Cuando agregues experiencia, proyectos o skills en la pestaña Mi Carrera, vas a
                  poder elegir exactamente qué ve este perfil desde acá.
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {scopeSections.map((section) => {
                const sectionIncludedCount = section.items.filter(
                  (item) =>
                    evaluateEntryScope(
                      { evidence_id: item.evidenceId, tags: item.tags },
                      scopeConfig
                    ) === "included"
                ).length

                return (
                  <div
                    key={section.key}
                    className="flex flex-col overflow-hidden rounded-lg border bg-muted/15"
                  >
                    <div className="flex items-center justify-between gap-2 border-b bg-muted/30 px-3 py-2">
                      <span className="text-xs font-semibold text-foreground">{section.label}</span>
                      <span className="font-mono text-[11px] text-muted-foreground">
                        {sectionIncludedCount}/{section.items.length}
                      </span>
                    </div>

                    <div className="flex flex-col divide-y">
                      {section.items.map((item) => {
                        const status = evaluateEntryScope(
                          { evidence_id: item.evidenceId, tags: item.tags },
                          scopeConfig
                        )
                        const isIncluded = status === "included"
                        const isTagExcluded = status === "excluded_by_tags"
                        const switchControl = (
                          <Switch
                            id={`scope-switch-${item.evidenceId}`}
                            aria-label={
                              isTagExcluded
                                ? `${item.title} (excluido por etiquetas)`
                                : `Incluir ${item.title} en ${activeTrack.display_name}`
                            }
                            checked={isIncluded}
                            disabled={isTagExcluded}
                            onCheckedChange={(checked) =>
                              handleToggleEvidenceIncluded(item.evidenceId, checked)
                            }
                          />
                        )

                        return (
                          <div
                            key={item.evidenceId}
                            className={cn(
                              "flex items-center justify-between gap-3 px-3 py-2.5 transition-colors",
                              !isIncluded && "bg-muted/25"
                            )}
                          >
                            <div className="flex min-w-0 flex-1 flex-col gap-1">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <label
                                  htmlFor={`scope-switch-${item.evidenceId}`}
                                  className={cn(
                                    "truncate text-xs font-medium",
                                    isIncluded
                                      ? "cursor-pointer text-foreground"
                                      : "text-muted-foreground line-through"
                                  )}
                                >
                                  {item.title}
                                </label>
                                {isTagExcluded && (
                                  <Badge variant="outline" className="h-4 px-1.5 text-[10px]">
                                    Fuera por etiquetas
                                  </Badge>
                                )}
                                {status === "excluded_manual" && (
                                  <Badge variant="secondary" className="h-4 px-1.5 text-[10px]">
                                    Excluido
                                  </Badge>
                                )}
                              </div>

                              <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                                <span className="truncate">{item.subtitle}</span>
                                {item.tags.slice(0, 3).map((tag) => (
                                  <Badge
                                    key={tag}
                                    variant="outline"
                                    className="h-4 px-1.5 text-[10px] font-normal"
                                  >
                                    {tag}
                                  </Badge>
                                ))}
                                {item.tags.length > 3 && (
                                  <span className="font-mono text-[10px]">
                                    +{item.tags.length - 3}
                                  </span>
                                )}
                              </div>
                            </div>

                            <div className="shrink-0">
                              {isTagExcluded ? (
                                <Tooltip>
                                  <TooltipTrigger render={<span className="inline-flex" />}>
                                    {switchControl}
                                  </TooltipTrigger>
                                  <TooltipContent>
                                    Fuera por el filtro de etiquetas de este perfil
                                  </TooltipContent>
                                </Tooltip>
                              ) : (
                                switchControl
                              )}
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  )
}

interface TrackConditionsCardProps {
  draft: ScoringDraft
  onMutateDraft: (updater: (current: ScoringDraft) => ScoringDraft) => void
}

export function TrackConditionsCard({ draft, onMutateDraft }: TrackConditionsCardProps) {
  const salary = draft.salary_expectation
  const answers = draft.form_answers

  const salaryPeriodItems = SALARY_PERIOD_OPTIONS.map((period) => ({
    label: SALARY_PERIOD_LABELS[period],
    value: period,
  }))

  const toggleWorkMode = (mode: WorkMode, checked: boolean) => {
    onMutateDraft((cur) => {
      const next = checked
        ? Array.from(new Set([...cur.work_modes, mode]))
        : cur.work_modes.filter((item) => item !== mode)
      return { ...cur, work_modes: next }
    })
  }

  const updateSalary = (patch: Partial<ScoringDraft["salary_expectation"]>) => {
    onMutateDraft((cur) => ({
      ...cur,
      salary_expectation: { ...cur.salary_expectation, ...patch },
    }))
  }

  const updateAnswers = (patch: Partial<ScoringDraft["form_answers"]>) => {
    onMutateDraft((cur) => ({
      ...cur,
      form_answers: { ...cur.form_answers, ...patch },
    }))
  }

  const parseOptionalSalary = (raw: string): number | null => {
    const trimmed = raw.trim()
    if (trimmed === "") return null
    const parsed = Number.parseInt(trimmed, 10)
    return Number.isFinite(parsed) && parsed >= 0 ? parsed : null
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="flex items-center gap-2">
          <BriefcaseIcon className="size-4 text-primary" aria-hidden="true" />
          Condiciones del Perfil y Respuestas Base
        </CardTitle>
        <CardDescription>
          Modalidades aceptadas, rango salarial, disponibilidad y respuestas reutilizables para
          acelerar cada postulación.
        </CardDescription>
      </CardHeader>

      <CardContent className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <FieldGroup className="gap-4">
          <FieldSet className="gap-2">
            <FieldLegend variant="label" className="mb-0">
              Modalidades aceptadas
            </FieldLegend>
            <FieldDescription>
              Indicá bajo qué esquemas de trabajo te interesa postularte con este perfil.
            </FieldDescription>
            <div className="grid grid-cols-1 gap-2 pt-1 sm:grid-cols-3">
              {WORK_MODE_OPTIONS.map((mode) => {
                const checked = draft.work_modes.includes(mode)
                return (
                  <Field
                    key={mode}
                    orientation="horizontal"
                    className="justify-between rounded-lg border px-3 py-2"
                  >
                    <FieldLabel htmlFor={`work-mode-${mode}`} className="text-xs">
                      {WORK_MODE_LABELS[mode]}
                    </FieldLabel>
                    <Switch
                      id={`work-mode-${mode}`}
                      checked={checked}
                      onCheckedChange={(next) => toggleWorkMode(mode, next)}
                    />
                  </Field>
                )
              })}
            </div>
          </FieldSet>

          <FieldSet className="gap-2">
            <FieldLegend variant="label" className="mb-0">
              Expectativa salarial
            </FieldLegend>
            <FieldDescription>
              Referencia libre en la moneda que uses (se guarda solo en tu YAML local).
            </FieldDescription>
            <div className="grid grid-cols-1 gap-3 pt-1 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="salary-min-input">Mínimo</FieldLabel>
                <Input
                  id="salary-min-input"
                  type="number"
                  min={0}
                  step={100}
                  placeholder="Sin definir"
                  value={salary.min ?? ""}
                  onChange={(event) => updateSalary({ min: parseOptionalSalary(event.target.value) })}
                  className="font-mono"
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="salary-max-input">Máximo</FieldLabel>
                <Input
                  id="salary-max-input"
                  type="number"
                  min={0}
                  step={100}
                  placeholder="Sin definir"
                  value={salary.max ?? ""}
                  onChange={(event) => updateSalary({ max: parseOptionalSalary(event.target.value) })}
                  className="font-mono"
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="salary-currency-input">Moneda</FieldLabel>
                <Input
                  id="salary-currency-input"
                  placeholder="ej. USD, EUR, ARS"
                  value={salary.currency}
                  onChange={(event) => updateSalary({ currency: event.target.value })}
                  className="font-mono uppercase"
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="salary-period-select">Período</FieldLabel>
                <Select
                  items={salaryPeriodItems}
                  value={salary.period}
                  onValueChange={(value) => {
                    if (value === "hourly" || value === "monthly" || value === "yearly") {
                      updateSalary({ period: value })
                    }
                  }}
                >
                  <SelectTrigger id="salary-period-select" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent alignItemWithTrigger={false}>
                    <SelectGroup>
                      {salaryPeriodItems.map((item) => (
                        <SelectItem key={item.value} value={item.value}>
                          {item.label}
                        </SelectItem>
                      ))}
                    </SelectGroup>
                  </SelectContent>
                </Select>
              </Field>
            </div>
          </FieldSet>

          <Field>
            <FieldLabel htmlFor="track-availability-input">Disponibilidad</FieldLabel>
            <FieldDescription>
              Plazo de incorporación o esquema horario disponible.
            </FieldDescription>
            <Input
              id="track-availability-input"
              value={draft.availability}
              onChange={(event) =>
                onMutateDraft((cur) => ({ ...cur, availability: event.target.value }))
              }
              placeholder="ej. Inmediata / 2 semanas de preaviso"
            />
          </Field>
        </FieldGroup>

        <FieldGroup className="gap-4 lg:border-l lg:pl-6">
          <Field>
            <FieldLabel htmlFor="answer-introduction">Presentación breve</FieldLabel>
            <FieldDescription>
              Párrafo base para formularios o mensajes de presentación.
            </FieldDescription>
            <Textarea
              id="answer-introduction"
              rows={3}
              value={answers.introduction}
              onChange={(event) => updateAnswers({ introduction: event.target.value })}
              placeholder="Resumen corto de tu experiencia y qué valor aportás al rol..."
            />
          </Field>

          <Field>
            <FieldLabel htmlFor="answer-salary-note">Nota sobre expectativa salarial</FieldLabel>
            <Textarea
              id="answer-salary-note"
              rows={2}
              value={answers.salary_note}
              onChange={(event) => updateAnswers({ salary_note: event.target.value })}
              placeholder="ej. Flexible según beneficios, modalidad y alcance del rol."
            />
          </Field>

          <Field>
            <FieldLabel htmlFor="answer-availability-note">Nota sobre disponibilidad</FieldLabel>
            <Textarea
              id="answer-availability-note"
              rows={2}
              value={answers.availability_note}
              onChange={(event) => updateAnswers({ availability_note: event.target.value })}
              placeholder="ej. Disponible para entrevistas de lunes a viernes."
            />
          </Field>
        </FieldGroup>
      </CardContent>
    </Card>
  )
}
