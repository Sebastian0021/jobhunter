import * as React from "react"
import { AlertTriangleIcon, PlusIcon, XIcon } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"

export interface ChipListEditorProps {
  id: string
  label: string
  description: string
  placeholder: string
  values: string[]
  variant?: "secondary" | "outline" | "destructive"
  onChange: (next: string[]) => void
}

export function ChipListEditor({
  id,
  label,
  description,
  placeholder,
  values,
  variant = "secondary",
  onChange,
}: ChipListEditorProps) {
  const [draft, setDraft] = React.useState("")
  const [duplicateNotice, setDuplicateNotice] = React.useState<string | null>(null)

  const handleAdd = () => {
    const trimmed = draft.trim()
    if (!trimmed) return
    const existing = values.find((item) => item.toLowerCase() === trimmed.toLowerCase())
    if (existing) {
      setDuplicateNotice(
        `Ya está agregada como «${existing}» (no distingue mayúsculas ni minúsculas).`
      )
      return
    }
    setDuplicateNotice(null)
    onChange([...values, trimmed])
    setDraft("")
  }

  return (
    <Field>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <FieldDescription>{description}</FieldDescription>
      <div className="flex gap-2">
        <Input
          id={id}
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value)
            if (duplicateNotice) setDuplicateNotice(null)
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault()
              handleAdd()
            }
          }}
          placeholder={placeholder}
        />
        <Button type="button" variant="outline" onClick={handleAdd}>
          <PlusIcon data-icon="inline-start" />
          Agregar
        </Button>
      </div>
      {duplicateNotice && (
        <p
          role="status"
          aria-live="polite"
          className="flex items-center gap-1.5 text-xs text-amber-700 dark:text-amber-400"
        >
          <AlertTriangleIcon className="size-3.5 shrink-0" aria-hidden="true" />
          <span>{duplicateNotice}</span>
        </p>
      )}
      {values.length > 0 && (
        <div className="flex flex-wrap gap-1.5 pt-1">
          {values.map((item) => (
            <Badge key={item} variant={variant}>
              <span>{item}</span>
              <button
                type="button"
                aria-label={`Quitar ${item}`}
                onClick={() => {
                  setDuplicateNotice(null)
                  onChange(values.filter((v) => v !== item))
                }}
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
