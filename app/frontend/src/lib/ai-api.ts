/**
 * Typed HTTP client for per-user BYOK AI settings and connectivity checks.
 * Reuses `request` from `@/lib/api` and domain types generated from FastAPI OpenAPI.
 */
import { request } from "@/lib/api"
import type { components } from "@/lib/api-schema"

type Schemas = components["schemas"]

export type AiProviderKind = Schemas["AiSettingsPublicView"]["provider"]
export type AiEngineKind = Schemas["AiSettingsPublicView"]["active_engine"]
export type AiProviderPresetView = Schemas["AiProviderPresetView"]
export type AiSettingsPublicView = Schemas["AiSettingsPublicView"]
export type AiSettingsUpdateRequest = Schemas["AiSettingsUpdateRequest"]
export type AiConnectionTestRequest = Schemas["AiConnectionTestRequest"]
export type AiConnectionTestResult = Schemas["AiConnectionTestResult"]
export type AiModelOptionView = Schemas["AiModelOptionView"]
export type AiModelsListResponse = Schemas["AiModelsListResponse"]

const enc = encodeURIComponent

export const fetchUserAiSettings = (userId: string) =>
  request<AiSettingsPublicView>("GET", `/api/users/${enc(userId)}/ai-settings`)

export const updateUserAiSettings = (userId: string, body: AiSettingsUpdateRequest) =>
  request<AiSettingsPublicView>("PUT", `/api/users/${enc(userId)}/ai-settings`, { body })

export const testUserAiConnection = (userId: string, body?: AiConnectionTestRequest) =>
  request<AiConnectionTestResult>(
    "POST",
    `/api/users/${enc(userId)}/ai-settings/test`,
    body !== undefined ? { body } : {}
  )

export const fetchUserAiModels = (userId: string, body?: AiConnectionTestRequest) =>
  request<AiModelsListResponse>(
    "POST",
    `/api/users/${enc(userId)}/ai-settings/models`,
    body !== undefined ? { body } : {}
  )
