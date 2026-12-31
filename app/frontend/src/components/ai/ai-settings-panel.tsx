import * as React from "react"
import { AlertCircleIcon, CheckCircle2Icon, ChevronDownIcon, InfoIcon, PlugZapIcon, RotateCcwIcon, SaveIcon, Trash2Icon } from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Field, FieldContent, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { toast } from "@/components/ui/toast"
import { type AiConnectionTestResult, type AiEngineKind, type AiSettingsPublicView, fetchUserAiSettings, testUserAiConnection, updateUserAiSettings } from "@/lib/ai-api"
import { cn } from "@/lib/utils"

interface AiSettingsPanelProps {
  userId: string
  onSaved?: (view: AiSettingsPublicView) => void
  onCancel?: () => void
}

const ENGINE_BADGE: Record<AiEngineKind, { label: string; variant: "default" | "secondary" | "outline" }> = {
  native: { label: "IA Nativa activa", variant: "default" },
  hermes: { label: "Hermes CLI (legacy)", variant: "secondary" },
  mock: { label: "Modo prueba", variant: "outline" },
}

const ROLE_FIELDS = [
  { id: "ai-scoring-model", key: "scoringModel", label: "Scoring ATS" },
  { id: "ai-tailoring-model", key: "tailoringModel", label: "Tailoring CV" },
  { id: "ai-chat-model", key: "chatModel", label: "Chat" },
] as const

function viewToForm(data: AiSettingsPublicView) {
  const preset = data.provider_presets.find((item) => item.id === data.provider)
  return {
    enabled: data.enabled, provider: data.provider, baseUrl: data.base_url || preset?.default_base_url || "",
    apiKeyInput: "", clearApiKey: false, defaultModel: data.default_model,
    scoringModel: data.scoring_model, tailoringModel: data.tailoring_model,
    chatModel: data.chat_model, timeoutSeconds: String(data.timeout_seconds),
  }
}

type AiFormState = ReturnType<typeof viewToForm>

