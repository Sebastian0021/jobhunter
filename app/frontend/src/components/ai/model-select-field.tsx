import * as React from "react"

import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { AiModelOptionView } from "@/lib/ai-api"

const INHERIT_VALUE = "__inherit__"
const CUSTOM_VALUE = "__custom__"

interface ModelSelectFieldProps {
  id: string
  label: string
  value: string
  onChange: (nextValue: string) => void
  models: AiModelOptionView[]
  loading?: boolean
  allowInherit?: boolean
  inheritLabel?: string
  description?: string
  placeholder?: string
  action?: React.ReactNode
}

export function ModelSelectField({
  id,
  label,
  value,
  onChange,
  models,
  loading = false,
  allowInherit = false,
  inheritLabel = "Usar modelo principal",
  description,
  placeholder = "glm-5.3",
  action,
}: ModelSelectFieldProps) {
  const [manualMode, setManualMode] = React.useState(false)
  const trimmedValue = value.trim()
  const knownIds = React.useMemo(() => new Set(models.map((item) => item.id)), [models])
  const isUnknownValue = trimmedValue !== "" && !knownIds.has(trimmedValue)

  const items = React.useMemo(() => {
    const list: { label: string; value: string }[] = []
    if (allowInherit) {
      list.push({ label: inheritLabel, value: INHERIT_VALUE })
    }
    if (isUnknownValue && !manualMode) {
      list.push({
        label: `${trimmedValue} (actual — no figura en el catálogo)`,
        value: trimmedValue,
      })
    }
    for (const model of models) {
      const displayLabel = model.featured ? `${model.label} (recomendado)` : model.label
      list.push({ label: displayLabel, value: model.id })
    }
    list.push({ label: "Otro modelo (manual)…", value: CUSTOM_VALUE })
    return list
  }, [allowInherit, inheritLabel, isUnknownValue, manualMode, models, trimmedValue])

  const selectValue = manualMode
    ? CUSTOM_VALUE
    : trimmedValue === ""
      ? allowInherit
        ? INHERIT_VALUE
        : CUSTOM_VALUE
      : trimmedValue

  const showManualInput = manualMode || (!allowInherit && trimmedValue === "" && models.length === 0)

  const handleSelectChange = (next: string | null) => {
    if (!next) return
    if (next === CUSTOM_VALUE) {
      setManualMode(true)
      return
    }
    setManualMode(false)
    if (next === INHERIT_VALUE) {
      onChange("")
      return
    }
    onChange(next)
  }

  return (
    <Field>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <FieldLabel htmlFor={id}>{label}</FieldLabel>
        {action}
      </div>
      <Select items={items} value={selectValue} onValueChange={handleSelectChange}>
        <SelectTrigger id={id} className="w-full" disabled={loading && models.length === 0}>
          <SelectValue
            placeholder={loading ? "Cargando modelos disponibles…" : "Elegí un modelo"}
          />
        </SelectTrigger>
        <SelectContent alignItemWithTrigger={false}>
          <SelectGroup>
            {items.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectGroup>
        </SelectContent>
      </Select>
      {showManualInput && (
        <Input
          id={`${id}-custom`}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          aria-label={`${label} (manual)`}
        />
      )}
      {description && <FieldDescription>{description}</FieldDescription>}
    </Field>
  )
}
