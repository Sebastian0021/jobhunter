import { Trash2Icon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"

interface AiApiKeyFieldProps {
  hasApiKey: boolean
  apiKeyMasked: string
  value: string
  clearApiKey: boolean
  onChangeValue: (next: string) => void
  onChangeClear: (next: boolean) => void
}

export function AiApiKeyField({
  hasApiKey,
  apiKeyMasked,
  value,
  clearApiKey,
  onChangeValue,
  onChangeClear,
}: AiApiKeyFieldProps) {
  return (
    <Field>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <FieldLabel htmlFor="ai-api-key">API Key</FieldLabel>
        {hasApiKey && !clearApiKey && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <span>
              Clave guardada (<code className="font-mono">{apiKeyMasked}</code>)
            </span>
            <Button
              type="button"
              size="xs"
              variant="outline"
              onClick={() => {
                onChangeClear(true)
                onChangeValue("")
              }}
            >
              <Trash2Icon data-icon="inline-start" />
              Borrar clave
            </Button>
          </div>
        )}
        {hasApiKey && clearApiKey && (
          <div className="flex items-center gap-2 text-xs text-destructive">
            <span>Se borrará al guardar</span>
            <Button
              type="button"
              size="xs"
              variant="ghost"
              onClick={() => onChangeClear(false)}
            >
              Deshacer
            </Button>
          </div>
        )}
      </div>
      <Input
        id="ai-api-key"
        type="password"
        autoComplete="new-password"
        value={value}
        onChange={(e) => {
          const next = e.target.value
          onChangeValue(next)
          if (next) onChangeClear(false)
        }}
        placeholder={
          hasApiKey && !clearApiKey
            ? "Dejá vacío para conservar la clave guardada"
            : "Pegá tu API Key (opcional en localhost)"
        }
      />
    </Field>
  )
}
