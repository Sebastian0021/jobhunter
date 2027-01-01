import * as React from "react"
import { AlertTriangleIcon, CheckIcon, FileCheck2Icon, FileDownIcon, KanbanIcon, ShieldAlertIcon, WrenchIcon, XIcon } from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card"
import { Spinner } from "@/components/ui/spinner"
import { toast } from "@/components/ui/toast"
import { updateUserApplication } from "@/lib/api"
import { APPLICATION_STATUS_LABELS, formatShortDate } from "@/lib/format"
import {
  type CompileCvPdfToolOutput, type OfferChatScope,
  type SuggestStatusChangeToolOutput, getOfferCvVersionPdfUrl,
} from "@/lib/offer-chat-api"

interface ChatCompiledPdfCardProps {
  scope: OfferChatScope
  output: CompileCvPdfToolOutput
  disabled?: boolean
  onRequestFix: (instruction: string) => void
}

export function ChatCompiledPdfCard({ scope, output, disabled = false, onRequestFix }: ChatCompiledPdfCardProps) {
  if (!output.ok) {
    const prompt = output.hard_blocks.length > 0
      ? `Corregí estos bloqueos de QA y proponé un borrador válido:\n${output.hard_blocks.map((b) => `- (${b.field_path}) ${b.message}`).join("\n")}`
      : `Corregí el error de compilación y proponé un borrador válido: ${output.error}`

    return (
      <Alert variant="destructive">
        <ShieldAlertIcon />
        <AlertTitle>Compilación bloqueada por validación anti-alucinación</AlertTitle>
        <AlertDescription className="flex flex-col gap-2 pt-1">
          <p>{output.error}</p>
          {output.hard_blocks.length > 0 && (
            <ul className="flex list-disc flex-col gap-1 pl-4 text-xs">
              {output.hard_blocks.map((b, idx) => (
                <li key={`${b.code}-${idx}`}>
                  {b.message}{b.field_path && <span className="ml-1 font-mono opacity-80">({b.field_path})</span>}
                </li>
              ))}
            </ul>
          )}
          <div>
            <Button type="button" size="xs" variant="outline" disabled={disabled} onClick={() => onRequestFix(prompt)}>
              <WrenchIcon data-icon="inline-start" />Pedir corrección al asistente
            </Button>
          </div>
        </AlertDescription>
      </Alert>
    )
  }

  const { version, qa_warnings: warnings } = output
  const pdfUrl = version.pdf_url || getOfferCvVersionPdfUrl(scope.userId, scope.jobId, scope.trackId, version.id)

  return (
    <Card size="sm">
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-1.5"><FileCheck2Icon className="size-4 text-primary" aria-hidden="true" />CV PDF compilado</CardTitle>
          <div className="flex items-center gap-1.5">
            <Badge variant="outline" className="font-mono">{version.language.toUpperCase()}</Badge>
            <Badge variant={warnings.length > 0 ? "secondary" : "outline"}>
              {warnings.length > 0 ? `${warnings.length} ${warnings.length === 1 ? "aviso QA" : "avisos QA"}` : "Sin avisos"}
            </Badge>
          </div>
        </div>
        <CardDescription className="font-mono text-xs">Versión #{version.id} · {formatShortDate(version.created_at)}</CardDescription>
      </CardHeader>

      {warnings.length > 0 && (
        <CardContent className="flex flex-col gap-2">
          {warnings.map((w, idx) => (
            <div key={`${w.code}-${idx}`} className="flex flex-wrap items-start justify-between gap-2 rounded-md border bg-muted/30 p-2 text-xs">
              <div className="flex min-w-0 flex-1 items-start gap-1.5">
                <AlertTriangleIcon className="mt-0.5 size-3.5 shrink-0 text-amber-600 dark:text-amber-400" aria-hidden="true" />
                <span className="leading-relaxed">
                  {w.message}
                  {w.field_path && <span className="ml-1 font-mono text-muted-foreground">({w.field_path})</span>}
                </span>
              </div>
              <Button
                type="button"
                size="xs"
                variant="outline"
                disabled={disabled}
                onClick={() => onRequestFix(`Corregí este aviso de QA en el borrador del CV (${w.field_path}): ${w.message}`)}
              >
                <WrenchIcon data-icon="inline-start" />Corregir este aviso
              </Button>
            </div>
          ))}
        </CardContent>
      )}

      <CardFooter className="justify-end gap-2">
        <Button size="sm" render={<a href={pdfUrl} target="_blank" rel="noreferrer" />} nativeButton={false}>
          <FileDownIcon data-icon="inline-start" />Descargar PDF
        </Button>
      </CardFooter>
    </Card>
  )
}

interface ChatStatusSuggestionCardProps {
  scope: OfferChatScope
  output: SuggestStatusChangeToolOutput
  onStatusUpdated: () => Promise<void>
}

export function ChatStatusSuggestionCard({ scope, output, onStatusUpdated }: ChatStatusSuggestionCardProps) {
  const [decision, setDecision] = React.useState<"pending" | "confirmed" | "dismissed">("pending")
  const [saving, setSaving] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const label = APPLICATION_STATUS_LABELS[output.target_status] ?? output.target_status

  const handleConfirm = async () => {
    setSaving(true)
    setError(null)
    try {
      await updateUserApplication(scope.userId, scope.jobId, scope.trackId, { status: output.target_status })
      setDecision("confirmed")
      toast.add({ title: `Estado actualizado a ${label}`, type: "success" })
      await onStatusUpdated()
    } catch (err) {
      setError(err instanceof Error ? err.message : "No se pudo actualizar el estado en Kanban.")
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card size="sm">
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-1.5"><KanbanIcon className="size-4 text-primary" aria-hidden="true" />Sugerencia de Kanban</CardTitle>
          <Badge variant="secondary">{label}</Badge>
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        <p className="text-xs leading-relaxed text-muted-foreground">{output.reason}</p>
        {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
      </CardContent>
      <CardFooter className="justify-end gap-2">
        {decision === "confirmed" ? (
          <Badge variant="outline"><CheckIcon data-icon="inline-start" />Confirmado ({label})</Badge>
        ) : decision === "dismissed" ? (
          <span className="text-xs text-muted-foreground">Sugerencia descartada</span>
        ) : (
          <>
            <Button type="button" size="sm" variant="outline" disabled={saving} onClick={() => setDecision("dismissed")}>
              <XIcon data-icon="inline-start" />Descartar
            </Button>
            <Button type="button" size="sm" disabled={saving} onClick={() => void handleConfirm()}>
              {saving ? <Spinner data-icon="inline-start" /> : <CheckIcon data-icon="inline-start" />}
              Confirmar cambio
            </Button>
          </>
        )}
      </CardFooter>
    </Card>
  )
}
