import * as React from "react"
import { PlusIcon, XIcon } from "lucide-react"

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

  const handleAdd = () => {
    const trimmed = draft.trim()
    if (!trimmed) return
    if (values.some((item) => item.toLowerCase() === trimmed.toLowerCase())) {
      setDraft("")
      return
    }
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
          onChange={(event) => setDraft(event.target.value)}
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
      {values.length > 0 && (
        <div className="flex flex-wrap gap-1.5 pt-1">
          {values.map((item) => (
            <Badge key={item} variant={variant}>
              <span>{item}</span>
              <button
                type="button"
                aria-label={`Quitar ${item}`}
                onClick={() => onChange(values.filter((v) => v !== item))}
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
