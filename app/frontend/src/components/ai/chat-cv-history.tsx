import * as React from "react"
import { AlertTriangleIcon, FileDownIcon, FileTextIcon, StarIcon } from "lucide-react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { toast } from "@/components/ui/toast"
import { formatShortDate } from "@/lib/format"
import {
  type CompiledCvHistoryItem,
  type OfferChatScope,
  getOfferCvVersionPdfUrl,
  setPrimaryOfferCvVersion,
} from "@/lib/offer-chat-api"

interface ChatCvHistoryProps {
  scope: OfferChatScope
  items: CompiledCvHistoryItem[]
  onUpdated: () => Promise<void>
}

export function ChatCvHistory({ scope, items, onUpdated }: ChatCvHistoryProps) {
  const [promotingId, setPromotingId] = React.useState<number | null>(null)
  const [error, setError] = React.useState<string | null>(null)

  const handleSetPrimary = async (versionId: number) => {
    setPromotingId(versionId)
    setError(null)
    try {
      await setPrimaryOfferCvVersion(scope.userId, scope.jobId, scope.trackId, versionId)
      toast.add({ title: `Versión #${versionId} fijada como primaria`, type: "success" })
      await onUpdated()
    } catch (err) {
      setError(err instanceof Error ? err.message : "No se pudo cambiar la versión primaria.")
    } finally {
      setPromotingId(null)
    }
  }

  if (items.length === 0) {
    return (
      <Empty className="py-10">
        <EmptyHeader>
          <EmptyMedia variant="icon"><FileTextIcon /></EmptyMedia>
          <EmptyTitle>Sin versiones compiladas todavía</EmptyTitle>
          <EmptyDescription>
            Pedile al asistente un borrador y compilá el PDF para guardar versiones comparables acá.
          </EmptyDescription>
        </EmptyHeader>
      </Empty>
    )
  }

  return (
    <div className="flex flex-col gap-2.5">
      {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
      {items.map((item) => {
        const pdfUrl =
          item.pdf_url || getOfferCvVersionPdfUrl(scope.userId, scope.jobId, scope.trackId, item.id)
        const warnCount = item.qa_warnings.length
        return (
          <div key={item.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-card p-3">
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <div className="flex flex-wrap items-center gap-1.5">
                <Badge variant="outline" className="font-mono">{item.language.toUpperCase()}</Badge>
                <span className="font-mono text-xs text-muted-foreground">
                  v{item.id} · {formatShortDate(item.created_at)}
                </span>
                {item.is_primary && (
                  <Badge variant="default"><StarIcon data-icon="inline-start" />Primario</Badge>
                )}
                {warnCount > 0 && (
                  <Badge variant="secondary">
                    <AlertTriangleIcon data-icon="inline-start" />
                    {warnCount} {warnCount === 1 ? "aviso" : "avisos"}
                  </Badge>
                )}
              </div>
              {item.draft.headline && (
                <p className="truncate text-xs text-muted-foreground">{item.draft.headline}</p>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <Button size="xs" variant="outline" render={<a href={pdfUrl} target="_blank" rel="noreferrer" />} nativeButton={false}>
                <FileDownIcon data-icon="inline-start" />Descargar
              </Button>
              {!item.is_primary && (
                <Button
                  type="button"
                  size="xs"
                  variant="secondary"
                  disabled={promotingId !== null}
                  onClick={() => void handleSetPrimary(item.id)}
                >
                  {promotingId === item.id ? <Spinner data-icon="inline-start" /> : <StarIcon data-icon="inline-start" />}
                  Usar como primario
                </Button>
              )}
            </div>
          </div>
        )
      })}
    </div>
  )
}
