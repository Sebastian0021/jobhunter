import * as React from "react"
import {
  AlertCircleIcon,
  ArrowRightIcon,
  ArrowUpCircleIcon,
  CheckCircle2Icon,
  RefreshCwIcon,
  RotateCwIcon,
  ShieldAlertIcon,
} from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { toast } from "@/components/ui/toast"
import {
  ApiError,
  type UpdateCheckView,
  type UpdateStatusView,
  applySystemUpdate,
  checkSystemUpdates,
  fetchHealth,
  fetchSystemUpdateStatus,
} from "@/lib/api"

interface UpdateDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCheckCompleted?: (result: UpdateCheckView) => void
}

const POLL_INTERVAL_MS = 1500
const RELOAD_DELAY_MS = 800

function renderInlineMarkdown(text: string): React.ReactNode[] {
  const tokens = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g)
  return tokens.map((token, idx) => {
    if (token.startsWith("**") && token.endsWith("**") && token.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-foreground">
          {token.slice(2, -2)}
        </strong>
      )
    }
    if (token.startsWith("`") && token.endsWith("`") && token.length > 2) {
      return (
        <code
          key={idx}
          className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground"
        >
          {token.slice(1, -1)}
        </code>
      )
    }
    return <React.Fragment key={idx}>{token}</React.Fragment>
  })
}

function ChangelogNotes({ markdown }: { markdown: string }) {
  const blocks = React.useMemo(() => {
    const lines = markdown.split(/\r?\n/)
    const nodes: React.ReactNode[] = []
    let bulletBuffer: string[] = []

    const flushBullets = (keyPrefix: string) => {
      if (bulletBuffer.length === 0) return
      const items = bulletBuffer
      bulletBuffer = []
      nodes.push(
        <ul key={`${keyPrefix}-ul`} className="flex list-disc flex-col gap-1 pl-5 text-sm">
          {items.map((item, idx) => (
            <li key={idx} className="text-muted-foreground">
              {renderInlineMarkdown(item)}
            </li>
          ))}
        </ul>
      )
    }

    lines.forEach((rawLine, index) => {
      const line = rawLine.trim()
      if (!line) {
        flushBullets(`empty-${index}`)
        return
      }
      if (line.startsWith("### ")) {
        flushBullets(`h3-${index}`)
        nodes.push(
          <h4 key={`h3-${index}`} className="pt-1 text-xs font-semibold text-foreground">
            {line.slice(4).trim()}
          </h4>
        )
        return
      }
      if (line.startsWith("## ")) {
        flushBullets(`h2-${index}`)
        nodes.push(
          <h3 key={`h2-${index}`} className="font-heading text-sm font-semibold text-foreground">
            {line.slice(3).trim()}
          </h3>
        )
        return
      }
      if (line.startsWith("- ") || line.startsWith("* ")) {
        bulletBuffer.push(line.slice(2).trim())
        return
      }
      flushBullets(`p-${index}`)
      nodes.push(
        <p key={`p-${index}`} className="text-sm text-muted-foreground">
          {renderInlineMarkdown(line)}
        </p>
      )
    })

    flushBullets("end")
    return nodes
  }, [markdown])

  if (blocks.length === 0) {
    return (
      <p className="text-xs text-muted-foreground">
        Esta versión no incluye notas detalladas en <code className="font-mono">CHANGELOG.md</code>.
      </p>
    )
  }

  return <div className="flex flex-col gap-2">{blocks}</div>
}

function semverBadgeProps(kind: UpdateCheckView["update_kind"]): {
  label: string
  variant: "default" | "secondary" | "destructive" | "outline"
} {
  switch (kind) {
    case "patch":
      return { label: "PATCH · Corrección", variant: "secondary" }
    case "minor":
      return { label: "MINOR · Mejora", variant: "default" }
    case "major":
      return { label: "MAJOR · Cambio mayor", variant: "destructive" }
    default:
      return { label: "Al día", variant: "outline" }
  }
}

