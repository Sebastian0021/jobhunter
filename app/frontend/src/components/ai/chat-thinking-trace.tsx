import * as React from "react"
import { getToolName, isToolUIPart, type UIMessage } from "ai"
import { AlertCircleIcon, BrainIcon, CheckCircle2Icon, ChevronDownIcon } from "lucide-react"

import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Spinner } from "@/components/ui/spinner"
import { cn } from "@/lib/utils"

interface ChatThinkingTraceProps {
  parts: UIMessage["parts"]
  isStreaming: boolean
}

type ToolLabels = { running: string; done: string; error: string }

const TOOL_LABELS: Record<string, ToolLabels> = {
  propose_cv_draft: {
    running: "Armando borrador de CV…",
    done: "Borrador listo",
    error: "No se pudo armar el borrador",
  },
  compile_cv_pdf: {
    running: "Validando reglas anti-alucinación y compilando PDF…",
    done: "PDF generado",
    error: "Compilación bloqueada por QA",
  },
  suggest_status_change: {
    running: "Sugiriendo actualización en Kanban…",
    done: "Sugerencia lista",
    error: "Error al preparar sugerencia",
  },
}

const DEFAULT_LABELS: ToolLabels = {
  running: "Ejecutando paso…",
  done: "Paso completado",
  error: "Error en herramienta",
}

function isFailedCompile(toolName: string, output: unknown): boolean {
  return (
    toolName === "compile_cv_pdf" &&
    typeof output === "object" &&
    output !== null &&
    (output as { ok?: unknown }).ok === false
  )
}

export function ChatThinkingTrace({ parts, isStreaming }: ChatThinkingTraceProps) {
  const [manualOpen, setManualOpen] = React.useState<boolean | null>(null)

  const reasoningText = parts
    .filter(
      (p): p is Extract<UIMessage["parts"][number], { type: "reasoning" }> =>
        p.type === "reasoning"
    )
    .map((p) => p.text.trim())
    .filter(Boolean)
    .join("\n\n")

  const hasLiveReasoning = parts.some((p) => p.type === "reasoning" && p.state === "streaming")
  const hasText = parts.some((p) => p.type === "text" && p.text.trim().length > 0)
  const toolParts = parts.filter((p) => isToolUIPart(p))
  const isReasoningLive = hasLiveReasoning || (isStreaming && reasoningText.length > 0 && !hasText)
  const open = manualOpen ?? isReasoningLive

  if (!reasoningText && toolParts.length === 0) return null

  return (
    <div className="flex flex-col gap-1.5">
      {reasoningText && (
        <Collapsible open={open} onOpenChange={setManualOpen} className="rounded-lg border bg-muted/30">
          <CollapsibleTrigger
            render={
              <button
                type="button"
                className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs text-muted-foreground transition-colors hover:text-foreground"
              />
            }
          >
            <span className="flex min-w-0 items-center gap-2">
              {isReasoningLive ? (
                <Spinner className="size-3.5 shrink-0 text-primary" />
              ) : (
                <BrainIcon className="size-3.5 shrink-0" aria-hidden="true" />
              )}
              <span className="truncate font-medium">
                {isReasoningLive ? "Pensando…" : "Pensando… (ver análisis)"}
              </span>
            </span>
            <ChevronDownIcon
              className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-180")}
              aria-hidden="true"
            />
          </CollapsibleTrigger>
          <CollapsibleContent className="border-t px-3 py-2.5">
            <p className="max-h-56 overflow-y-auto text-xs leading-relaxed whitespace-pre-wrap text-muted-foreground">
              {reasoningText}
            </p>
          </CollapsibleContent>
        </Collapsible>
      )}

      {toolParts.length > 0 && (
        <ul className="flex flex-col gap-1" aria-label="Pasos del asistente">
          {toolParts.map((part) => {
            const name = getToolName(part)
            const labels = TOOL_LABELS[name] ?? DEFAULT_LABELS
            const failed =
              part.state === "output-error" ||
              (part.state === "output-available" && isFailedCompile(name, part.output))
            const done = part.state === "output-available" && !failed
            const label = failed ? labels.error : done ? labels.done : labels.running

            return (
              <li key={part.toolCallId} className="flex items-center gap-2 px-1 text-xs text-muted-foreground">
                {failed ? (
                  <AlertCircleIcon className="size-3.5 shrink-0 text-destructive" aria-hidden="true" />
                ) : done ? (
                  <CheckCircle2Icon className="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                ) : (
                  <Spinner className="size-3.5 shrink-0 text-primary" />
                )}
                <span className={cn(failed && "text-destructive", done && "text-foreground/85")}>
                  {label}
                </span>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
