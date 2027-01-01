import * as React from "react"
import { useChat } from "@ai-sdk/react"
import { DefaultChatTransport, getToolName, isToolUIPart, type UIMessage } from "ai"
import { BotIcon, HistoryIcon, RotateCcwIcon, SendIcon, SettingsIcon, ShieldAlertIcon, SquareIcon } from "lucide-react"
import Markdown from "react-markdown"

import { AiSettingsDialog } from "@/components/ai/ai-settings-dialog"
import { ChatCvHistory } from "@/components/ai/chat-cv-history"
import { ChatDraftCard } from "@/components/ai/chat-draft-card"
import { ChatThinkingTrace } from "@/components/ai/chat-thinking-trace"
import { ChatCompiledPdfCard, ChatStatusSuggestionCard } from "@/components/ai/chat-tool-cards"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupTextarea } from "@/components/ui/input-group"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { Skeleton } from "@/components/ui/skeleton"
import { Spinner } from "@/components/ui/spinner"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { toast } from "@/components/ui/toast"
import { ApiError } from "@/lib/api"
import {
  type CompileCvPdfToolOutput, type CompiledCvHistoryItem, type OfferChatMode,
  type OfferChatScope, type OfferCvLanguage, type ProposeCvDraftToolOutput,
  type SuggestStatusChangeToolOutput, checkedChatFetch, clearOfferChat, fetchOfferChatState,
  fetchOfferCvHistory, getOfferChatStreamUrl, hydrateOfferChatMessages,
} from "@/lib/offer-chat-api"

interface OfferChatSheetProps extends OfferChatScope {
  open: boolean
  onOpenChange: (open: boolean) => void
  jobTitle: string
  company: string
  defaultLanguage?: OfferCvLanguage
  onOfferMutated?: () => Promise<void>
}

const STARTERS = [
  "Adaptá mi CV para esta oferta y prepará el borrador.",
  "Analizá los requisitos clave de la oferta y qué debería destacar.",
]
const MD_CLASS =
  "max-w-[68ch] text-sm leading-relaxed text-foreground [&_code]:rounded [&_code]:bg-muted [&_code]:px-1 [&_code]:font-mono [&_code]:text-xs [&_ol]:mb-2 [&_ol]:list-decimal [&_ol]:pl-5 [&_p]:mb-2 [&_p:last-child]:mb-0 [&_strong]:font-semibold [&_ul]:mb-2 [&_ul]:list-disc [&_ul]:pl-5"

