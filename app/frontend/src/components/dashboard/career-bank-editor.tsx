import * as React from "react"
import {
  AlertTriangleIcon,
  AwardIcon,
  BookOpenIcon,
  BriefcaseIcon,
  CompassIcon,
  FolderGit2Icon,
  GlobeIcon,
  GraduationCapIcon,
  PlusIcon,
  RotateCcwIcon,
  SaveIcon,
  ShieldAlertIcon,
  SparklesIcon,
  TagIcon,
  Trash2Icon,
  WrenchIcon,
  XIcon,
} from "lucide-react"

import { ContactProfileCard } from "@/components/dashboard/contact-profile-card"
import { TrackColorDot } from "@/components/dashboard/offer-badges"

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
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { toast } from "@/components/ui/toast"
import {
  ApiError,
  type CertificationEntryInput,
  type EducationEntryInput,
  type ExperienceEntryInput,
  type ExperienceHighlightInput,
  type LanguageEntryInput,
  type MasterFacts,
  type MasterFactsUpdateRequest,
  type ProjectEntryInput,
  type SkillGroupInput,
  type SummaryFactInput,
  type TrackSummary,
  type UserSummary,
  fetchUserMasterFacts,
  updateUserMasterFacts,
} from "@/lib/api"
import {
  type CareerScopeEntryRef,
  collectMasterFactsTags,
  countTrackScopeSummary,
  evaluateEntryForTrack,
  getTracksIncludingEntry,
} from "@/lib/career-scope"
import { resolveTrackColor } from "@/lib/format"
import { cn } from "@/lib/utils"

type CareerSectionKey =
  | "all"
  | "summary"
  | "experience"
  | "projects"
  | "education"
  | "certifications"
  | "skills"
  | "languages"

interface CareerBankEditorProps {
  user: UserSummary
  tracks: TrackSummary[]
  onMasterFactsSaved?: (facts: MasterFacts) => void
}

interface CareerDraft {
  schema_version: 1
  summary_facts: SummaryFactInput[]
  experience: ExperienceEntryInput[]
  projects: ProjectEntryInput[]
  education: EducationEntryInput[]
  certifications: CertificationEntryInput[]
  skills: SkillGroupInput[]
  languages: LanguageEntryInput[]
}

const EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/
const PHONE_RE = /(?<!\w)\+\d[\d\s().-]{7,}\d(?!\w)/

function detectClientPii(value: unknown): string | null {
  if (typeof value === "string") {
    if (EMAIL_RE.test(value)) return "email"
    if (PHONE_RE.test(value)) return "teléfono"
    return null
  }
  if (Array.isArray(value)) {
    for (const item of value) {
      const hit = detectClientPii(item)
      if (hit) return hit
    }
    return null
  }
  if (value && typeof value === "object") {
    for (const child of Object.values(value)) {
      const hit = detectClientPii(child)
      if (hit) return hit
    }
  }
  return null
}

function toDraft(facts: MasterFacts): CareerDraft {
  return {
    schema_version: 1,
    summary_facts: (facts.summary_facts ?? []).map((item) => ({
      evidence_id: item.evidence_id,
      statement: item.statement,
      tags: [...(item.tags ?? [])],
    })),
    experience: (facts.experience ?? []).map((exp) => ({
      evidence_id: exp.evidence_id,
      organization: exp.organization,
      role: exp.role,
      start_date: exp.start_date,
      end_date: exp.end_date ?? "present",
      location: exp.location ?? "",
      tags: [...(exp.tags ?? [])],
      highlights: (exp.highlights ?? []).map((hl) => ({
        evidence_id: hl.evidence_id,
        text: hl.text,
        metrics: [...(hl.metrics ?? [])],
      })),
    })),
    projects: (facts.projects ?? []).map((proj) => ({
      evidence_id: proj.evidence_id,
      name: proj.name,
      summary: proj.summary ?? "",
      url: proj.url ?? "",
      tags: [...(proj.tags ?? [])],
      highlights: (proj.highlights ?? []).map((hl) => ({
        evidence_id: hl.evidence_id,
        text: hl.text,
        metrics: [...(hl.metrics ?? [])],
      })),
    })),
    education: (facts.education ?? []).map((edu) => ({
      evidence_id: edu.evidence_id,
      institution: edu.institution,
      degree: edu.degree,
      area: edu.area ?? "",
      start_date: edu.start_date ?? "",
      end_date: edu.end_date ?? "",
      tags: [...(edu.tags ?? [])],
    })),
    certifications: (facts.certifications ?? []).map((cert) => ({
      evidence_id: cert.evidence_id,
      name: cert.name,
      issuer: cert.issuer ?? "",
      date: cert.date ?? "",
      url: cert.url ?? "",
      tags: [...(cert.tags ?? [])],
    })),
    skills: (facts.skills ?? []).map((skill) => ({
      evidence_id: skill.evidence_id,
      category: skill.category,
      items: [...(skill.items ?? [])],
      tags: [...(skill.tags ?? [])],
    })),
    languages: (facts.languages ?? []).map((lang) => ({
      evidence_id: lang.evidence_id,
      language: lang.language,
      proficiency: lang.proficiency ?? "",
    })),
  }
}

const ALL_TAGS_VALUE = "__all__"
const ALL_TRACKS_VALUE = "__all__"

function filterIndexedByTag<T extends { tags?: string[] }>(
  items: T[],
  activeTag: string
): Array<{ item: T; idx: number }> {
  const indexed = items.map((item, idx) => ({ item, idx }))
  if (activeTag === ALL_TAGS_VALUE) return indexed
  return indexed.filter(({ item }) =>
    (item.tags ?? []).some((tag) => tag.trim().toLowerCase() === activeTag)
  )
}

function getBlockScopeClasses(
  entry: CareerScopeEntryRef,
  selectedTrack: TrackSummary | null,
  gapClass: "gap-3" | "gap-4" = "gap-3"
): string {
  if (!selectedTrack) {
    return cn("flex flex-col rounded-lg border p-4 transition-colors", gapClass)
  }
  const status = evaluateEntryForTrack(entry, selectedTrack)
  if (status === "included") {
    const color = resolveTrackColor(selectedTrack.track_id, selectedTrack.color)
    return cn(
      "flex flex-col rounded-lg border bg-card p-4 shadow-2xs transition-colors",
      gapClass,
      color.borderClass
    )
  }
  return cn(
    "flex flex-col rounded-lg border border-dashed bg-muted/25 p-4 opacity-60 transition-colors",
    gapClass
  )
}

