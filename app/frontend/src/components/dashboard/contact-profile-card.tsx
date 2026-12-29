import * as React from "react"
import {
  AlertTriangleIcon,
  LockKeyholeIcon,
  PlusIcon,
  RotateCcwIcon,
  SaveIcon,
  Share2Icon,
  ShieldCheckIcon,
  Trash2Icon,
} from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { toast } from "@/components/ui/toast"
import {
  type SocialNetworkEntry,
  type UserContactProfile,
  fetchUserContact,
  updateUserContact,
} from "@/lib/api"

interface ContactProfileCardProps {
  userId: string
  displayName: string
}

const NETWORK_SUGGESTIONS = [
  "LinkedIn",
  "GitHub",
  "Portfolio",
  "GitLab",
  "X",
  "Behance",
  "Dribbble",
  "YouTube",
  "StackOverflow",
  "ORCID",
  "ResearchGate",
]

function cloneContact(profile: UserContactProfile): UserContactProfile {
  return {
    schema_version: 1,
    full_name: profile.full_name ?? "",
    email: profile.email ?? "",
    phone: profile.phone ?? "",
    location: profile.location ?? "",
    website: profile.website ?? "",
    social_networks: (profile.social_networks ?? []).map((entry) => ({
      network: entry.network ?? "",
      url_or_handle: entry.url_or_handle ?? "",
    })),
  }
}