export function AiSettingsPanel({ userId, onSaved, onCancel }: AiSettingsPanelProps) {
  const [view, setView] = React.useState<AiSettingsPublicView | null>(null)
  const [form, setForm] = React.useState<AiFormState | null>(null)
  const [loading, setLoading] = React.useState(true)
  const [loadError, setLoadError] = React.useState<string | null>(null)
  const [reloadTick, setReloadTick] = React.useState(0)
  const [rolesOpen, setRolesOpen] = React.useState(false)
  const [testing, setTesting] = React.useState(false)
  const [testResult, setTestResult] = React.useState<AiConnectionTestResult | null>(null)
  const [saving, setSaving] = React.useState(false)
  const [formError, setFormError] = React.useState<string | null>(null)

  const patchForm = (patch: Partial<AiFormState>) =>
    setForm((prev) => (prev ? { ...prev, ...patch } : prev))

  React.useEffect(() => {
    let cancelled = false
    setLoading(true); setLoadError(null); setTestResult(null); setFormError(null)
    fetchUserAiSettings(userId)
      .then((data) => { if (!cancelled) { setView(data); setForm(viewToForm(data)) } })
      .catch((err) => { if (!cancelled) setLoadError(err instanceof Error ? err.message : "No se pudo cargar la configuración de IA.") })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [reloadTick, userId])

  if (loading) {
    return (
      <div className="flex flex-col gap-3 py-2">
        <div className="flex items-center gap-2 text-sm text-muted-foreground"><Spinner /><span>Cargando configuración de IA…</span></div>
        <Skeleton className="h-16 w-full" /><Skeleton className="h-28 w-full" />
      </div>
    )
  }

  if (loadError || !view || !form) {
    return (
      <div className="flex flex-col gap-3">
        <Alert variant="destructive"><AlertCircleIcon /><AlertTitle>Error al cargar configuración</AlertTitle><AlertDescription>{loadError || "No se pudo leer la configuración actual."}</AlertDescription></Alert>
        <div className="flex justify-end">
          <Button type="button" variant="outline" size="sm" onClick={() => setReloadTick((t) => t + 1)}><RotateCcwIcon data-icon="inline-start" />Reintentar</Button>
        </div>
      </div>
    )
  }

  const presets = view.provider_presets
  const selectedPreset = presets.find((item) => item.id === form.provider) ?? presets[0] ?? null
  const presetItems = presets.map((item) => ({ label: item.label, value: item.id }))
  const engineMeta = ENGINE_BADGE[view.active_engine]

  const parseTimeout = (): number | null => {
    const parsed = Number.parseInt(form.timeoutSeconds.trim(), 10)
    if (!Number.isFinite(parsed) || parsed < 10 || parsed > 300) {
      setFormError("El timeout debe ser un número entero entre 10 y 300 segundos.")
      return null
    }
    return parsed
  }

  const buildSecretFields = () => {
    const trimmedKey = form.apiKeyInput.trim()
    return { api_key: trimmedKey || null, clear_api_key: form.clearApiKey && !trimmedKey }
  }

  const handleProviderChange = (nextValue: string | null) => {
    const nextPreset = presets.find((item) => item.id === nextValue)
    if (!nextPreset) return
    const prevDefault = selectedPreset?.default_base_url ?? ""
    const swapUrl = form.baseUrl.trim() === "" || form.baseUrl.trim() === prevDefault
    patchForm({ provider: nextPreset.id, baseUrl: swapUrl ? nextPreset.default_base_url : form.baseUrl })
    setTestResult(null)
    setFormError(null)
  }

  const handleTestConnection = async () => {
    const timeout = parseTimeout()
    if (timeout === null) return
    setTesting(true); setFormError(null); setTestResult(null)
    try {
      const result = await testUserAiConnection(userId, {
        provider: form.provider, base_url: form.baseUrl.trim(), ...buildSecretFields(),
        default_model: form.defaultModel.trim() || null, timeout_seconds: timeout,
      })
      setTestResult(result)
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "No se pudo probar la conexión con el proveedor.")
    } finally { setTesting(false) }
  }

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!form.defaultModel.trim()) return setFormError("El modelo principal no puede estar vacío.")
    const timeout = parseTimeout()
    if (timeout === null) return
    setSaving(true); setFormError(null)
    try {
      const updated = await updateUserAiSettings(userId, {
        enabled: form.enabled, provider: form.provider, base_url: form.baseUrl.trim(), ...buildSecretFields(),
        default_model: form.defaultModel.trim(), scoring_model: form.scoringModel.trim(),
        tailoring_model: form.tailoringModel.trim(), chat_model: form.chatModel.trim(), timeout_seconds: timeout,
      })
      setView(updated); setForm(viewToForm(updated))
      toast.add({
        title: "Configuración de IA guardada",
        description: updated.active_engine === "native" ? "La IA nativa quedó activa para este perfil." : "Los cambios se guardaron correctamente.",
        type: "success",
      })
      onSaved?.(updated)
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "No se pudo guardar la configuración de IA.")
    } finally { setSaving(false) }
  }

  return (
    <form className="flex flex-col gap-4" onSubmit={(e) => void handleSubmit(e)}>
      <div className="flex flex-col gap-3 rounded-lg border bg-muted/35 p-3.5">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-medium text-muted-foreground">Motor activo</span>
          <Badge variant={engineMeta.variant}>{engineMeta.label}</Badge>
        </div>
        <Field orientation="horizontal">
          <Switch id="ai-native-enabled" checked={form.enabled} onCheckedChange={(checked) => patchForm({ enabled: checked })} />
          <FieldContent>
            <FieldLabel htmlFor="ai-native-enabled">Activar IA nativa en el Dashboard</FieldLabel>
            <FieldDescription>Usa tu proveedor directamente para scoring ATS y tailoring de CV.</FieldDescription>
          </FieldContent>
        </Field>
      </div>

      <FieldGroup className="gap-4">
        <Field>
          <FieldLabel htmlFor="ai-provider">Proveedor</FieldLabel>
          <Select items={presetItems} value={form.provider} onValueChange={handleProviderChange}>
            <SelectTrigger id="ai-provider" className="w-full"><SelectValue placeholder="Seleccioná un proveedor" /></SelectTrigger>
            <SelectContent alignItemWithTrigger={false}>
              <SelectGroup>
                {presets.map((preset) => <SelectItem key={preset.id} value={preset.id}>{preset.label}</SelectItem>)}
              </SelectGroup>
            </SelectContent>
          </Select>
          {selectedPreset?.description && <FieldDescription>{selectedPreset.description}</FieldDescription>}
        </Field>

        {selectedPreset?.requires_session_header && (
          <Alert>
            <InfoIcon />
            <AlertTitle>Header de sesión automático</AlertTitle>
            <AlertDescription>
              Envía automáticamente <code className="font-mono text-xs">x-opencode-session</code> estable por sesión de trabajo.
            </AlertDescription>
          </Alert>
        )}

        <Field>
          <FieldLabel htmlFor="ai-base-url">URL base</FieldLabel>
          <Input id="ai-base-url" value={form.baseUrl} onChange={(e) => patchForm({ baseUrl: e.target.value })} placeholder={selectedPreset?.default_base_url || "http://localhost:11434/v1"} />
          <FieldDescription>Editable para endpoints propios o Ollama local.</FieldDescription>
        </Field>

        <Field>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <FieldLabel htmlFor="ai-api-key">API Key</FieldLabel>
            {view.has_api_key && !form.clearApiKey && (
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                <span>Clave guardada (<code className="font-mono">{view.api_key_masked}</code>)</span>
                <Button type="button" size="xs" variant="outline" onClick={() => patchForm({ clearApiKey: true, apiKeyInput: "" })}>
                  <Trash2Icon data-icon="inline-start" />Borrar clave
                </Button>
              </div>
            )}
            {view.has_api_key && form.clearApiKey && (
              <div className="flex items-center gap-2 text-xs text-destructive">
                <span>Se borrará al guardar</span>
                <Button type="button" size="xs" variant="ghost" onClick={() => patchForm({ clearApiKey: false })}>Deshacer</Button>
              </div>
            )}
          </div>
          <Input
            id="ai-api-key"
            type="password"
            autoComplete="new-password"
            value={form.apiKeyInput}
            onChange={(e) => patchForm({ apiKeyInput: e.target.value, clearApiKey: e.target.value ? false : form.clearApiKey })}
            placeholder={view.has_api_key && !form.clearApiKey ? "Dejá vacío para conservar la clave guardada" : "Pegá tu API Key (opcional en localhost)"}
          />
        </Field>

        <Field>
          <FieldLabel htmlFor="ai-default-model">Modelo principal</FieldLabel>
          <Input id="ai-default-model" value={form.defaultModel} onChange={(e) => patchForm({ defaultModel: e.target.value })} placeholder="glm-5" />
          <FieldDescription>Identificador del modelo por defecto (sin variantes Fast).</FieldDescription>
        </Field>
      </FieldGroup>

      <Collapsible open={rolesOpen} onOpenChange={setRolesOpen}>
        <CollapsibleTrigger render={<Button type="button" variant="ghost" size="sm" className="w-full justify-between px-2 text-muted-foreground" />}>
          <span>Modelos por rol (opcional)</span>
          <ChevronDownIcon className={cn("transition-transform duration-150", rolesOpen && "rotate-180")} />
        </CollapsibleTrigger>
        <CollapsibleContent className="pt-2">
          <div className="grid gap-3 rounded-lg border bg-muted/20 p-3.5 sm:grid-cols-2">
            {ROLE_FIELDS.map((item) => (
              <Field key={item.id}>
                <FieldLabel htmlFor={item.id}>{item.label}</FieldLabel>
                <Input id={item.id} value={form[item.key]} onChange={(e) => patchForm({ [item.key]: e.target.value })} placeholder={form.defaultModel || "Usa modelo principal"} />
              </Field>
            ))}
            <Field>
              <FieldLabel htmlFor="ai-timeout">Timeout (segundos)</FieldLabel>
              <Input id="ai-timeout" type="number" min={10} max={300} value={form.timeoutSeconds} onChange={(e) => patchForm({ timeoutSeconds: e.target.value })} />
            </Field>
          </div>
        </CollapsibleContent>
      </Collapsible>

      {formError && (
        <Alert variant="destructive">
          <AlertCircleIcon /><AlertTitle>No se pudo aplicar la configuración</AlertTitle><AlertDescription>{formError}</AlertDescription>
        </Alert>
      )}

      {testResult && (testResult.ok ? (
        <Alert className="border-emerald-500/40 bg-emerald-500/10">
          <CheckCircle2Icon className="text-emerald-600" />
          <AlertTitle>Conexión verificada ({testResult.latency_ms} ms)</AlertTitle>
          <AlertDescription className="flex flex-col gap-0.5">
            <span>Modelo: <code className="font-mono text-xs">{testResult.model_used}</code></span>
            {testResult.reply_preview && <span>Respuesta: {testResult.reply_preview}</span>}
          </AlertDescription>
        </Alert>
      ) : (
        <Alert variant="destructive">
          <AlertCircleIcon /><AlertTitle>Falló la prueba de conexión</AlertTitle>
          <AlertDescription>{testResult.error_detail || "El proveedor no respondió correctamente."}</AlertDescription>
        </Alert>
      ))}

      <Separator />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button type="button" variant="outline" disabled={testing || saving} onClick={() => void handleTestConnection()}>
          {testing ? <Spinner data-icon="inline-start" /> : <PlugZapIcon data-icon="inline-start" />}Probar conexión
        </Button>
        <div className="flex items-center gap-2">
          {onCancel && <Button type="button" variant="ghost" disabled={saving} onClick={onCancel}>Cerrar</Button>}
          <Button type="submit" disabled={saving || testing}>
            {saving ? <Spinner data-icon="inline-start" /> : <SaveIcon data-icon="inline-start" />}Guardar configuración
          </Button>
        </div>
      </div>
    </form>
  )
}