function TrackInclusionPills({
  entry,
  tracks,
  selectedTrack,
}: {
  entry: CareerScopeEntryRef
  tracks: TrackSummary[]
  selectedTrack: TrackSummary | null
}) {
  if (tracks.length === 0) return null

  const includedTracks = getTracksIncludingEntry(entry, tracks)
  const selectedStatus = selectedTrack ? evaluateEntryForTrack(entry, selectedTrack) : null
  const tooltipText =
    includedTracks.length > 0
      ? `Incluido en: ${includedTracks.map((t) => t.display_name).join(", ")}`
      : "No incluido en ningún perfil"

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {selectedTrack && selectedStatus === "excluded_manual" && (
        <Badge variant="secondary" className="text-[11px]">
          Excluido manualmente en {selectedTrack.display_name}
        </Badge>
      )}
      {selectedTrack && selectedStatus === "excluded_by_tags" && (
        <Badge variant="outline" className="text-[11px] text-muted-foreground">
          Fuera por etiquetas en {selectedTrack.display_name}
        </Badge>
      )}
      <Tooltip>
        <TooltipTrigger
          render={
            <div
              title={tooltipText}
              className="flex flex-wrap items-center gap-1"
            />
          }
        >
          {includedTracks.length === 0 ? (
            <Badge variant="outline" className="text-[11px] text-muted-foreground">
              Sin perfil
            </Badge>
          ) : (
            includedTracks.map((track) => {
              const style = resolveTrackColor(track.track_id, track.color)
              const isFocused = selectedTrack?.track_id === track.track_id
              return (
                <Badge
                  key={track.track_id}
                  variant="outline"
                  className={cn(
                    "gap-1.5 text-[11px]",
                    style.badgeClass,
                    isFocused && "ring-1 ring-current/40"
                  )}
                >
                  <TrackColorDot trackId={track.track_id} color={track.color} />
                  {track.display_name}
                </Badge>
              )
            })
          )}
        </TooltipTrigger>
        <TooltipContent>{tooltipText}</TooltipContent>
      </Tooltip>
    </div>
  )
}

function FilteredEmptyState({
  tagLabel,
  onClear,
}: {
  tagLabel: string
  onClear: () => void
}) {
  return (
    <Empty>
      <EmptyHeader>
        <EmptyTitle>Sin elementos con la etiqueta &quot;{tagLabel}&quot;</EmptyTitle>
        <EmptyDescription>
          Los demás registros de esta sección siguen intactos y se conservan al guardar.
        </EmptyDescription>
      </EmptyHeader>
      <Button type="button" variant="outline" size="sm" onClick={onClear}>
        Ver todas las etiquetas
      </Button>
    </Empty>
  )
}

function ConfirmRemoveButton({
  label = "Quitar",
  onConfirm,
}: {
  label?: string
  onConfirm: () => void
}) {
  const [confirming, setConfirming] = React.useState(false)

  if (confirming) {
    return (
      <div className="flex items-center gap-1.5">
        <Button
          type="button"
          size="sm"
          variant="destructive"
          onClick={() => {
            setConfirming(false)
            onConfirm()
          }}
        >
          Confirmar
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={() => setConfirming(false)}>
          Cancelar
        </Button>
      </div>
    )
  }

  return (
    <Button type="button" size="sm" variant="ghost" onClick={() => setConfirming(true)}>
      <Trash2Icon data-icon="inline-start" />
      {label}
    </Button>
  )
}

function ChipArrayField({
  id,
  label,
  placeholder,
  values,
  onChange,
  variant = "secondary",
}: {
  id: string
  label: string
  placeholder: string
  values: string[]
  onChange: (next: string[]) => void
  variant?: "secondary" | "outline"
}) {
  const [input, setInput] = React.useState("")

  const addValues = () => {
    const pieces = input
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean)
    if (pieces.length === 0) return
    const next = [...values]
    for (const piece of pieces) {
      if (!next.some((existing) => existing.toLowerCase() === piece.toLowerCase())) {
        next.push(piece)
      }
    }
    onChange(next)
    setInput("")
  }

  return (
    <Field>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <div className="flex gap-2">
        <Input
          id={id}
          value={input}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault()
              addValues()
            }
          }}
          placeholder={placeholder}
        />
        <Button type="button" variant="outline" size="sm" onClick={addValues}>
          <PlusIcon data-icon="inline-start" />
          Sumar
        </Button>
      </div>
      {values.length > 0 && (
        <div className="flex flex-wrap gap-1.5 pt-1">
          {values.map((item) => (
            <Badge key={item} variant={variant}>
              <span>{item}</span>
              <button
                type="button"
                aria-label={`Quitar ${item}`}
                onClick={() => onChange(values.filter((val) => val !== item))}
                className="inline-flex cursor-pointer items-center justify-center rounded-full opacity-75 transition-opacity hover:opacity-100"
              >
                <XIcon />
              </button>
            </Badge>
          ))}
        </div>
      )}
    </Field>
  )
}