export function ContactProfileCard({ userId, displayName }: ContactProfileCardProps) {
  const [serverContact, setServerContact] = React.useState<UserContactProfile | null>(null)
  const [draft, setDraft] = React.useState<UserContactProfile | null>(null)
  const [loading, setLoading] = React.useState(true)
  const [saving, setSaving] = React.useState(false)
  const [loadError, setLoadError] = React.useState<string | null>(null)
  const [saveError, setSaveError] = React.useState<string | null>(null)

  const datalistId = React.useId()

  React.useEffect(() => {
    let cancelled = false
    setLoading(true)
    setLoadError(null)
    setSaveError(null)

    fetchUserContact(userId)
      .then((profile) => {
        if (cancelled) return
        setServerContact(profile)
        setDraft(cloneContact(profile))
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setLoadError(
          err instanceof Error
            ? err.message
            : "No se pudieron cargar los datos de contacto locales."
        )
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [userId])

  const dirty = React.useMemo(() => {
    if (!serverContact || !draft) return false
    return JSON.stringify(cloneContact(serverContact)) !== JSON.stringify(draft)
  }, [draft, serverContact])

  const updateField = (
    field: "full_name" | "email" | "phone" | "location" | "website",
    value: string
  ) => {
    setDraft((prev) => (prev ? { ...prev, [field]: value } : prev))
  }

  const updateSocialNetwork = (index: number, patch: Partial<SocialNetworkEntry>) => {
    setDraft((prev) => {
      if (!prev) return prev
      const current = prev.social_networks ?? []
      return {
        ...prev,
        social_networks: current.map((item, idx) =>
          idx === index ? { ...item, ...patch } : item
        ),
      }
    })
  }

  const addSocialNetwork = () => {
    setDraft((prev) => {
      if (!prev) return prev
      return {
        ...prev,
        social_networks: [...(prev.social_networks ?? []), { network: "", url_or_handle: "" }],
      }
    })
  }

  const removeSocialNetwork = (index: number) => {
    setDraft((prev) => {
      if (!prev) return prev
      return {
        ...prev,
        social_networks: (prev.social_networks ?? []).filter((_, idx) => idx !== index),
      }
    })
  }

  const handleReset = () => {
    if (!serverContact) return
    setDraft(cloneContact(serverContact))
    setSaveError(null)
  }

  const handleSave = async () => {
    if (!draft) return

    const rows = draft.social_networks ?? []
    const incompleteIndex = rows.findIndex((row) => {
      const hasNet = row.network.trim().length > 0
      const hasVal = row.url_or_handle.trim().length > 0
      return hasNet !== hasVal
    })

    if (incompleteIndex >= 0) {
      setSaveError(
        `Completá tanto la red como el enlace/usuario en la fila ${incompleteIndex + 1} de Redes, o quitala antes de guardar.`
      )
      return
    }

    const cleanedNetworks: SocialNetworkEntry[] = rows
      .map((row) => ({
        network: row.network.trim(),
        url_or_handle: row.url_or_handle.trim(),
      }))
      .filter((row) => row.network.length > 0 && row.url_or_handle.length > 0)

    const payload: UserContactProfile = {
      schema_version: 1,
      full_name: draft.full_name.trim(),
      email: draft.email.trim(),
      phone: draft.phone.trim(),
      location: draft.location.trim(),
      website: draft.website.trim(),
      social_networks: cleanedNetworks,
    }

    setSaving(true)
    setSaveError(null)
    try {
      const saved = await updateUserContact(userId, payload)
      setServerContact(saved)
      setDraft(cloneContact(saved))
      toast.add({
        title: "Contacto guardado",
        description: "Tus datos personales y redes se guardaron solo en local (contact.yaml).",
        type: "success",
      })
    } catch (err) {
      setSaveError(
        err instanceof Error ? err.message : "No se pudieron guardar los datos de contacto."
      )
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return <Skeleton className="h-56 w-full rounded-xl" />
  }

  if (loadError || !draft) {
    return (
      <Alert variant="destructive">
        <AlertTriangleIcon />
        <AlertTitle>No pudimos cargar los datos de contacto</AlertTitle>
        <AlertDescription>{loadError ?? "No hay datos disponibles."}</AlertDescription>
      </Alert>
    )
  }

  const socialNetworks = draft.social_networks ?? []

  return (
    <Card className="border-primary/25">
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex flex-col gap-1.5">
          <CardTitle className="flex flex-wrap items-center gap-2 text-lg">
            <LockKeyholeIcon className="text-primary" />
            <span>Datos de Contacto y Redes (solo local para el PDF)</span>
            <Badge variant="secondary">
              <ShieldCheckIcon data-icon="inline-start" />
              Nunca se envía a la IA
            </Badge>
            {dirty && <Badge variant="outline">Cambios sin guardar</Badge>}
          </CardTitle>
          <CardDescription>
            Encabezado privado para los CVs PDF de {displayName}. Se almacena aparte en{" "}
            <code className="font-mono text-xs">contact.yaml</code> (permisos 0600) y nunca se
            incluye en prompts ni en <code className="font-mono text-xs">master_facts.yaml</code>.
          </CardDescription>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {dirty && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={handleReset}
              disabled={saving}
            >
              <RotateCcwIcon data-icon="inline-start" />
              Descartar
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            onClick={() => void handleSave()}
            disabled={saving || !dirty}
          >
            {saving ? (
              <Spinner data-icon="inline-start" />
            ) : (
              <SaveIcon data-icon="inline-start" />
            )}
            Guardar contacto
          </Button>
        </div>
      </CardHeader>

      <CardContent className="flex flex-col gap-5">
        {saveError && (
          <Alert variant="destructive">
            <AlertTriangleIcon />
            <AlertTitle>No se pudo guardar el contacto</AlertTitle>
            <AlertDescription>{saveError}</AlertDescription>
          </Alert>
        )}

        <FieldGroup>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field>
              <FieldLabel htmlFor={`contact-fullname-${userId}`}>Nombre completo</FieldLabel>
              <Input
                id={`contact-fullname-${userId}`}
                value={draft.full_name}
                onChange={(event) => updateField("full_name", event.target.value)}
                placeholder="Ej. Tu nombre y apellido"
                autoComplete="name"
              />
            </Field>
            <Field>
              <FieldLabel htmlFor={`contact-email-${userId}`}>Email</FieldLabel>
              <Input
                id={`contact-email-${userId}`}
                type="email"
                value={draft.email}
                onChange={(event) => updateField("email", event.target.value)}
                placeholder="ej. tu@email.com"
                autoComplete="email"
              />
            </Field>
          </div>

          <div className="grid gap-4 sm:grid-cols-3">
            <Field>
              <FieldLabel htmlFor={`contact-phone-${userId}`}>Teléfono</FieldLabel>
              <Input
                id={`contact-phone-${userId}`}
                type="tel"
                value={draft.phone}
                onChange={(event) => updateField("phone", event.target.value)}
                placeholder="ej. +00 123 456 7890"
                autoComplete="tel"
              />
            </Field>
            <Field>
              <FieldLabel htmlFor={`contact-location-${userId}`}>Ubicación</FieldLabel>
              <Input
                id={`contact-location-${userId}`}
                value={draft.location}
                onChange={(event) => updateField("location", event.target.value)}
                placeholder="ej. Ciudad, País"
              />
            </Field>
            <Field>
              <FieldLabel htmlFor={`contact-website-${userId}`}>Sitio Web / Portfolio</FieldLabel>
              <Input
                id={`contact-website-${userId}`}
                type="url"
                value={draft.website}
                onChange={(event) => updateField("website", event.target.value)}
                placeholder="https://..."
                autoComplete="url"
              />
            </Field>
          </div>
        </FieldGroup>

        <Separator />

        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-col gap-0.5">
              <div className="flex items-center gap-2">
                <Share2Icon className="size-4 text-muted-foreground" aria-hidden="true" />
                <span className="text-sm font-medium">Redes y perfiles</span>
                <Badge variant="secondary" className="font-mono">
                  {socialNetworks.length}
                </Badge>
              </div>
              <p className="text-xs text-muted-foreground">
                Se inyectan como enlaces clickeables en el encabezado del PDF (LinkedIn, GitHub,
                Portfolio u otras).
              </p>
            </div>
            <Button type="button" variant="outline" size="sm" onClick={addSocialNetwork}>
              <PlusIcon data-icon="inline-start" />
              Sumar red
            </Button>
          </div>

          <datalist id={datalistId}>
            {NETWORK_SUGGESTIONS.map((name) => (
              <option key={name} value={name} />
            ))}
          </datalist>

          {socialNetworks.length === 0 ? (
            <p className="rounded-lg border border-dashed bg-muted/20 px-3 py-2.5 text-xs text-muted-foreground">
              Sin redes cargadas todavía. Usá &quot;Sumar red&quot; para agregar LinkedIn, GitHub o
              tu portfolio al encabezado del CV.
            </p>
          ) : (
            <div className="flex flex-col gap-3">
              {socialNetworks.map((row, idx) => {
                const halfFilled =
                  (row.network.trim().length > 0) !== (row.url_or_handle.trim().length > 0)
                return (
                  <div
                    key={`social-${idx}`}
                    className="grid items-end gap-3 rounded-lg border bg-muted/15 p-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)_auto]"
                  >
                    <Field data-invalid={halfFilled && !row.network.trim() ? true : undefined}>
                      <FieldLabel htmlFor={`contact-net-name-${userId}-${idx}`}>Red</FieldLabel>
                      <Input
                        id={`contact-net-name-${userId}-${idx}`}
                        list={datalistId}
                        value={row.network}
                        aria-invalid={halfFilled && !row.network.trim() ? true : undefined}
                        onChange={(event) =>
                          updateSocialNetwork(idx, { network: event.target.value })
                        }
                        placeholder="ej. LinkedIn, GitHub, Portfolio"
                      />
                    </Field>
                    <Field
                      data-invalid={halfFilled && !row.url_or_handle.trim() ? true : undefined}
                    >
                      <FieldLabel htmlFor={`contact-net-url-${userId}-${idx}`}>
                        URL o usuario
                      </FieldLabel>
                      <Input
                        id={`contact-net-url-${userId}-${idx}`}
                        value={row.url_or_handle}
                        aria-invalid={halfFilled && !row.url_or_handle.trim() ? true : undefined}
                        onChange={(event) =>
                          updateSocialNetwork(idx, { url_or_handle: event.target.value })
                        }
                        placeholder="https://... o tu-usuario"
                      />
                    </Field>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label={`Quitar red ${row.network || idx + 1}`}
                      onClick={() => removeSocialNetwork(idx)}
                    >
                      <Trash2Icon />
                    </Button>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </CardContent>

      <CardFooter className="flex flex-wrap items-center justify-between gap-3 border-t pt-4">
        <p className="text-xs text-muted-foreground">
          {dirty
            ? "Cambios pendientes en tus datos de contacto locales."
            : "Sincronizado con contact.yaml (aislado de Mi Carrera y de la IA)."}
        </p>
        <Button
          type="button"
          size="sm"
          onClick={() => void handleSave()}
          disabled={saving || !dirty}
        >
          {saving ? (
            <Spinner data-icon="inline-start" />
          ) : (
            <SaveIcon data-icon="inline-start" />
          )}
          Guardar contacto
        </Button>
      </CardFooter>
    </Card>
  )
}