export function OfferChatSheet({
  open, onOpenChange, userId, jobId, trackId, jobTitle, company, defaultLanguage = "es", onOfferMutated,
}: OfferChatSheetProps) {
  const scope = React.useMemo<OfferChatScope>(() => ({ userId, jobId, trackId }), [userId, jobId, trackId])
  const [mode, setMode] = React.useState<OfferChatMode>("interactive")
  const [language, setLanguage] = React.useState<OfferCvLanguage>(defaultLanguage)
  const [activeTab, setActiveTab] = React.useState("chat")
  const [input, setInput] = React.useState("")
  const scopeKey = `${userId}:${jobId}:${trackId}`
  const [loadedKey, setLoadedKey] = React.useState<string | null>(null)
  const [loadError, setLoadError] = React.useState<string | null>(null)
  const [clearing, setClearing] = React.useState(false)
  const [cvHistory, setCvHistory] = React.useState<CompiledCvHistoryItem[]>([])
  const [aiSettingsOpen, setAiSettingsOpen] = React.useState(false)
  const bottomRef = React.useRef<HTMLDivElement | null>(null)
  const loadingState = open && loadedKey !== scopeKey

  const refreshHistory = React.useCallback(async () => {
    const res = await fetchOfferCvHistory(userId, jobId, trackId)
    setCvHistory(res.items)
  }, [userId, jobId, trackId])

  const transport = React.useMemo(
    () => new DefaultChatTransport({ api: getOfferChatStreamUrl(userId, jobId, trackId), body: { mode, language }, fetch: checkedChatFetch }),
    [userId, jobId, trackId, mode, language]
  )

  const { messages, setMessages, sendMessage, status, stop, error, clearError } = useChat({
    id: `offer-chat-${userId}-${jobId}-${trackId}`,
    transport,
    onFinish: () => { void refreshHistory().then(() => onOfferMutated?.()).catch(() => {}) },
  })
  const isBusy = status === "submitted" || status === "streaming"

  React.useEffect(() => {
    if (!open) return
    let cancelled = false
    fetchOfferChatState(userId, jobId, trackId)
      .then((state) => {
        if (cancelled) return
        setLoadError(null)
        setMessages(hydrateOfferChatMessages(state.messages))
        setCvHistory(state.cv_history)
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : "No se pudo cargar el chat.")
      })
      .finally(() => { if (!cancelled) setLoadedKey(scopeKey) })
    return () => { cancelled = true }
  }, [open, userId, jobId, trackId, scopeKey, setMessages])

  React.useEffect(() => {
    if (open && activeTab === "chat") bottomRef.current?.scrollIntoView({ behavior: "smooth" })
  }, [open, activeTab, messages.length, status])

  const sendText = (text: string) => {
    const trimmed = text.trim()
    if (!trimmed || isBusy) return
    clearError()
    setInput("")
    setActiveTab("chat")
    void sendMessage({ text: trimmed })
  }

  const handleClear = async () => {
    setClearing(true)
    try {
      await clearOfferChat(userId, jobId, trackId)
      setMessages([])
      clearError()
      toast.add({ title: "Conversación reiniciada", type: "success" })
    } catch (err) {
      toast.add({ title: "No se pudo limpiar la conversación", description: err instanceof Error ? err.message : undefined, type: "error" })
    } finally { setClearing(false) }
  }

  const activeError = error?.message ?? loadError
  const showAiConfigHint =
    (error instanceof ApiError && error.status === 422) ||
    Boolean(activeError && /422|ia nativa|api key|proveedor|configur|modelo/i.test(activeError))

  const renderPart = (msgId: string, part: UIMessage["parts"][number], idx: number) => {
    if (part.type === "text" && part.text.trim()) {
      return <div key={`${msgId}-t-${idx}`} className={MD_CLASS}><Markdown>{part.text}</Markdown></div>
    }
    if (!isToolUIPart(part)) return null
    if (part.state === "output-error") {
      return (
        <Alert key={part.toolCallId} variant="destructive">
          <ShieldAlertIcon /><AlertTitle>Error al ejecutar herramienta</AlertTitle>
          <AlertDescription>{part.errorText}</AlertDescription>
        </Alert>
      )
    }
    if (part.state !== "output-available") return null
    const name = getToolName(part)
    if (name === "propose_cv_draft") {
      return <ChatDraftCard key={part.toolCallId} scope={scope} language={language} output={part.output as ProposeCvDraftToolOutput} onCompiled={() => { void refreshHistory(); void onOfferMutated?.() }} />
    }
    if (name === "compile_cv_pdf") {
      return <ChatCompiledPdfCard key={part.toolCallId} scope={scope} output={part.output as CompileCvPdfToolOutput} disabled={isBusy} onRequestFix={sendText} />
    }
    if (name === "suggest_status_change") {
      return <ChatStatusSuggestionCard key={part.toolCallId} scope={scope} output={part.output as SuggestStatusChangeToolOutput} onStatusUpdated={async () => { await onOfferMutated?.() }} />
    }
    return null
  }

  return (
    <>
      <Sheet open={open} onOpenChange={onOpenChange}>
        <SheetContent side="right" className="flex h-full w-full flex-col gap-0 p-0 sm:max-w-xl lg:max-w-2xl">
          <SheetHeader className="gap-2.5 border-b pr-12">
            <div className="flex flex-col gap-0.5">
              <SheetTitle>Asistente CV</SheetTitle>
              <SheetDescription className="truncate">{jobTitle} — {company}</SheetDescription>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <ToggleGroup size="sm" variant="outline" spacing={0} aria-label="Modo del asistente" value={[mode]} onValueChange={(v) => { if (v[0] === "quick" || v[0] === "interactive") setMode(v[0]) }}>
                <ToggleGroupItem value="quick">Modo rápido</ToggleGroupItem>
                <ToggleGroupItem value="interactive">Modo interactivo</ToggleGroupItem>
              </ToggleGroup>
              <ToggleGroup size="sm" variant="outline" spacing={0} aria-label="Idioma del CV" value={[language]} onValueChange={(v) => { if (v[0] === "es" || v[0] === "en") setLanguage(v[0]) }}>
                <ToggleGroupItem value="es">ES</ToggleGroupItem>
                <ToggleGroupItem value="en">EN</ToggleGroupItem>
              </ToggleGroup>
              <Button type="button" size="sm" variant="ghost" className="ml-auto" disabled={clearing || isBusy} onClick={() => void handleClear()}>
                {clearing ? <Spinner data-icon="inline-start" /> : <RotateCcwIcon data-icon="inline-start" />}Nueva conversación
              </Button>
            </div>
          </SheetHeader>

          <Tabs value={activeTab} onValueChange={setActiveTab} className="flex min-h-0 flex-1 flex-col gap-0">
            <div className="border-b px-4 py-2">
              <TabsList>
                <TabsTrigger value="chat"><BotIcon />Conversación</TabsTrigger>
                <TabsTrigger value="history">
                  <HistoryIcon />Historial PDF<Badge variant="secondary" className="font-mono">{cvHistory.length}</Badge>
                </TabsTrigger>
              </TabsList>
            </div>

            <TabsContent value="chat" className="flex min-h-0 flex-1 flex-col">
              <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-4 py-4">
                {loadingState ? (
                  <div className="flex flex-col gap-3"><Skeleton className="h-12 w-3/4" /><Skeleton className="h-24 w-full" /></div>
                ) : messages.length === 0 ? (
                  <Empty className="my-auto py-8">
                    <EmptyHeader>
                      <EmptyMedia variant="icon"><BotIcon /></EmptyMedia>
                      <EmptyTitle>Iterá tu CV para esta oferta</EmptyTitle>
                      <EmptyDescription>El asistente analiza la oferta y tu historial verificado sin inventar datos.</EmptyDescription>
                    </EmptyHeader>
                    <EmptyContent className="flex-row flex-wrap justify-center">
                      {STARTERS.map((p) => (
                        <Button key={p} type="button" size="sm" variant="outline" disabled={isBusy} onClick={() => sendText(p)}>{p}</Button>
                      ))}
                    </EmptyContent>
                  </Empty>
                ) : (
                  messages.map((msg, i) => {
                    if (msg.role === "user") {
                      const text = msg.parts.filter((p): p is Extract<typeof p, { type: "text" }> => p.type === "text").map((p) => p.text).join("\n")
                      return (
                        <div key={msg.id} className="flex justify-end">
                          <div className="max-w-[85%] rounded-2xl rounded-br-sm bg-primary px-3.5 py-2 text-sm leading-relaxed whitespace-pre-wrap text-primary-foreground">{text}</div>
                        </div>
                      )
                    }
                    return (
                      <div key={msg.id} className="flex flex-col gap-2.5">
                        <ChatThinkingTrace parts={msg.parts} isStreaming={isBusy && i === messages.length - 1} />
                        {msg.parts.map((part, idx) => renderPart(msg.id, part, idx))}
                      </div>
                    )
                  })
                )}

                {activeError && (
                  <Alert variant="destructive">
                    <ShieldAlertIcon /><AlertTitle>No se pudo completar la respuesta</AlertTitle>
                    <AlertDescription className="flex flex-col gap-2 pt-1">
                      <span>{activeError}</span>
                      {showAiConfigHint && (
                        <div>
                          <Button type="button" size="xs" variant="outline" onClick={() => setAiSettingsOpen(true)}>
                            <SettingsIcon data-icon="inline-start" />Configurar IA
                          </Button>
                        </div>
                      )}
                    </AlertDescription>
                  </Alert>
                )}
                <div ref={bottomRef} />
              </div>

              <form className="border-t bg-background p-3" onSubmit={(e) => { e.preventDefault(); sendText(input) }}>
                <InputGroup>
                  <InputGroupTextarea
                    rows={2} value={input} disabled={loadingState}
                    placeholder="Escribí qué ajustar en el CV o pedí compilar el PDF…"
                    onChange={(e) => setInput(e.target.value)}
                    onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendText(input) } }}
                  />
                  <InputGroupAddon align="block-end" className="justify-between border-t pt-1.5">
                    <span className="text-xs text-muted-foreground">Enter envía · Shift+Enter nueva línea</span>
                    {isBusy ? (
                      <InputGroupButton type="button" size="sm" variant="destructive" onClick={() => void stop()}><SquareIcon data-icon="inline-start" />Detener</InputGroupButton>
                    ) : (
                      <InputGroupButton type="submit" size="sm" variant="default" disabled={!input.trim() || loadingState}><SendIcon data-icon="inline-start" />Enviar</InputGroupButton>
                    )}
                  </InputGroupAddon>
                </InputGroup>
              </form>
            </TabsContent>

            <TabsContent value="history" className="flex-1 overflow-y-auto p-4">
              <ChatCvHistory scope={scope} items={cvHistory} onUpdated={async () => { await refreshHistory(); await onOfferMutated?.() }} />
            </TabsContent>
          </Tabs>
        </SheetContent>
      </Sheet>
      <AiSettingsDialog open={aiSettingsOpen} onOpenChange={setAiSettingsOpen} userId={userId} />
    </>
  )
}
