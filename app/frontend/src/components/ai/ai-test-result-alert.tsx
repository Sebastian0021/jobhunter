import { AlertCircleIcon, CheckCircle2Icon } from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import type { AiConnectionTestResult } from "@/lib/ai-api"

interface AiTestResultAlertProps {
  result: AiConnectionTestResult
}

export function AiTestResultAlert({ result }: AiTestResultAlertProps) {
  if (result.ok) {
    return (
      <Alert className="border-emerald-500/40 bg-emerald-500/10">
        <CheckCircle2Icon className="text-emerald-600" />
        <AlertTitle>Conexión verificada ({result.latency_ms} ms)</AlertTitle>
        <AlertDescription className="flex flex-col gap-0.5">
          <span>
            Modelo: <code className="font-mono text-xs">{result.model_used}</code>
          </span>
          {result.reply_preview && <span>Respuesta: {result.reply_preview}</span>}
        </AlertDescription>
      </Alert>
    )
  }

  return (
    <Alert variant="destructive">
      <AlertCircleIcon />
      <AlertTitle>Falló la prueba de conexión</AlertTitle>
      <AlertDescription>
        {result.error_detail || "El proveedor no respondió correctamente."}
      </AlertDescription>
    </Alert>
  )
}
