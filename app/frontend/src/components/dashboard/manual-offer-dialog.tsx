import * as React from "react"
import { PlusIcon } from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { toast } from "@/components/ui/toast"
import { type JobDetailResponse, type TrackSummary, createManualOffer } from "@/lib/api"

interface ManualOfferDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  userId: string
  tracks: TrackSummary[]
  defaultTrackId: string | null
  onCreated: (created: JobDetailResponse, chosenTrackId: string | null) => Promise<void>
}

const ALL_TRACKS_VALUE = "__all__"

export function ManualOfferDialog({
  open,
  onOpenChange,
  userId,
  tracks,
  defaultTrackId,
  onCreated,
}: ManualOfferDialogProps) {
  const [title, setTitle] = React.useState("")
  const [company, setCompany] = React.useState("")
  const [url, setUrl] = React.useState("")
  const [location, setLocation] = React.useState("")
  const [sourceLabel, setSourceLabel] = React.useState("manual")
  const [trackId, setTrackId] = React.useState<string>(defaultTrackId ?? ALL_TRACKS_VALUE)
  const [description, setDescription] = React.useState("")
  const [submitting, setSubmitting] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)

  const handleOpenChange = (nextOpen: boolean) => {
    if (nextOpen) {
      setTrackId(defaultTrackId ?? ALL_TRACKS_VALUE)
      setError(null)
    }
    onOpenChange(nextOpen)
  }

  const resetForm = () => {
    setTitle("")
    setCompany("")
    setUrl("")
    setLocation("")
    setSourceLabel("manual")
    setDescription("")
    setError(null)
  }

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const trimmedTitle = title.trim()
    const trimmedCompany = company.trim()
    const trimmedUrl = url.trim()

    if (!trimmedTitle || !trimmedCompany || !trimmedUrl) {
      setError("Completá el puesto, la empresa y el enlace de la oferta.")
      return
    }

    setSubmitting(true)
    setError(null)
    try {
      const chosenTrackId = trackId === ALL_TRACKS_VALUE ? null : trackId
      const created = await createManualOffer(userId, {
        title: trimmedTitle,
        company: trimmedCompany,
        url: trimmedUrl,
        location: location.trim() || null,
        source_label: sourceLabel.trim() || "manual",
        track_id: chosenTrackId,
        description: description.trim(),
      })
      toast.add({
        title: "Oferta manual agregada",
        description: `${created.job.title} — ${created.job.company}`,
        type: "success",
      })
      resetForm()
      onOpenChange(false)
      await onCreated(created, chosenTrackId)
    } catch (err) {
      const msg = err instanceof Error ? err.message : "No se pudo guardar la oferta manual."
      setError(msg)
    } finally {
      setSubmitting(false)
    }
  }

  const trackSelectItems = [
    { label: "Todos los perfiles activos", value: ALL_TRACKS_VALUE },
    ...tracks.map((track) => ({
      label: track.display_name,
      value: track.track_id,
    })),
  ]

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>Agregar oferta manual</DialogTitle>
          <DialogDescription>
            Cargá una vacante encontrada por fuera de los conectores automáticos para puntuarla y
            seguirla en tu tablero.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={(event) => void handleSubmit(event)} className="flex flex-col gap-4">
          {error && (
            <Alert variant="destructive">
              <AlertTitle>Revisá los datos</AlertTitle>
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          )}

          <FieldGroup className="gap-3">
            <Field>
              <FieldLabel htmlFor="manual-title">Puesto</FieldLabel>
              <Input
                id="manual-title"
                required
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                placeholder="Ej: Diseñador gráfico senior, Desarrollador backend..."
              />
            </Field>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="manual-company">Empresa</FieldLabel>
                <Input
                  id="manual-company"
                  required
                  value={company}
                  onChange={(event) => setCompany(event.target.value)}
                  placeholder="Nombre de la empresa"
                />
              </Field>

              <Field>
                <FieldLabel htmlFor="manual-location">Ubicación</FieldLabel>
                <Input
                  id="manual-location"
                  value={location}
                  onChange={(event) => setLocation(event.target.value)}
                  placeholder="Ej: Remoto, Ciudad, Híbrido"
                />
              </Field>
            </div>

            <Field>
              <FieldLabel htmlFor="manual-url">Enlace original</FieldLabel>
              <Input
                id="manual-url"
                type="url"
                required
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                placeholder="https://..."
              />
            </Field>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="manual-source">Origen</FieldLabel>
                <Input
                  id="manual-source"
                  value={sourceLabel}
                  onChange={(event) => setSourceLabel(event.target.value)}
                  placeholder="manual"
                />
                <FieldDescription>Etiqueta del portal o referido.</FieldDescription>
              </Field>

              {tracks.length > 0 && (
                <Field>
                  <FieldLabel htmlFor="manual-track">Perfil a evaluar</FieldLabel>
                  <Select
                    items={trackSelectItems}
                    value={trackId}
                    onValueChange={(value) => {
                      if (value) setTrackId(value)
                    }}
                  >
                    <SelectTrigger id="manual-track" className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent alignItemWithTrigger={false}>
                      <SelectGroup>
                        {trackSelectItems.map((item) => (
                          <SelectItem key={item.value} value={item.value}>
                            {item.label}
                          </SelectItem>
                        ))}
                      </SelectGroup>
                    </SelectContent>
                  </Select>
                </Field>
              )}
            </div>

            <Field>
              <FieldLabel htmlFor="manual-description">Descripción y requisitos</FieldLabel>
              <Textarea
                id="manual-description"
                rows={4}
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                placeholder="Pegá el texto de la oferta para calcular su puntaje léxico..."
              />
            </Field>
          </FieldGroup>

          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={submitting}
              onClick={() => onOpenChange(false)}
            >
              Cancelar
            </Button>
            <Button type="submit" disabled={submitting}>
              {submitting ? (
                <Spinner data-icon="inline-start" />
              ) : (
                <PlusIcon data-icon="inline-start" />
              )}
              Guardar oferta
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