export function UpdateDialog({ open, onOpenChange, onCheckCompleted }: UpdateDialogProps) {
  const [checking, setChecking] = React.useState(false)
  const [checkError, setCheckError] = React.useState<string | null>(null)
  const [checkResult, setCheckResult] = React.useState<UpdateCheckView | null>(null)
  const [allowMajorConfirmed, setAllowMajorConfirmed] = React.useState(false)

  const [startingApply, setStartingApply] = React.useState(false)
  const [applyError, setApplyError] = React.useState<string | null>(null)
  const [jobStatus, setJobStatus] = React.useState<UpdateStatusView | null>(null)
  const [waitingForRestart, setWaitingForRestart] = React.useState(false)
  const [reloadScheduled, setReloadScheduled] = React.useState(false)

  const logViewportRef = React.useRef<HTMLPreElement | null>(null)
  const onCheckCompletedRef = React.useRef(onCheckCompleted)
  onCheckCompletedRef.current = onCheckCompleted

  const targetVersion = jobStatus?.target_version ?? checkResult?.target_version ?? null
  const isJobRunning = jobStatus?.status === "running"
  const isRestartPhase = waitingForRestart || jobStatus?.status === "restarting"
  const isJobCompleted = jobStatus?.status === "completed" || reloadScheduled
  const isJobError = jobStatus?.status === "error" && !waitingForRestart
  const isActiveProgress = isJobRunning || isRestartPhase || isJobCompleted || isJobError

  const runCheck = React.useCallback(async () => {
    setChecking(true)
    setCheckError(null)
    setApplyError(null)
    setAllowMajorConfirmed(false)
    setWaitingForRestart(false)
    setReloadScheduled(false)

    try {
      const currentStatus = await fetchSystemUpdateStatus().catch(() => null)
      if (currentStatus && (currentStatus.status === "running" || currentStatus.status === "restarting")) {
        setJobStatus(currentStatus)
        if (currentStatus.status === "restarting") {
          setWaitingForRestart(true)
        }
        setChecking(false)
        return
      }

      setJobStatus(null)
      const result = await checkSystemUpdates()
      setCheckResult(result)
      onCheckCompletedRef.current?.(result)
    } catch (err) {
      setCheckError(
        err instanceof Error ? err.message : "No se pudo consultar si hay actualizaciones."
      )
    } finally {
      setChecking(false)
    }
  }, [])

  React.useEffect(() => {
    if (!open) return
    void runCheck()
  }, [open, runCheck])

  React.useEffect(() => {
    const el = logViewportRef.current
    if (el) {
      el.scrollTop = el.scrollHeight
    }
  }, [jobStatus?.log_tail])

  const triggerReload = React.useCallback(() => {
    setReloadScheduled(true)
    window.setTimeout(() => {
      window.location.reload()
    }, RELOAD_DELAY_MS)
  }, [])

  // Poll update status while running (not yet in health-wait phase)
  React.useEffect(() => {
    if (!open || !jobStatus || jobStatus.status !== "running" || waitingForRestart || reloadScheduled) {
      return
    }
    let cancelled = false
    const timer = window.setInterval(async () => {
      try {
        const next = await fetchSystemUpdateStatus()
        if (cancelled) return
        setJobStatus(next)
        if (next.status === "restarting") {
          setWaitingForRestart(true)
        } else if (next.status === "completed") {
          try {
            const health = await fetchHealth()
            if (!cancelled && (!next.target_version || health.version === next.target_version)) {
              triggerReload()
            } else if (!cancelled) {
              setWaitingForRestart(true)
            }
          } catch {
            if (!cancelled) setWaitingForRestart(true)
          }
        }
      } catch (err) {
        if (cancelled) return
        // A network error while running usually means the backend started restarting.
        if (!(err instanceof ApiError)) {
          setWaitingForRestart(true)
        }
      }
    }, POLL_INTERVAL_MS)

    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [jobStatus, open, reloadScheduled, triggerReload, waitingForRestart])

  // Poll /health during restart until version === targetVersion
  React.useEffect(() => {
    if (!open || !waitingForRestart || reloadScheduled) return
    let cancelled = false
    const timer = window.setInterval(async () => {
      try {
        const health = await fetchHealth()
        if (cancelled) return
        const latestStatus = await fetchSystemUpdateStatus().catch(() => null)
        if (cancelled) return
        if (latestStatus) {
          setJobStatus(latestStatus)
          if (latestStatus.status === "error") {
            setWaitingForRestart(false)
            return
          }
        }
        const expected = latestStatus?.target_version ?? targetVersion
        if (
          (expected && health.version === expected) ||
          (!expected && latestStatus?.status === "completed")
        ) {
          setWaitingForRestart(false)
          triggerReload()
        }
      } catch {
        // Server still restarting; keep polling /health quietly.
      }
    }, POLL_INTERVAL_MS)

    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [open, reloadScheduled, targetVersion, triggerReload, waitingForRestart])

  const handleApply = async () => {
    if (!checkResult) return
    setStartingApply(true)
    setApplyError(null)
    try {
      const started = await applySystemUpdate(
        checkResult.requires_major_confirm ? allowMajorConfirmed : false
      )
      setJobStatus(started)
      if (started.status === "restarting") {
        setWaitingForRestart(true)
      }
      toast.add({
        title: "Actualización iniciada",
        description: `Actualizando a v${checkResult.target_version}…`,
        type: "info",
      })
    } catch (err) {
      setApplyError(
        err instanceof Error ? err.message : "No se pudo iniciar la actualización."
      )
    } finally {
      setStartingApply(false)
    }
  }

  const semverInfo = checkResult ? semverBadgeProps(checkResult.update_kind) : null
  const isCheckRemoteError = Boolean(
    checkResult &&
      !checkResult.update_available &&
      checkResult.block_reason &&
      (checkResult.block_reason.toLowerCase().includes("no se pudo") ||
        checkResult.block_reason.toLowerCase().includes("tiempo agotado"))
  )
  const canClickApply =
    Boolean(checkResult?.update_available) &&
    Boolean(checkResult?.can_apply) &&
    (!checkResult?.requires_major_confirm || allowMajorConfirmed) &&
    !startingApply &&
    !isActiveProgress

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>Actualizaciones del sistema</DialogTitle>
          <DialogDescription>
            Comprobá si hay una nueva versión en GitHub y aplicala con respaldo automático y
            reinicio seguro.
          </DialogDescription>
        </DialogHeader>

        {checking && (
          <div className="flex flex-col gap-3 py-2">
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Spinner />
              <span>Consultando repositorio remoto y notas de versión…</span>
            </div>
            <Skeleton className="h-16 w-full" />
            <Skeleton className="h-28 w-full" />
          </div>
        )}

        {!checking && checkError && !isActiveProgress && (
          <Alert variant="destructive">
            <AlertCircleIcon />
            <AlertTitle>No se pudo comprobar actualizaciones</AlertTitle>
            <AlertDescription>{checkError}</AlertDescription>
          </Alert>
        )}

        {!checking && isActiveProgress && (
          <div className="flex flex-col gap-3">
            {isRestartPhase && !reloadScheduled && (
              <Alert>
                <Spinner />
                <AlertTitle>Reiniciando servidor…</AlertTitle>
                <AlertDescription>
                  job-hunter está reiniciando los servicios
                  {targetVersion ? ` para activar v${targetVersion}` : ""}. Esta ventana se
                  recargará automáticamente apenas el servidor responda.
                </AlertDescription>
              </Alert>
            )}

            {isJobRunning && !isRestartPhase && (
              <Alert>
                <Spinner />
                <AlertTitle>Actualización en curso</AlertTitle>
                <AlertDescription>
                  Aplicando cambios{targetVersion ? ` hacia v${targetVersion}` : ""}, respaldando
                  SQLite y compilando el panel. No cierres el servidor manualmente.
                </AlertDescription>
              </Alert>
            )}

            {isJobCompleted && (
              <Alert>
                <CheckCircle2Icon />
                <AlertTitle>Actualización completada</AlertTitle>
                <AlertDescription>
                  {targetVersion
                    ? `La versión v${targetVersion} ya está activa. Recargando la página…`
                    : "El sistema se actualizó correctamente. Recargando la página…"}
                </AlertDescription>
              </Alert>
            )}

            {isJobError && (
              <Alert variant="destructive">
                <AlertCircleIcon />
                <AlertTitle>No se pudo completar la actualización</AlertTitle>
                <AlertDescription>
                  {jobStatus?.error_message ||
                    "Ocurrió un error durante la actualización. Revisá el registro abajo."}
                </AlertDescription>
              </Alert>
            )}

            {jobStatus?.log_tail && (
              <div className="flex flex-col gap-1.5">
                <span className="text-xs font-medium text-muted-foreground">
                  Registro de actualización
                </span>
                <pre
                  ref={logViewportRef}
                  className="max-h-52 overflow-y-auto rounded-lg border bg-muted/50 p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap text-foreground"
                >
                  {jobStatus.log_tail}
                </pre>
              </div>
            )}
          </div>
        )}

        {!checking && !isActiveProgress && checkResult && (
          <div className="flex flex-col gap-4">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-muted/35 px-4 py-3">
              <div className="flex items-center gap-3">
                <div className="flex flex-col">
                  <span className="text-xs text-muted-foreground">Instalada</span>
                  <span className="font-mono text-sm font-semibold text-foreground">
                    v{checkResult.current_version}
                  </span>
                  <span className="font-mono text-xs text-muted-foreground">
                    {checkResult.current_commit}
                  </span>
                </div>

                <ArrowRightIcon className="size-4 text-muted-foreground" aria-hidden="true" />

                <div className="flex flex-col">
                  <span className="text-xs text-muted-foreground">
                    Disponible ({checkResult.remote}/{checkResult.branch})
                  </span>
                  <span className="font-mono text-sm font-semibold text-foreground">
                    v{checkResult.target_version}
                  </span>
                  <span className="font-mono text-xs text-muted-foreground">
                    {checkResult.target_commit}
                  </span>
                </div>
              </div>

              {semverInfo && <Badge variant={semverInfo.variant}>{semverInfo.label}</Badge>}
            </div>

            {!checkResult.update_available && (
              <Alert variant={isCheckRemoteError ? "destructive" : "default"}>
                {isCheckRemoteError ? <AlertCircleIcon /> : <CheckCircle2Icon />}
                <AlertTitle>
                  {isCheckRemoteError
                    ? "No se pudo consultar el repositorio remoto"
                    : "Sin actualizaciones pendientes"}
                </AlertTitle>
                <AlertDescription>
                  {checkResult.block_reason ||
                    `Ya estás usando la versión más reciente (v${checkResult.current_version}).`}
                </AlertDescription>
              </Alert>
            )}

            {checkResult.update_available && (
              <>
                <div className="flex flex-col gap-2">
                  <span className="text-xs font-medium text-muted-foreground">
                    Notas de versión (v{checkResult.target_version})
                  </span>
                  <div className="max-h-56 overflow-y-auto rounded-lg border bg-muted/25 p-3.5">
                    <ChangelogNotes markdown={checkResult.changelog_notes} />
                  </div>
                </div>

                {!checkResult.can_apply && checkResult.block_reason && (
                  <Alert variant="destructive">
                    <AlertCircleIcon />
                    <AlertTitle>Actualización bloqueada temporalmente</AlertTitle>
                    <AlertDescription>{checkResult.block_reason}</AlertDescription>
                  </Alert>
                )}

                {checkResult.can_apply && checkResult.requires_major_confirm && (
                  <>
                    <Separator />
                    <Alert variant="destructive">
                      <ShieldAlertIcon />
                      <AlertTitle>Confirmación requerida para salto MAJOR</AlertTitle>
                      <AlertDescription>
                        Esta actualización incluye cambios de versión mayor (v
                        {checkResult.current_version} → v{checkResult.target_version}). Revisá las
                        notas de versión antes de continuar.
                      </AlertDescription>
                    </Alert>
                    <Field orientation="horizontal">
                      <Switch
                        id="confirm-major-update"
                        checked={allowMajorConfirmed}
                        onCheckedChange={setAllowMajorConfirmed}
                      />
                      <div className="flex flex-col gap-0.5">
                        <FieldLabel htmlFor="confirm-major-update">
                          Entiendo que es un cambio MAJOR y quiero actualizar igual
                        </FieldLabel>
                        <FieldDescription>
                          Se creará un respaldo online de SQLite antes de aplicar los cambios.
                        </FieldDescription>
                      </div>
                    </Field>
                  </>
                )}
              </>
            )}

            {applyError && (
              <Alert variant="destructive">
                <AlertCircleIcon />
                <AlertTitle>No se pudo iniciar la actualización</AlertTitle>
                <AlertDescription>{applyError}</AlertDescription>
              </Alert>
            )}
          </div>
        )}

        <DialogFooter>
          {(isRestartPhase || isJobCompleted) && (
            <Button
              type="button"
              variant="outline"
              onClick={() => window.location.reload()}
            >
              <RotateCwIcon data-icon="inline-start" />
              Recargar página
            </Button>
          )}

          {(!isActiveProgress || isJobError) && (
            <Button
              type="button"
              variant="outline"
              disabled={checking || startingApply}
              onClick={() => void runCheck()}
            >
              <RefreshCwIcon data-icon="inline-start" />
              Comprobar de nuevo
            </Button>
          )}

          <Button
            type="button"
            variant="ghost"
            disabled={startingApply}
            onClick={() => onOpenChange(false)}
          >
            Cerrar
          </Button>

          {!isActiveProgress && checkResult?.update_available && (
            <Button type="button" disabled={!canClickApply} onClick={() => void handleApply()}>
              {startingApply ? (
                <Spinner data-icon="inline-start" />
              ) : (
                <ArrowUpCircleIcon data-icon="inline-start" />
              )}
              Actualizar y reiniciar ahora
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
