import * as React from "react"
import { AlertTriangleIcon, FileDownIcon, FileTextIcon, ShieldAlertIcon } from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card"
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { toast } from "@/components/ui/toast"
import { ApiError } from "@/lib/api"
import {
  type ChatQaViolation, type CompiledCvHistoryItem, type OfferChatScope,
  type OfferCvLanguage, type ProposeCvDraftToolOutput, type TailoredCvDraft,
  compileOfferCvDraft, getOfferCvVersionPdfUrl,
} from "@/lib/offer-chat-api"

interface ChatDraftCardProps {
  scope: OfferChatScope
  language: OfferCvLanguage
  output: ProposeCvDraftToolOutput
  onCompiled: (item: CompiledCvHistoryItem) => void
}

function ViolationList({ items }: { items: ChatQaViolation[] }) {
  return (
    <ul className="flex list-disc flex-col gap-1 pl-4 text-xs">
      {items.map((item, idx) => (
        <li key={`${item.code}-${idx}`}>
          {item.message}{item.field_path && <span className="ml-1 font-mono opacity-80">({item.field_path})</span>}
        </li>
      ))}
    </ul>
  )
}

export function ChatDraftCard({ scope, language, output, onCompiled }: ChatDraftCardProps) {
  const [draft, setDraft] = React.useState<TailoredCvDraft>(output.draft)
  const [compiling, setCompiling] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const [hardBlocks, setHardBlocks] = React.useState<ChatQaViolation[]>(output.hard_blocks)
  const [warnings, setWarnings] = React.useState<ChatQaViolation[]>(output.qa_warnings)
  const [compiled, setCompiled] = React.useState<CompiledCvHistoryItem | null>(null)

  const summaryItems = draft.summary ?? []
  const experienceItems = draft.experience ?? []

  const updateSummary = (index: number, text: string) =>
    setDraft((p) => ({ ...p, summary: (p.summary ?? []).map((s, i) => (i === index ? { ...s, text } : s)) }))

  const updateHighlight = (expIdx: number, hlIdx: number, text: string) =>
    setDraft((p) => ({
      ...p,
      experience: (p.experience ?? []).map((exp, i) =>
        i !== expIdx ? exp : { ...exp, highlights: (exp.highlights ?? []).map((h, j) => (j === hlIdx ? { ...h, text } : h)) }
      ),
    }))

  const handleCompile = async () => {
    setCompiling(true)
    setError(null)
    try {
      const item = await compileOfferCvDraft(scope.userId, scope.jobId, scope.trackId, { draft, language })
      setCompiled(item)
      setHardBlocks([])
      setWarnings(item.qa_warnings)
      onCompiled(item)
      toast.add({
        title: `PDF compilado (${item.language.toUpperCase()})`,
        description: item.qa_warnings.length > 0 ? `Revisá ${item.qa_warnings.length} aviso(s) antes de enviar.` : "Guardado en el historial.",
        type: item.qa_warnings.length > 0 ? "warning" : "success",
      })
    } catch (err) {
      if (err instanceof ApiError && err.status === 422 && err.violations.length > 0) {
        setHardBlocks(err.violations)
        setError("Bloqueado por la validación anti-alucinación.")
      } else {
        setError(err instanceof Error ? err.message : "No se pudo compilar el borrador.")
      }
    } finally {
      setCompiling(false)
    }
  }

  const pdfUrl = compiled ? compiled.pdf_url || getOfferCvVersionPdfUrl(scope.userId, scope.jobId, scope.trackId, compiled.id) : null

  return (
    <Card size="sm">
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-1.5"><FileTextIcon className="size-4 text-primary" aria-hidden="true" />Borrador de CV editable</CardTitle>
          <div className="flex items-center gap-1.5">
            <Badge variant="outline" className="font-mono">{language.toUpperCase()}</Badge>
            {warnings.length > 0 && <Badge variant="secondary">{warnings.length} {warnings.length === 1 ? "aviso" : "avisos"}</Badge>}
          </div>
        </div>
        {output.summary && <CardDescription>{output.summary}</CardDescription>}
      </CardHeader>

      <CardContent className="flex flex-col gap-3">
        <FieldGroup className="gap-3">
          <Field>
            <FieldLabel>Titular profesional</FieldLabel>
            <Input value={draft.headline} disabled={compiling} onChange={(e) => setDraft((p) => ({ ...p, headline: e.target.value }))} />
          </Field>
          {summaryItems.length > 0 && (
            <Field>
              <FieldLabel>Resumen</FieldLabel>
              <div className="flex flex-col gap-2">
                {summaryItems.map((claim, idx) => (
                  <Textarea key={`${claim.evidence_id}-${idx}`} rows={2} disabled={compiling} value={claim.text} onChange={(e) => updateSummary(idx, e.target.value)} />
                ))}
              </div>
            </Field>
          )}
          {experienceItems.length > 0 && (
            <Field>
              <FieldLabel>Experiencia y logros</FieldLabel>
              <div className="flex flex-col gap-2.5">
                {experienceItems.map((exp, expIdx) => (
                  <div key={`${exp.evidence_id}-${expIdx}`} className="flex flex-col gap-1.5 rounded-lg border bg-muted/25 p-2.5">
                    <div className="flex flex-wrap items-baseline justify-between gap-1 text-xs">
                      <span className="font-medium text-foreground">{exp.role} · {exp.organization}</span>
                      <span className="font-mono text-muted-foreground">{exp.start_date} – {exp.end_date}</span>
                    </div>
                    {(exp.highlights ?? []).map((hl, hlIdx) => (
                      <Textarea key={`${hl.evidence_id}-${hlIdx}`} rows={2} disabled={compiling} value={hl.text} onChange={(e) => updateHighlight(expIdx, hlIdx, e.target.value)} />
                    ))}
                  </div>
                ))}
              </div>
            </Field>
          )}
        </FieldGroup>

        {(error || hardBlocks.length > 0) && (
          <Alert variant="destructive">
            <ShieldAlertIcon />
            <AlertTitle>{error ?? "Bloqueo anti-alucinación detectado"}</AlertTitle>
            {hardBlocks.length > 0 && <AlertDescription><ViolationList items={hardBlocks} /></AlertDescription>}
          </Alert>
        )}
        {warnings.length > 0 && (
          <Alert>
            <AlertTriangleIcon />
            <AlertTitle>Avisos de validación QA</AlertTitle>
            <AlertDescription><ViolationList items={warnings} /></AlertDescription>
          </Alert>
        )}
      </CardContent>

      <CardFooter className="flex-wrap justify-between gap-2">
        <span className="text-xs text-muted-foreground">Compilá directo sin gastar otro turno de IA</span>
        <div className="flex flex-wrap items-center gap-2">
          {pdfUrl && (
            <Button size="sm" variant="outline" render={<a href={pdfUrl} target="_blank" rel="noreferrer" />} nativeButton={false}>
              <FileDownIcon data-icon="inline-start" />Descargar PDF
            </Button>
          )}
          <Button type="button" size="sm" disabled={compiling} onClick={() => void handleCompile()}>
            {compiling ? <Spinner data-icon="inline-start" /> : <FileTextIcon data-icon="inline-start" />}
            Compilar PDF ({language.toUpperCase()})
          </Button>
        </div>
      </CardFooter>
    </Card>
  )
}
