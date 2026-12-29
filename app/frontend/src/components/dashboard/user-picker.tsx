import * as React from "react"
import {
  BriefcaseBusinessIcon,
  BriefcaseIcon,
  FileTextIcon,
  MessageCircleIcon,
  PlusIcon,
  RefreshCwIcon,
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
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Skeleton } from "@/components/ui/skeleton"
import type { UserSummary } from "@/lib/api"

interface UserPickerProps {
  users: UserSummary[]
  loading: boolean
  error: string | null
  onSelectUser: (userId: string) => void
  onRetry: () => void
}

function getInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean)
  if (parts.length === 0) return "?"
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase()
  return `${parts[0][0] ?? ""}${parts[parts.length - 1][0] ?? ""}`.toUpperCase()
}

export function UserPicker({
  users,
  loading,
  error,
  onSelectUser,
  onRetry,
}: UserPickerProps) {
  const [newUserDialogOpen, setNewUserDialogOpen] = React.useState(false)

  return (
    <div className="flex min-h-svh flex-col items-center justify-center bg-background px-4 py-12 sm:px-6">
      <div className="flex w-full max-w-4xl flex-col gap-8">
        <header className="flex flex-col items-center gap-3 text-center">
          <div className="flex size-12 items-center justify-center rounded-xl bg-primary text-primary-foreground">
            <BriefcaseBusinessIcon className="size-6" aria-hidden="true" />
          </div>
          <div className="flex flex-col gap-1.5">
            <h1 className="font-heading text-3xl font-semibold tracking-tight text-foreground sm:text-4xl">
              ¿Quién sos?
            </h1>
            <p className="max-w-[56ch] text-sm text-muted-foreground sm:text-base">
              Elegí tu espacio para ver tus perfiles de búsqueda, ofertas filtradas y seguimiento de
              postulaciones.
            </p>
          </div>
        </header>

        {error && (
          <Alert variant="destructive">
            <AlertTitle>No pudimos cargar los usuarios</AlertTitle>
            <AlertDescription className="flex flex-wrap items-center justify-between gap-3">
              <span>{error}</span>
              <Button size="sm" variant="outline" onClick={onRetry}>
                <RefreshCwIcon data-icon="inline-start" />
                Reintentar
              </Button>
            </AlertDescription>
          </Alert>
        )}

        {loading ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            <Skeleton className="h-44 w-full rounded-xl" />
            <Skeleton className="h-44 w-full rounded-xl" />
            <Skeleton className="h-44 w-full rounded-xl" />
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {users.map((user) => (
              <button
                key={user.user_id}
                type="button"
                onClick={() => onSelectUser(user.user_id)}
                className="group text-left outline-none focus-visible:ring-3 focus-visible:ring-ring/50 rounded-xl"
              >
                <Card className="h-full transition-colors group-hover:border-primary/60 group-hover:bg-accent/30">
                  <CardHeader>
                    <div className="flex items-center gap-3">
                      <div className="flex size-11 shrink-0 items-center justify-center rounded-full bg-primary/12 font-heading text-base font-semibold text-primary">
                        {getInitials(user.display_name)}
                      </div>
                      <div className="flex min-w-0 flex-1 flex-col">
                        <CardTitle className="truncate text-lg">{user.display_name}</CardTitle>
                        <CardDescription className="truncate font-mono text-xs">
                          @{user.user_id}
                        </CardDescription>
                      </div>
                    </div>
                  </CardHeader>

                  <CardContent className="flex flex-wrap items-center gap-1.5">
                    <Badge variant="secondary">
                      <BriefcaseIcon data-icon="inline-start" />
                      {user.active_tracks_count}{" "}
                      {user.active_tracks_count === 1 ? "perfil activo" : "perfiles activos"}
                    </Badge>
                    <Badge variant="outline" className="font-mono">
                      {user.matched_jobs_count}{" "}
                      {user.matched_jobs_count === 1 ? "oferta" : "ofertas"}
                    </Badge>
                    {user.cv_enabled && (
                      <Badge variant="outline">
                        <FileTextIcon data-icon="inline-start" />
                        CV PDF
                      </Badge>
                    )}
                  </CardContent>

                  <CardFooter className="justify-between text-xs text-muted-foreground">
                    <span>
                      {user.applications_count}{" "}
                      {user.applications_count === 1 ? "postulación" : "postulaciones"}
                    </span>
                    <span className="font-medium text-primary">Entrar</span>
                  </CardFooter>
                </Card>
              </button>
            ))}

            <button
              type="button"
              onClick={() => setNewUserDialogOpen(true)}
              className="group text-left outline-none focus-visible:ring-3 focus-visible:ring-ring/50 rounded-xl"
            >
              <Card className="h-full border-dashed bg-muted/20 transition-colors group-hover:border-primary/50 group-hover:bg-muted/40">
                <CardHeader>
                  <div className="flex items-center gap-3">
                    <div className="flex size-11 shrink-0 items-center justify-center rounded-full border border-dashed bg-background text-muted-foreground group-hover:text-foreground">
                      <PlusIcon className="size-5" aria-hidden="true" />
                    </div>
                    <div className="flex min-w-0 flex-1 flex-col">
                      <CardTitle className="text-lg">Nuevo usuario</CardTitle>
                      <CardDescription>Alta guiada con Hermes</CardDescription>
                    </div>
                  </div>
                </CardHeader>
                <CardContent>
                  <p className="text-xs leading-relaxed text-muted-foreground">
                    Para dar de alta un nuevo usuario, hablá con Hermes por Telegram.
                  </p>
                </CardContent>
                <CardFooter className="text-xs text-muted-foreground">
                  <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                    <MessageCircleIcon className="size-3.5" aria-hidden="true" />
                    Cómo empezar
                  </span>
                </CardFooter>
              </Card>
            </button>
          </div>
        )}
      </div>

      <Dialog open={newUserDialogOpen} onOpenChange={setNewUserDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Sumar un nuevo usuario</DialogTitle>
            <DialogDescription>
              Para dar de alta un nuevo usuario, hablá con Hermes por Telegram.
            </DialogDescription>
          </DialogHeader>

          <div className="flex flex-col gap-3 text-sm leading-relaxed text-muted-foreground">
            <p>
              Hermes te va a hacer unas preguntas cortas sobre qué puestos buscás, en qué zonas y
              qué palabras clave importan, y va a crear tu carpeta y tus perfiles automáticamente.
            </p>
            <p>
              Apenas termine, volvé a esta pantalla y actualizá para elegir tu nuevo usuario sin
              tocar archivos a mano.
            </p>
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={() => setNewUserDialogOpen(false)}>
              Entendido
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