function HighlightsEditor({
  idPrefix,
  highlights,
  onChange,
}: {
  idPrefix: string
  highlights: ExperienceHighlightInput[]
  onChange: (next: ExperienceHighlightInput[]) => void
}) {
  const updateHighlight = (index: number, patch: Partial<ExperienceHighlightInput>) => {
    onChange(highlights.map((item, idx) => (idx === index ? { ...item, ...patch } : item)))
  }

  const removeHighlight = (index: number) => {
    onChange(highlights.filter((_, idx) => idx !== index))
  }

  const addHighlight = () => {
    onChange([...highlights, { evidence_id: "", text: "", metrics: [] }])
  }

  return (
    <div className="flex flex-col gap-3 rounded-lg border bg-muted/20 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium">Logros y resultados</span>
          <Badge variant="secondary" className="font-mono">
            {highlights.length}
          </Badge>
        </div>
        <Button type="button" size="sm" variant="outline" onClick={addHighlight}>
          <PlusIcon data-icon="inline-start" />
          Sumar logro
        </Button>
      </div>

      {highlights.length === 0 ? (
        <p className="text-xs text-muted-foreground">
          Sumá logros concretos con métricas (ej. reducciones de tiempo, volumen procesado o impacto
          en el equipo).
        </p>
      ) : (
        <div className="flex flex-col gap-3">
          {highlights.map((hl, idx) => (
            <div
              key={`${idPrefix}-hl-${hl.evidence_id || idx}`}
              className="flex flex-col gap-2 rounded-md border bg-background p-3"
            >
              <div className="flex items-center justify-between gap-2">
                <Badge variant="outline" className="font-mono text-xs">
                  {hl.evidence_id ? hl.evidence_id : "Nuevo logro"}
                </Badge>
                <ConfirmRemoveButton
                  label="Quitar logro"
                  onConfirm={() => removeHighlight(idx)}
                />
              </div>
              <FieldGroup>
                <Field>
                  <FieldLabel htmlFor={`${idPrefix}-hl-text-${idx}`}>Descripción del logro</FieldLabel>
                  <Textarea
                    id={`${idPrefix}-hl-text-${idx}`}
                    rows={2}
                    value={hl.text}
                    onChange={(event) => updateHighlight(idx, { text: event.target.value })}
                    placeholder="Ej. Diseñó el pipeline de sincronización reduciendo tiempos de respuesta en 40%."
                  />
                </Field>
                <ChipArrayField
                  id={`${idPrefix}-hl-metrics-${idx}`}
                  label="Métricas verificables"
                  placeholder="Ej. 40% menos latencia, 10k req/min"
                  values={hl.metrics ?? []}
                  onChange={(metrics) => updateHighlight(idx, { metrics })}
                  variant="outline"
                />
              </FieldGroup>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function EvidenceHeader({
  evidenceId,
  fallbackTitle,
  entry,
  tracks,
  selectedTrack,
  onRemove,
  removeLabel = "Eliminar",
}: {
  evidenceId?: string | null
  fallbackTitle: string
  entry: CareerScopeEntryRef
  tracks: TrackSummary[]
  selectedTrack: TrackSummary | null
  onRemove: () => void
  removeLabel?: string
}) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-semibold">{fallbackTitle}</span>
          <Badge variant="outline" className="font-mono text-xs">
            {evidenceId ? evidenceId : "Sin guardar"}
          </Badge>
        </div>
        <ConfirmRemoveButton label={removeLabel} onConfirm={onRemove} />
      </div>
      <TrackInclusionPills entry={entry} tracks={tracks} selectedTrack={selectedTrack} />
    </div>
  )
}

export function CareerBankEditor({
  user,
  tracks,
  onMasterFactsSaved,
}: CareerBankEditorProps) {
  const [serverFacts, setServerFacts] = React.useState<MasterFacts | null>(null)
  const [draft, setDraft] = React.useState<CareerDraft | null>(null)
  const [loading, setLoading] = React.useState(true)
  const [saving, setSaving] = React.useState(false)
  const [loadError, setLoadError] = React.useState<string | null>(null)
  const [saveError, setSaveError] = React.useState<string | null>(null)
  const [activeSection, setActiveSection] = React.useState<CareerSectionKey>("all")
  const [activeTag, setActiveTag] = React.useState<string>(ALL_TAGS_VALUE)
  const [activeTrackFilter, setActiveTrackFilter] = React.useState<string>(ALL_TRACKS_VALUE)

  React.useEffect(() => {
    let cancelled = false
    setLoading(true)
    setActiveTag(ALL_TAGS_VALUE)
    fetchUserMasterFacts(user.user_id)
      .then((facts) => {
        if (cancelled) return
        setServerFacts(facts)
        setDraft(toDraft(facts))
        setLoadError(null)
        setSaveError(null)
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setLoadError(
          err instanceof Error ? err.message : "No se pudo cargar tu banco de carrera."
        )
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [user.user_id])

  const dirty = React.useMemo(() => {
    if (!serverFacts || !draft) return false
    return JSON.stringify(toDraft(serverFacts)) !== JSON.stringify(draft)
  }, [draft, serverFacts])

  const livePiiHit = React.useMemo(() => (draft ? detectClientPii(draft) : null), [draft])
  const availableTags = React.useMemo(
    () => (draft ? collectMasterFactsTags(draft) : []),
    [draft]
  )
  const effectiveTrackFilter = React.useMemo(() => {
    if (activeTrackFilter === ALL_TRACKS_VALUE) return ALL_TRACKS_VALUE
    return tracks.some((track) => track.track_id === activeTrackFilter)
      ? activeTrackFilter
      : ALL_TRACKS_VALUE
  }, [activeTrackFilter, tracks])
  const selectedTrack = React.useMemo(
    () => tracks.find((track) => track.track_id === effectiveTrackFilter) ?? null,
    [effectiveTrackFilter, tracks]
  )
  const trackSummariesById = React.useMemo(() => {
    if (!draft) return new Map<string, { included: number; total: number }>()
    const map = new Map<string, { included: number; total: number }>()
    for (const track of tracks) {
      map.set(track.track_id, countTrackScopeSummary(draft, track))
    }
    return map
  }, [draft, tracks])
  const selectedTrackSummary = selectedTrack
    ? (trackSummariesById.get(selectedTrack.track_id) ?? null)
    : null
  const effectiveTag = React.useMemo(() => {
    if (activeTag === ALL_TAGS_VALUE) return ALL_TAGS_VALUE
    return availableTags.some((tag) => tag.key === activeTag) ? activeTag : ALL_TAGS_VALUE
  }, [activeTag, availableTags])
  const activeTagLabel = React.useMemo(
    () => availableTags.find((tag) => tag.key === effectiveTag)?.label ?? null,
    [availableTags, effectiveTag]
  )
  const defaultNewTags = React.useMemo(
    () => (activeTagLabel ? [activeTagLabel] : []),
    [activeTagLabel]
  )
  const isTagFiltered = effectiveTag !== ALL_TAGS_VALUE

  const filteredSummary = React.useMemo(
    () => (draft ? filterIndexedByTag(draft.summary_facts, effectiveTag) : []),
    [draft, effectiveTag]
  )
  const filteredExperience = React.useMemo(
    () => (draft ? filterIndexedByTag(draft.experience, effectiveTag) : []),
    [draft, effectiveTag]
  )
  const filteredProjects = React.useMemo(
    () => (draft ? filterIndexedByTag(draft.projects, effectiveTag) : []),
    [draft, effectiveTag]
  )
  const filteredEducation = React.useMemo(
    () => (draft ? filterIndexedByTag(draft.education, effectiveTag) : []),
    [draft, effectiveTag]
  )
  const filteredCertifications = React.useMemo(
    () => (draft ? filterIndexedByTag(draft.certifications, effectiveTag) : []),
    [draft, effectiveTag]
  )
  const filteredSkills = React.useMemo(
    () => (draft ? filterIndexedByTag(draft.skills, effectiveTag) : []),
    [draft, effectiveTag]
  )

  const handleSave = async () => {
    if (!draft) return
    if (livePiiHit) {
      setSaveError(
        `Detectamos un posible ${livePiiHit} en tu banco de carrera. Quitá emails y teléfonos de Mi Carrera: cargalos arriba en la tarjeta de Datos de Contacto y Redes (contact.yaml).`
      )
      return
    }

    setSaving(true)
    setSaveError(null)
    try {
      const payload: MasterFactsUpdateRequest = {
        schema_version: 1,
        summary_facts: draft.summary_facts,
        experience: draft.experience,
        projects: draft.projects,
        education: draft.education,
        certifications: draft.certifications,
        skills: draft.skills,
        languages: draft.languages,
      }
      const saved = await updateUserMasterFacts(user.user_id, payload)
      setServerFacts(saved)
      setDraft(toDraft(saved))
      onMasterFactsSaved?.(saved)
      toast.add({
        title: "Mi Carrera guardada",
        description: "Tus bloques y códigos de evidencia quedaron actualizados en YAML.",
        type: "success",
      })
    } catch (err) {
      if (err instanceof ApiError && err.status === 422) {
        const lower = err.message.toLowerCase()
        if (lower.includes("pii") || lower.includes("email") || lower.includes("phone")) {
          setSaveError(
            "No se pudo guardar porque detectamos un email o teléfono en el texto. Usá la tarjeta superior de Datos de Contacto y Redes (contact.yaml) para proteger tu privacidad."
          )
        } else {
          setSaveError(`Revisá los campos obligatorios antes de guardar: ${err.message}`)
        }
      } else {
        setSaveError(err instanceof Error ? err.message : "Error guardando Mi Carrera.")
      }
    } finally {
      setSaving(false)
    }
  }

  const handleReset = () => {
    if (!serverFacts) return
    setDraft(toDraft(serverFacts))
    setSaveError(null)
  }

  const showSection = (key: Exclude<CareerSectionKey, "all">) =>
    activeSection === "all" || activeSection === key

  const sectionCountLabel = (visible: number, total: number) =>
    isTagFiltered ? `${visible}/${total}` : `${total}`

  if (loading) {
    return (
      <div className="flex flex-col gap-5">
        <ContactProfileCard userId={user.user_id} displayName={user.display_name} />
        <Skeleton className="h-28 w-full rounded-xl" />
        <Skeleton className="h-52 w-full rounded-xl" />
        <Skeleton className="h-52 w-full rounded-xl" />
      </div>
    )
  }

  if (loadError || !draft) {
    return (
      <div className="flex flex-col gap-5">
        <ContactProfileCard userId={user.user_id} displayName={user.display_name} />
        <Alert variant="destructive">
          <AlertTriangleIcon />
          <AlertTitle>No pudimos abrir Mi Carrera</AlertTitle>
          <AlertDescription>{loadError ?? "No hay datos disponibles."}</AlertDescription>
        </Alert>
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-5">
      <ContactProfileCard userId={user.user_id} displayName={user.display_name} />

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="flex flex-col gap-1">
            <CardTitle className="flex flex-wrap items-center gap-2 text-lg">
              <GraduationCapIcon className="text-muted-foreground" />
              Mi Carrera — {user.display_name}
              {dirty && <Badge variant="secondary">Cambios sin guardar</Badge>}
            </CardTitle>
            <CardDescription>
              Tu banco maestro de trayectoria en YAML. Todo lo que agregues o edites acá se guarda
              con códigos de evidencia automáticos y sin depender de la IA.
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {dirty && (
              <Button type="button" variant="outline" size="sm" onClick={handleReset} disabled={saving}>
                <RotateCcwIcon data-icon="inline-start" />
                Descartar
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              onClick={() => void handleSave()}
              disabled={saving || !dirty}
            >
              {saving ? (
                <Spinner data-icon="inline-start" />
              ) : (
                <SaveIcon data-icon="inline-start" />
              )}
              Guardar Mi Carrera
            </Button>
          </div>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <Alert>
            <ShieldAlertIcon />
            <AlertTitle>Privacidad primero: cero email ni teléfono en Mi Carrera</AlertTitle>
            <AlertDescription>
              Este banco se guarda en <code className="font-mono">master_facts.yaml</code>. Los
              datos personales y redes del CV se editan arriba en la tarjeta local (
              <code className="font-mono">contact.yaml</code>) y nunca se envían a la IA.
            </AlertDescription>
          </Alert>

          {(livePiiHit || saveError) && (
            <Alert variant="destructive">
              <AlertTriangleIcon />
              <AlertTitle>
                {livePiiHit
                  ? `Posible ${livePiiHit} detectado en el texto`
                  : "No se pudo guardar Mi Carrera"}
              </AlertTitle>
              <AlertDescription>
                {saveError ??
                  `Quitá cualquier ${livePiiHit} de tus bloques antes de guardar. Cargá tus datos personales arriba en Datos de Contacto y Redes.`}
              </AlertDescription>
            </Alert>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <ToggleGroup
              value={[activeSection]}
              onValueChange={(next) => {
                const picked = next[0] as CareerSectionKey | undefined
                if (picked) setActiveSection(picked)
              }}
              variant="outline"
              size="sm"
              className="flex flex-wrap"
            >
              <ToggleGroupItem value="all">Todas</ToggleGroupItem>
              <ToggleGroupItem value="summary">
                Resúmenes ({sectionCountLabel(filteredSummary.length, draft.summary_facts.length)})
              </ToggleGroupItem>
              <ToggleGroupItem value="experience">
                Experiencia ({sectionCountLabel(filteredExperience.length, draft.experience.length)})
              </ToggleGroupItem>
              <ToggleGroupItem value="projects">
                Proyectos ({sectionCountLabel(filteredProjects.length, draft.projects.length)})
              </ToggleGroupItem>
              <ToggleGroupItem value="education">
                Educación ({sectionCountLabel(filteredEducation.length, draft.education.length)})
              </ToggleGroupItem>
              <ToggleGroupItem value="certifications">
                Certificaciones (
                {sectionCountLabel(filteredCertifications.length, draft.certifications.length)})
              </ToggleGroupItem>
              <ToggleGroupItem value="skills">
                Skills ({sectionCountLabel(filteredSkills.length, draft.skills.length)})
              </ToggleGroupItem>
              <ToggleGroupItem value="languages">
                Idiomas ({draft.languages.length})
              </ToggleGroupItem>
            </ToggleGroup>
          </div>

          {tracks.length > 0 && (
            <div className="flex flex-col gap-2 rounded-lg border bg-muted/20 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <CompassIcon className="size-3.5 text-muted-foreground" aria-hidden="true" />
                  <span className="text-xs font-medium text-foreground">
                    Resaltar por perfil
                  </span>
                  {selectedTrack && selectedTrackSummary && (
                    <Badge
                      variant="outline"
                      className={cn(
                        "gap-1.5",
                        resolveTrackColor(selectedTrack.track_id, selectedTrack.color).badgeClass
                      )}
                    >
                      <TrackColorDot
                        trackId={selectedTrack.track_id}
                        color={selectedTrack.color}
                      />
                      {selectedTrackSummary.included} incluidos ·{" "}
                      {selectedTrackSummary.total - selectedTrackSummary.included} excluidos
                    </Badge>
                  )}
                </div>
                {selectedTrack && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => setActiveTrackFilter(ALL_TRACKS_VALUE)}
                  >
                    Todos los perfiles
                  </Button>
                )}
              </div>
              <ToggleGroup
                value={[effectiveTrackFilter]}
                onValueChange={(next) => {
                  const picked = next[0]
                  if (picked) setActiveTrackFilter(picked)
                }}
                variant="outline"
                size="sm"
                aria-label="Filtrar inclusión por perfil"
                className="flex flex-wrap"
              >
                <ToggleGroupItem value={ALL_TRACKS_VALUE}>Todos los perfiles</ToggleGroupItem>
                {tracks.map((track) => {
                  const summary = trackSummariesById.get(track.track_id)
                  return (
                    <ToggleGroupItem key={track.track_id} value={track.track_id}>
                      <TrackColorDot trackId={track.track_id} color={track.color} />
                      <span>{track.display_name}</span>
                      {summary && (
                        <span className="font-mono text-[11px] text-muted-foreground">
                          {summary.included}/{summary.total}
                        </span>
                      )}
                    </ToggleGroupItem>
                  )
                })}
              </ToggleGroup>
            </div>
          )}

          {availableTags.length > 0 && (
            <div className="flex flex-col gap-2 rounded-lg border bg-muted/20 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <TagIcon className="size-3.5 text-muted-foreground" aria-hidden="true" />
                  <span className="text-xs font-medium text-foreground">
                    Filtrar por etiqueta
                  </span>
                  {activeTagLabel && (
                    <Badge variant="secondary">
                      Mostrando: {activeTagLabel} (el resto se conserva al guardar)
                    </Badge>
                  )}
                </div>
                {isTagFiltered && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => setActiveTag(ALL_TAGS_VALUE)}
                  >
                    Limpiar filtro
                  </Button>
                )}
              </div>
              <ToggleGroup
                value={[effectiveTag]}
                onValueChange={(next) => {
                  const picked = next[0]
                  if (picked) setActiveTag(picked)
                }}
                variant="outline"
                size="sm"
                className="flex flex-wrap"
              >
                <ToggleGroupItem value={ALL_TAGS_VALUE}>Todas</ToggleGroupItem>
                {availableTags.map((tag) => (
                  <ToggleGroupItem key={tag.key} value={tag.key}>
                    {tag.label} ({tag.count})
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
            </div>
          )}
        </CardContent>
      </Card>

      {/* 1. Resúmenes */}
      {showSection("summary") && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div className="flex flex-col gap-1">
              <CardTitle className="flex items-center gap-2">
                <SparklesIcon className="text-muted-foreground" />
                Resúmenes
              </CardTitle>
              <CardDescription>
                Frases breves que sintetizan tu perfil profesional para distintas orientaciones.
              </CardDescription>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() =>
                setDraft((prev) =>
                  prev
                    ? {
                        ...prev,
                        summary_facts: [
                          ...prev.summary_facts,
                          { evidence_id: "", statement: "", tags: [...defaultNewTags] },
                        ],
                      }
                    : prev
                )
              }
            >
              <PlusIcon data-icon="inline-start" />
              Sumar resumen
            </Button>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {draft.summary_facts.length === 0 ? (
              <Empty>
                <EmptyHeader>
                  <EmptyTitle>Sin resúmenes cargados</EmptyTitle>
                  <EmptyDescription>
                    Agregá una o dos síntesis de tu enfoque profesional.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : filteredSummary.length === 0 && activeTagLabel ? (
              <FilteredEmptyState
                tagLabel={activeTagLabel}
                onClear={() => setActiveTag(ALL_TAGS_VALUE)}
              />
            ) : (
              filteredSummary.map(({ item, idx }) => (
                <div
                  key={`summary-${item.evidence_id || idx}`}
                  className={getBlockScopeClasses(item, selectedTrack, "gap-3")}
                >
                  <EvidenceHeader
                    evidenceId={item.evidence_id}
                    fallbackTitle={`Resumen ${idx + 1}`}
                    entry={item}
                    tracks={tracks}
                    selectedTrack={selectedTrack}
                    onRemove={() =>
                      setDraft((prev) =>
                        prev
                          ? {
                              ...prev,
                              summary_facts: prev.summary_facts.filter((_, i) => i !== idx),
                            }
                          : prev
                      )
                    }
                  />
                  <FieldGroup>
                    <Field>
                      <FieldLabel htmlFor={`summary-statement-${idx}`}>Declaración</FieldLabel>
                      <Textarea
                        id={`summary-statement-${idx}`}
                        rows={2}
                        value={item.statement}
                        onChange={(event) =>
                          setDraft((prev) =>
                            prev
                              ? {
                                  ...prev,
                                  summary_facts: prev.summary_facts.map((s, i) =>
                                    i === idx ? { ...s, statement: event.target.value } : s
                                  ),
                                }
                              : prev
                          )
                        }
                        placeholder="Ej. Desarrollador backend especializado en APIs Python y automatización."
                      />
                    </Field>
                    <ChipArrayField
                      id={`summary-tags-${idx}`}
                      label="Etiquetas"
                      placeholder="Ej. backend, liderazgo, diseño"
                      values={item.tags ?? []}
                      onChange={(tags) =>
                        setDraft((prev) =>
                          prev
                            ? {
                                ...prev,
                                summary_facts: prev.summary_facts.map((s, i) =>
                                  i === idx ? { ...s, tags } : s
                                ),
                              }
                            : prev
                        )
                      }
                    />
                  </FieldGroup>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {/* 2. Experiencia laboral */}
      {showSection("experience") && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div className="flex flex-col gap-1">
              <CardTitle className="flex items-center gap-2">
                <BriefcaseIcon className="text-muted-foreground" />
                Experiencia laboral
              </CardTitle>
              <CardDescription>
                Puestos reales con fechas, ubicación, stack y logros medibles.
              </CardDescription>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() =>
                setDraft((prev) =>
                  prev
                    ? {
                        ...prev,
                        experience: [
                          ...prev.experience,
                          {
                            evidence_id: "",
                            organization: "",
                            role: "",
                            start_date: "",
                            end_date: "present",
                            location: "",
                            tags: [...defaultNewTags],
                            highlights: [],
                          },
                        ],
                      }
                    : prev
                )
              }
            >
              <PlusIcon data-icon="inline-start" />
              Sumar experiencia
            </Button>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {draft.experience.length === 0 ? (
              <Empty>
                <EmptyHeader>
                  <EmptyTitle>Sin experiencias laborales todavía</EmptyTitle>
                  <EmptyDescription>
                    Usá "+ Sumar experiencia" para registrar tus trabajos, pasantías o proyectos
                    freelance.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : filteredExperience.length === 0 && activeTagLabel ? (
              <FilteredEmptyState
                tagLabel={activeTagLabel}
                onClear={() => setActiveTag(ALL_TAGS_VALUE)}
              />
            ) : (
              filteredExperience.map(({ item: exp, idx }) => (
                <div
                  key={`exp-${exp.evidence_id || idx}`}
                  className={getBlockScopeClasses(exp, selectedTrack, "gap-4")}
                >
                  <EvidenceHeader
                    evidenceId={exp.evidence_id}
                    fallbackTitle={
                      exp.role || exp.organization
                        ? `${exp.role || "Sin rol"} — ${exp.organization || "Sin organización"}`
                        : `Experiencia ${idx + 1}`
                    }
                    entry={exp}
                    tracks={tracks}
                    selectedTrack={selectedTrack}
                    onRemove={() =>
                      setDraft((prev) =>
                        prev
                          ? {
                              ...prev,
                              experience: prev.experience.filter((_, i) => i !== idx),
                            }
                          : prev
                      )
                    }
                  />
                  <FieldGroup>
                    <div className="grid gap-4 sm:grid-cols-2">
                      <Field>
                        <FieldLabel htmlFor={`exp-org-${idx}`}>Organización / Empresa</FieldLabel>
                        <Input
                          id={`exp-org-${idx}`}
                          value={exp.organization}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    experience: prev.experience.map((item, i) =>
                                      i === idx
                                        ? { ...item, organization: event.target.value }
                                        : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Ej. Estudio Creativo Sur"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`exp-role-${idx}`}>Rol / Puesto</FieldLabel>
                        <Input
                          id={`exp-role-${idx}`}
                          value={exp.role}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    experience: prev.experience.map((item, i) =>
                                      i === idx ? { ...item, role: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Ej. Backend Developer"
                        />
                      </Field>
                    </div>

                    <div className="grid gap-4 sm:grid-cols-3">
                      <Field>
                        <FieldLabel htmlFor={`exp-start-${idx}`}>Desde</FieldLabel>
                        <Input
                          id={`exp-start-${idx}`}
                          value={exp.start_date}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    experience: prev.experience.map((item, i) =>
                                      i === idx
                                        ? { ...item, start_date: event.target.value }
                                        : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="2023-01"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`exp-end-${idx}`}>Hasta</FieldLabel>
                        <Input
                          id={`exp-end-${idx}`}
                          value={exp.end_date ?? ""}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    experience: prev.experience.map((item, i) =>
                                      i === idx ? { ...item, end_date: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="present o 2025-06"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`exp-loc-${idx}`}>Ubicación</FieldLabel>
                        <Input
                          id={`exp-loc-${idx}`}
                          value={exp.location ?? ""}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    experience: prev.experience.map((item, i) =>
                                      i === idx ? { ...item, location: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Remoto / Ciudad"
                        />
                      </Field>
                    </div>

                    <ChipArrayField
                      id={`exp-tags-${idx}`}
                      label="Etiquetas / Tecnologías"
                      placeholder="Ej. python, docker, figma"
                      values={exp.tags ?? []}
                      onChange={(tags) =>
                        setDraft((prev) =>
                          prev
                            ? {
                                ...prev,
                                experience: prev.experience.map((item, i) =>
                                  i === idx ? { ...item, tags } : item
                                ),
                              }
                            : prev
                        )
                      }
                    />
                  </FieldGroup>

                  <HighlightsEditor
                    idPrefix={`exp-${idx}`}
                    highlights={exp.highlights ?? []}
                    onChange={(highlights) =>
                      setDraft((prev) =>
                        prev
                          ? {
                              ...prev,
                              experience: prev.experience.map((item, i) =>
                                i === idx ? { ...item, highlights } : item
                              ),
                            }
                          : prev
                      )
                    }
                  />
                </div>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {/* 3. Proyectos */}
      {showSection("projects") && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div className="flex flex-col gap-1">
              <CardTitle className="flex items-center gap-2">
                <FolderGit2Icon className="text-muted-foreground" />
                Proyectos
              </CardTitle>
              <CardDescription>
                Proyectos propios, portfolios, repositorios o demos relevantes.
              </CardDescription>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() =>
                setDraft((prev) =>
                  prev
                    ? {
                        ...prev,
                        projects: [
                          ...prev.projects,
                          {
                            evidence_id: "",
                            name: "",
                            summary: "",
                            url: "",
                            tags: [...defaultNewTags],
                            highlights: [],
                          },
                        ],
                      }
                    : prev
                )
              }
            >
              <PlusIcon data-icon="inline-start" />
              Sumar proyecto
            </Button>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {draft.projects.length === 0 ? (
              <Empty>
                <EmptyHeader>
                  <EmptyTitle>Sin proyectos cargados</EmptyTitle>
                  <EmptyDescription>
                    Sumá tus proyectos destacados con enlace, stack y logros clave.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : filteredProjects.length === 0 && activeTagLabel ? (
              <FilteredEmptyState
                tagLabel={activeTagLabel}
                onClear={() => setActiveTag(ALL_TAGS_VALUE)}
              />
            ) : (
              filteredProjects.map(({ item: proj, idx }) => (
                <div
                  key={`proj-${proj.evidence_id || idx}`}
                  className={getBlockScopeClasses(proj, selectedTrack, "gap-4")}
                >
                  <EvidenceHeader
                    evidenceId={proj.evidence_id}
                    fallbackTitle={proj.name || `Proyecto ${idx + 1}`}
                    entry={proj}
                    tracks={tracks}
                    selectedTrack={selectedTrack}
                    onRemove={() =>
                      setDraft((prev) =>
                        prev
                          ? {
                              ...prev,
                              projects: prev.projects.filter((_, i) => i !== idx),
                            }
                          : prev
                      )
                    }
                  />
                  <FieldGroup>
                    <div className="grid gap-4 sm:grid-cols-2">
                      <Field>
                        <FieldLabel htmlFor={`proj-name-${idx}`}>Nombre del proyecto</FieldLabel>
                        <Input
                          id={`proj-name-${idx}`}
                          value={proj.name}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    projects: prev.projects.map((item, i) =>
                                      i === idx ? { ...item, name: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Ej. Plataforma de analítica local"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`proj-url-${idx}`}>URL / Demo / Repositorio</FieldLabel>
                        <Input
                          id={`proj-url-${idx}`}
                          value={proj.url ?? ""}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    projects: prev.projects.map((item, i) =>
                                      i === idx ? { ...item, url: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="https://github.com/..."
                        />
                      </Field>
                    </div>
                    <Field>
                      <FieldLabel htmlFor={`proj-summary-${idx}`}>Resumen</FieldLabel>
                      <Textarea
                        id={`proj-summary-${idx}`}
                        rows={2}
                        value={proj.summary ?? ""}
                        onChange={(event) =>
                          setDraft((prev) =>
                            prev
                              ? {
                                  ...prev,
                                  projects: prev.projects.map((item, i) =>
                                    i === idx ? { ...item, summary: event.target.value } : item
                                  ),
                                }
                              : prev
                          )
                        }
                        placeholder="Qué resuelve el proyecto y cuál fue tu aporte principal."
                      />
                    </Field>
                    <ChipArrayField
                      id={`proj-tags-${idx}`}
                      label="Stack / Etiquetas"
                      placeholder="Ej. react, fastapi, sqlite"
                      values={proj.tags ?? []}
                      onChange={(tags) =>
                        setDraft((prev) =>
                          prev
                            ? {
                                ...prev,
                                projects: prev.projects.map((item, i) =>
                                  i === idx ? { ...item, tags } : item
                                ),
                              }
                            : prev
                        )
                      }
                    />
                  </FieldGroup>

                  <HighlightsEditor
                    idPrefix={`proj-${idx}`}
                    highlights={proj.highlights ?? []}
                    onChange={(highlights) =>
                      setDraft((prev) =>
                        prev
                          ? {
                              ...prev,
                              projects: prev.projects.map((item, i) =>
                                i === idx ? { ...item, highlights } : item
                              ),
                            }
                          : prev
                      )
                    }
                  />
                </div>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {/* 4. Educación */}
      {showSection("education") && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div className="flex flex-col gap-1">
              <CardTitle className="flex items-center gap-2">
                <BookOpenIcon className="text-muted-foreground" />
                Educación
              </CardTitle>
              <CardDescription>Carreras universitarias, tecnicaturas y formación formal.</CardDescription>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() =>
                setDraft((prev) =>
                  prev
                    ? {
                        ...prev,
                        education: [
                          ...prev.education,
                          {
                            evidence_id: "",
                            institution: "",
                            degree: "",
                            area: "",
                            start_date: "",
                            end_date: "",
                            tags: [...defaultNewTags],
                          },
                        ],
                      }
                    : prev
                )
              }
            >
              <PlusIcon data-icon="inline-start" />
              Sumar estudio
            </Button>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {draft.education.length === 0 ? (
              <Empty>
                <EmptyHeader>
                  <EmptyTitle>Sin estudios cargados</EmptyTitle>
                  <EmptyDescription>
                    Sumá tu formación académica o carreras en curso.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : filteredEducation.length === 0 && activeTagLabel ? (
              <FilteredEmptyState
                tagLabel={activeTagLabel}
                onClear={() => setActiveTag(ALL_TAGS_VALUE)}
              />
            ) : (
              filteredEducation.map(({ item: edu, idx }) => (
                <div
                  key={`edu-${edu.evidence_id || idx}`}
                  className={getBlockScopeClasses(edu, selectedTrack, "gap-3")}
                >
                  <EvidenceHeader
                    evidenceId={edu.evidence_id}
                    fallbackTitle={edu.degree || edu.institution || `Estudio ${idx + 1}`}
                    entry={edu}
                    tracks={tracks}
                    selectedTrack={selectedTrack}
                    onRemove={() =>
                      setDraft((prev) =>
                        prev
                          ? {
                              ...prev,
                              education: prev.education.filter((_, i) => i !== idx),
                            }
                          : prev
                      )
                    }
                  />
                  <FieldGroup>
                    <div className="grid gap-4 sm:grid-cols-2">
                      <Field>
                        <FieldLabel htmlFor={`edu-inst-${idx}`}>Institución</FieldLabel>
                        <Input
                          id={`edu-inst-${idx}`}
                          value={edu.institution}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    education: prev.education.map((item, i) =>
                                      i === idx
                                        ? { ...item, institution: event.target.value }
                                        : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Ej. Universidad Nacional"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`edu-degree-${idx}`}>Título / Carrera</FieldLabel>
                        <Input
                          id={`edu-degree-${idx}`}
                          value={edu.degree}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    education: prev.education.map((item, i) =>
                                      i === idx ? { ...item, degree: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Ej. Ingeniería en Informática"
                        />
                      </Field>
                    </div>
                    <div className="grid gap-4 sm:grid-cols-3">
                      <Field>
                        <FieldLabel htmlFor={`edu-area-${idx}`}>Área / Especialidad</FieldLabel>
                        <Input
                          id={`edu-area-${idx}`}
                          value={edu.area ?? ""}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    education: prev.education.map((item, i) =>
                                      i === idx ? { ...item, area: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Sistemas / Diseño"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`edu-start-${idx}`}>Inicio</FieldLabel>
                        <Input
                          id={`edu-start-${idx}`}
                          value={edu.start_date ?? ""}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    education: prev.education.map((item, i) =>
                                      i === idx
                                        ? { ...item, start_date: event.target.value }
                                        : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="2020-03"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`edu-end-${idx}`}>Fin / Estado</FieldLabel>
                        <Input
                          id={`edu-end-${idx}`}
                          value={edu.end_date ?? ""}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    education: prev.education.map((item, i) =>
                                      i === idx ? { ...item, end_date: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="2025-12 o En curso"
                        />
                      </Field>
                    </div>
                    <ChipArrayField
                      id={`edu-tags-${idx}`}
                      label="Etiquetas"
                      placeholder="Ej. software, datos"
                      values={edu.tags ?? []}
                      onChange={(tags) =>
                        setDraft((prev) =>
                          prev
                            ? {
                                ...prev,
                                education: prev.education.map((item, i) =>
                                  i === idx ? { ...item, tags } : item
                                ),
                              }
                            : prev
                        )
                      }
                    />
                  </FieldGroup>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {/* 5. Certificaciones */}
      {showSection("certifications") && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div className="flex flex-col gap-1">
              <CardTitle className="flex items-center gap-2">
                <AwardIcon className="text-muted-foreground" />
                Certificaciones
              </CardTitle>
              <CardDescription>Cursos relevantes, licencias o certificaciones oficiales.</CardDescription>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() =>
                setDraft((prev) =>
                  prev
                    ? {
                        ...prev,
                        certifications: [
                          ...prev.certifications,
                          {
                            evidence_id: "",
                            name: "",
                            issuer: "",
                            date: "",
                            url: "",
                            tags: [...defaultNewTags],
                          },
                        ],
                      }
                    : prev
                )
              }
            >
              <PlusIcon data-icon="inline-start" />
              Sumar certificación
            </Button>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {draft.certifications.length === 0 ? (
              <Empty>
                <EmptyHeader>
                  <EmptyTitle>Sin certificaciones cargadas</EmptyTitle>
                  <EmptyDescription>
                    Agregá cursos o certificaciones técnicas que respalden tu perfil.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : filteredCertifications.length === 0 && activeTagLabel ? (
              <FilteredEmptyState
                tagLabel={activeTagLabel}
                onClear={() => setActiveTag(ALL_TAGS_VALUE)}
              />
            ) : (
              filteredCertifications.map(({ item: cert, idx }) => (
                <div
                  key={`cert-${cert.evidence_id || idx}`}
                  className={getBlockScopeClasses(cert, selectedTrack, "gap-3")}
                >
                  <EvidenceHeader
                    evidenceId={cert.evidence_id}
                    fallbackTitle={cert.name || `Certificación ${idx + 1}`}
                    entry={cert}
                    tracks={tracks}
                    selectedTrack={selectedTrack}
                    onRemove={() =>
                      setDraft((prev) =>
                        prev
                          ? {
                              ...prev,
                              certifications: prev.certifications.filter((_, i) => i !== idx),
                            }
                          : prev
                      )
                    }
                  />
                  <FieldGroup>
                    <div className="grid gap-4 sm:grid-cols-3">
                      <Field>
                        <FieldLabel htmlFor={`cert-name-${idx}`}>Nombre</FieldLabel>
                        <Input
                          id={`cert-name-${idx}`}
                          value={cert.name}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    certifications: prev.certifications.map((item, i) =>
                                      i === idx ? { ...item, name: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Ej. AWS Cloud Practitioner"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`cert-issuer-${idx}`}>Entidad emisora</FieldLabel>
                        <Input
                          id={`cert-issuer-${idx}`}
                          value={cert.issuer ?? ""}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    certifications: prev.certifications.map((item, i) =>
                                      i === idx ? { ...item, issuer: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Ej. Amazon Web Services"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`cert-date-${idx}`}>Fecha</FieldLabel>
                        <Input
                          id={`cert-date-${idx}`}
                          value={cert.date ?? ""}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    certifications: prev.certifications.map((item, i) =>
                                      i === idx ? { ...item, date: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="2025-04"
                        />
                      </Field>
                    </div>
                    <Field>
                      <FieldLabel htmlFor={`cert-url-${idx}`}>
                        Link de verificación (opcional)
                      </FieldLabel>
                      <Input
                        id={`cert-url-${idx}`}
                        type="url"
                        value={cert.url ?? ""}
                        onChange={(event) =>
                          setDraft((prev) =>
                            prev
                              ? {
                                  ...prev,
                                  certifications: prev.certifications.map((item, i) =>
                                    i === idx ? { ...item, url: event.target.value } : item
                                  ),
                                }
                              : prev
                          )
                        }
                        placeholder="https://..."
                      />
                    </Field>
                    <ChipArrayField
                      id={`cert-tags-${idx}`}
                      label="Etiquetas"
                      placeholder="Ej. cloud, aws"
                      values={cert.tags ?? []}
                      onChange={(tags) =>
                        setDraft((prev) =>
                          prev
                            ? {
                                ...prev,
                                certifications: prev.certifications.map((item, i) =>
                                  i === idx ? { ...item, tags } : item
                                ),
                              }
                            : prev
                        )
                      }
                    />
                  </FieldGroup>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {/* 6. Skills por categoría */}
      {showSection("skills") && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div className="flex flex-col gap-1">
              <CardTitle className="flex items-center gap-2">
                <WrenchIcon className="text-muted-foreground" />
                Skills por categoría
              </CardTitle>
              <CardDescription>
                Agrupá tus herramientas, lenguajes o metodologías para leerlas y filtrarlas fácil.
              </CardDescription>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() =>
                setDraft((prev) =>
                  prev
                    ? {
                        ...prev,
                        skills: [
                          ...prev.skills,
                          { evidence_id: "", category: "", items: [], tags: [...defaultNewTags] },
                        ],
                      }
                    : prev
                )
              }
            >
              <PlusIcon data-icon="inline-start" />
              Sumar skill
            </Button>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {draft.skills.length === 0 ? (
              <Empty>
                <EmptyHeader>
                  <EmptyTitle>Sin grupos de skills cargados</EmptyTitle>
                  <EmptyDescription>
                    Creá categorías como "Lenguajes", "Diseño" o "Infraestructura".
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : filteredSkills.length === 0 && activeTagLabel ? (
              <FilteredEmptyState
                tagLabel={activeTagLabel}
                onClear={() => setActiveTag(ALL_TAGS_VALUE)}
              />
            ) : (
              filteredSkills.map(({ item: group, idx }) => (
                <div
                  key={`skill-${group.evidence_id || idx}`}
                  className={getBlockScopeClasses(group, selectedTrack, "gap-3")}
                >
                  <EvidenceHeader
                    evidenceId={group.evidence_id}
                    fallbackTitle={group.category || `Categoría ${idx + 1}`}
                    entry={group}
                    tracks={tracks}
                    selectedTrack={selectedTrack}
                    onRemove={() =>
                      setDraft((prev) =>
                        prev
                          ? {
                              ...prev,
                              skills: prev.skills.filter((_, i) => i !== idx),
                            }
                          : prev
                      )
                    }
                  />
                  <FieldGroup>
                    <Field>
                      <FieldLabel htmlFor={`skill-cat-${idx}`}>Categoría</FieldLabel>
                      <Input
                        id={`skill-cat-${idx}`}
                        value={group.category}
                        onChange={(event) =>
                          setDraft((prev) =>
                            prev
                              ? {
                                  ...prev,
                                  skills: prev.skills.map((item, i) =>
                                    i === idx ? { ...item, category: event.target.value } : item
                                  ),
                                }
                              : prev
                          )
                        }
                        placeholder="Ej. Backend & Bases de Datos"
                      />
                    </Field>
                    <ChipArrayField
                      id={`skill-items-${idx}`}
                      label="Habilidades (separables por coma o Enter)"
                      placeholder="Ej. Python, FastAPI, PostgreSQL"
                      values={group.items ?? []}
                      onChange={(items) =>
                        setDraft((prev) =>
                          prev
                            ? {
                                ...prev,
                                skills: prev.skills.map((item, i) =>
                                  i === idx ? { ...item, items } : item
                                ),
                              }
                            : prev
                        )
                      }
                    />
                    <ChipArrayField
                      id={`skill-tags-${idx}`}
                      label="Etiquetas de orientación"
                      placeholder="Ej. backend, cloud"
                      values={group.tags ?? []}
                      onChange={(tags) =>
                        setDraft((prev) =>
                          prev
                            ? {
                                ...prev,
                                skills: prev.skills.map((item, i) =>
                                  i === idx ? { ...item, tags } : item
                                ),
                              }
                            : prev
                        )
                      }
                      variant="outline"
                    />
                  </FieldGroup>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {/* 7. Idiomas */}
      {showSection("languages") && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div className="flex flex-col gap-1">
              <CardTitle className="flex items-center gap-2">
                <GlobeIcon className="text-muted-foreground" />
                Idiomas
              </CardTitle>
              <CardDescription>Idiomas que manejás y tu nivel real.</CardDescription>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() =>
                setDraft((prev) =>
                  prev
                    ? {
                        ...prev,
                        languages: [
                          ...prev.languages,
                          { evidence_id: "", language: "", proficiency: "" },
                        ],
                      }
                    : prev
                )
              }
            >
              <PlusIcon data-icon="inline-start" />
              Sumar idioma
            </Button>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {draft.languages.length === 0 ? (
              <Empty>
                <EmptyHeader>
                  <EmptyTitle>Sin idiomas cargados</EmptyTitle>
                  <EmptyDescription>
                    Indicá tu idioma nativo y otros idiomas con su nivel (ej. B2, C1).
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              draft.languages.map((lang, idx) => (
                <div
                  key={`lang-${lang.evidence_id || idx}`}
                  className={getBlockScopeClasses(lang, selectedTrack, "gap-3")}
                >
                  <EvidenceHeader
                    evidenceId={lang.evidence_id}
                    fallbackTitle={lang.language || `Idioma ${idx + 1}`}
                    entry={lang}
                    tracks={tracks}
                    selectedTrack={selectedTrack}
                    onRemove={() =>
                      setDraft((prev) =>
                        prev
                          ? {
                              ...prev,
                              languages: prev.languages.filter((_, i) => i !== idx),
                            }
                          : prev
                      )
                    }
                  />
                  <FieldGroup>
                    <div className="grid gap-4 sm:grid-cols-2">
                      <Field>
                        <FieldLabel htmlFor={`lang-name-${idx}`}>Idioma</FieldLabel>
                        <Input
                          id={`lang-name-${idx}`}
                          value={lang.language}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    languages: prev.languages.map((item, i) =>
                                      i === idx ? { ...item, language: event.target.value } : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Ej. Inglés"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`lang-prof-${idx}`}>Nivel</FieldLabel>
                        <Input
                          id={`lang-prof-${idx}`}
                          value={lang.proficiency ?? ""}
                          onChange={(event) =>
                            setDraft((prev) =>
                              prev
                                ? {
                                    ...prev,
                                    languages: prev.languages.map((item, i) =>
                                      i === idx
                                        ? { ...item, proficiency: event.target.value }
                                        : item
                                    ),
                                  }
                                : prev
                            )
                          }
                          placeholder="Ej. Nativo / B2 Intermedio alto"
                        />
                      </Field>
                    </div>
                  </FieldGroup>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      )}

      <Separator />

      <Card>
        <CardFooter className="flex flex-wrap items-center justify-between gap-3 pt-4">
          <p className="text-sm text-muted-foreground">
            {dirty
              ? "Tenés cambios pendientes. Al guardar se asignan automáticamente los códigos de evidencia faltantes."
              : "Tu banco de carrera está sincronizado con el archivo YAML."}
          </p>
          <div className="flex items-center gap-2">
            {dirty && (
              <Button type="button" variant="outline" onClick={handleReset} disabled={saving}>
                <RotateCcwIcon data-icon="inline-start" />
                Descartar cambios
              </Button>
            )}
            <Button
              type="button"
              onClick={() => void handleSave()}
              disabled={saving || !dirty}
            >
              {saving ? (
                <Spinner data-icon="inline-start" />
              ) : (
                <SaveIcon data-icon="inline-start" />
              )}
              Guardar Mi Carrera
            </Button>
          </div>
        </CardFooter>
      </Card>
    </div>
  )
}
