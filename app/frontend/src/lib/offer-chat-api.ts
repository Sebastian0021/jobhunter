/** Typed HTTP client for per-offer AI chat and compiled CV version history. */
import type { UIMessage } from "ai"

import { ApiError, request } from "@/lib/api"
import type { components } from "@/lib/api-schema"

type Schemas = components["schemas"]

export type OfferChatStateResponse = Schemas["OfferChatStateResponse"]
export type OfferChatMessageView = Schemas["OfferChatMessageView"]
export type CompiledCvHistoryItem = Schemas["CompiledCvHistoryItem"]
export type OfferCvHistoryResponse = Schemas["OfferCvHistoryResponse"]
export type ClearOfferChatResponse = Schemas["ClearOfferChatResponse"]
export type CompileOfferCvDraftRequest = Schemas["CompileOfferCvDraftRequest"]
export type TailoredCvDraft = Schemas["TailoredCvDraft"]
export type ChatQaViolation = Schemas["ChatQaViolation"]
export type OfferCvLanguage = CompiledCvHistoryItem["language"]
export type OfferChatMode = "quick" | "interactive"
export interface OfferChatScope { userId: string; jobId: number; trackId: string }

export interface ProposeCvDraftToolOutput {
  draft: TailoredCvDraft
  qa_warnings: ChatQaViolation[]
  hard_blocks: ChatQaViolation[]
  summary: string
}

export type CompileCvPdfToolOutput =
  | { ok: true; version: CompiledCvHistoryItem; qa_warnings: ChatQaViolation[] }
  | { ok: false; error: string; hard_blocks: ChatQaViolation[] }

export interface SuggestStatusChangeToolOutput {
  target_status: "shortlisted" | "prepared" | "applied"
  reason: string
  requires_confirmation: boolean
}

const enc = encodeURIComponent
const base = (userId: string, jobId: number, trackId: string) =>
  `/api/users/${enc(userId)}/jobs/${jobId}/tracks/${enc(trackId)}`

export async function checkedChatFetch(input: RequestInfo | URL, init?: RequestInit) {
  const res = await fetch(input, init)
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`
    try {
      const data = (await res.json()) as { detail?: unknown }
      if (typeof data.detail === "string") message = data.detail
    } catch {
      // Non-JSON error body: keep HTTP status text.
    }
    throw new ApiError(res.status, message)
  }
  return res
}

export const getOfferChatStreamUrl = (u: string, j: number, t: string) => `${base(u, j, t)}/chat/stream`
export const getOfferCvVersionPdfUrl = (u: string, j: number, t: string, versionId: number) => `${base(u, j, t)}/cv-history/${versionId}/pdf`
export const fetchOfferChatState = (u: string, j: number, t: string) => request<OfferChatStateResponse>("GET", `${base(u, j, t)}/chat`)
export const clearOfferChat = async (u: string, j: number, t: string) =>
  (await checkedChatFetch(`${base(u, j, t)}/chat`, { method: "DELETE" })).json() as Promise<ClearOfferChatResponse>
export const compileOfferCvDraft = (u: string, j: number, t: string, body: CompileOfferCvDraftRequest) =>
  request<CompiledCvHistoryItem>("POST", `${base(u, j, t)}/cv-compile`, { body })
export const fetchOfferCvHistory = (u: string, j: number, t: string) => request<OfferCvHistoryResponse>("GET", `${base(u, j, t)}/cv-history`)
export const setPrimaryOfferCvVersion = (u: string, j: number, t: string, versionId: number) =>
  request<CompiledCvHistoryItem>("POST", `${base(u, j, t)}/cv-history/${versionId}/primary`)

export function hydrateOfferChatMessages(rows: OfferChatMessageView[]): UIMessage[] {
  return rows.map((row) => {
    const content = row.content as Partial<UIMessage>
    return {
      id: typeof content.id === "string" && content.id ? content.id : `db-${row.id}`,
      role: row.role,
      parts: Array.isArray(content.parts) ? content.parts : [],
    }
  })
}
