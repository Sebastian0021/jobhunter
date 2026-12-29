import {
  BriefcaseIcon,
  ExternalLinkIcon,
  FileTextIcon,
  InfoIcon,
} from "lucide-react"

import { ChipListEditor } from "@/components/dashboard/chip-list-editor"
import type { ScoringDraft } from "@/components/dashboard/scoring-settings-cards"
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
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import {
  type CvLanguageOption,
  type SalaryPeriod,
  type TrackSummary,
  type WorkMode,
  getUserTrackCvPreviewUrl,
} from "@/lib/api"
import {
  CV_LANGUAGE_LABELS,
  SALARY_PERIOD_LABELS,
  WORK_MODE_LABELS,
} from "@/lib/format"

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
  onMutateDraft: (updater: (current: ScoringDraft) => ScoringDraft) => void
}

export function TrackCvSettingsCard({
  userId,
  activeTrack,
  draft,
  dirty,
  onMutateDraft,
}: TrackCvSettingsCardProps) {
  const cv = draft.cv_settings

  const themeSelectItems = RENDERCV_THEMES.some((item) => item.value === cv.theme)
    ? RENDERCV_THEMES
    : [...RENDERCV_THEMES, { value: cv.theme, label: cv.theme }]

  const updateCvSettings = (patch: Partial<ScoringDraft["cv_settings"]>) => {
    onMutateDraft((cur) => ({
      ...cur,
      cv_settings: { ...cur.cv_settings, ...patch },
    }))
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex flex-col gap-1">
            <CardTitle className="flex items-center gap-2">
              <FileTextIcon className="size-4 text-primary" aria-hidden="true" />
              Configuración de CV PDF
            </CardTitle>
            <CardDescription>
              Definí el diseño, límite de páginas, idioma habitual y qué etiquetas de{" "}
              <span className="font-medium text-foreground">Mi Carrera</span> entran en el CV de{" "}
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

      <CardContent className="flex flex-col gap-4">
        {dirty && (
          <div className="flex items-center gap-2 rounded-lg border bg-muted/35 px-3 py-2 text-xs text-muted-foreground">
            <InfoIcon className="size-3.5 shrink-0" aria-hidden="true" />
            <span>
              La vista previa gratuita usa la configuración guardada. Tocá “Guardar y recalcular
              ofertas” para reflejar los cambios recientes antes de abrir el PDF de ejemplo.
            </span>
          </div>
        )}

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
            <ChipListEditor
              id="cv-evidence-tags"
              label="Etiquetas de Mi Carrera usadas"
              description="Dejalo vacío para usar toda tu carrera, o agregá etiquetas (tags) para limitar el CV a un nicho puntual."
              placeholder="ej. backend, cloud, liderazgo"
              values={cv.evidence_tags}
              variant="secondary"
              onChange={(next) => updateCvSettings({ evidence_tags: next })}
            />
          </FieldGroup>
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
