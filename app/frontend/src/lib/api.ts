/**
 * Typed HTTP client for the job-hunter API.
 * All domain types come from `api-schema.d.ts`, generated from FastAPI's OpenAPI
 * (`./scripts/generate-openapi-types.sh`). Never hand-write domain types here.
 */
import type { components, operations } from "@/lib/api-schema"

type Schemas = components["schemas"]

export type TrackSummary = Schemas["TrackSummary"]
export type JobListItem = Schemas["JobListItem"]
export type JobsListResponse = Schemas["JobsListResponse"]
export type JobDetailResponse = Schemas["JobDetailResponse"]
export type TrackMatchView = Schemas["TrackMatchView"]
export type ApplicationSummaryView = Schemas["ApplicationSummaryView"]
export type KanbanApplicationItem = Schemas["KanbanApplicationItem"]
export type ApplicationsListResponse = Schemas["ApplicationsListResponse"]
export type ApplicationStatus = Schemas["ApplicationStatus"]
export type ApplicationUpdateRequest = Schemas["ApplicationUpdateRequest"]
export type ScraperHealthResponse = Schemas["ScraperHealthResponse"]
export type IngestorHealthItem = Schemas["IngestorHealthItem"]
export type PrepareCvResponse = Schemas["PrepareCvResponse"]
export type QaViolationView = Schemas["QaViolationView"]
export type ScoreGrade = Schemas["ScoreGrade"]
export type BatchScoreResponse = Schemas["BatchScoreResponse"]
export type LexicalMatchBreakdown = Schemas["LexicalMatchBreakdown"]
export type LexicalTermHit = Schemas["LexicalTermHit"]
export type LexicalScoringConfig = Schemas["LexicalScoringConfig"]
export type TrackScoringConfigView = Schemas["TrackScoringConfigView"]
export type TrackScoringUpdateRequest = Schemas["TrackScoringUpdateRequest"]
export type TrackScoringUpdateResponse = Schemas["TrackScoringUpdateResponse"]

export type JobsQuery = NonNullable<operations["api_list_jobs_api_jobs_get"]["parameters"]["query"]>

/** Error raised for any non-2xx response, carrying anti-hallucination violations when present. */
export class ApiError extends Error {
  readonly status: number
  readonly violations: QaViolationView[]

  constructor(status: number, message: string, violations: QaViolationView[] = []) {
    super(message)
    this.name = "ApiError"
    this.status = status
    this.violations = violations
  }
}

function toQueryString(query: Record<string, unknown> | undefined): string {
  if (!query) return ""
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === "") continue
    params.set(key, String(value))
  }
  const encoded = params.toString()
  return encoded ? `?${encoded}` : ""
}

async function request<T>(
  method: "GET" | "POST" | "PUT",
  path: string,
  options: { query?: Record<string, unknown>; body?: unknown } = {}
): Promise<T> {
  const response = await fetch(`${path}${toQueryString(options.query)}`, {
    method,
    headers: options.body === undefined ? undefined : { "Content-Type": "application/json" },
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  })
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`
    let violations: QaViolationView[] = []
    try {
      const payload = (await response.json()) as {
        detail?: unknown
        violations?: QaViolationView[]
      }
      if (typeof payload.detail === "string") message = payload.detail
      if (Array.isArray(payload.violations)) violations = payload.violations
    } catch {
      // Non-JSON error body: keep the HTTP status message.
    }
    throw new ApiError(response.status, message, violations)
  }
  return (await response.json()) as T
}

const enc = encodeURIComponent

export const fetchTracks = () =>
  request<Schemas["TracksListResponse"]>("GET", "/api/tracks").then((r) => r.tracks)

export const fetchJobs = (query: JobsQuery) =>
  request<JobsListResponse>("GET", "/api/jobs", { query })

export const fetchJobDetail = (jobId: number, trackId?: string) =>
  request<JobDetailResponse>("GET", `/api/jobs/${jobId}`, { query: { track_id: trackId } })

export const fetchApplications = (trackId?: string) =>
  request<ApplicationsListResponse>("GET", "/api/applications", {
    query: { track_id: trackId },
  })

export const fetchScraperHealth = () =>
  request<ScraperHealthResponse>("GET", "/health/scrapers")

export const scoreJobForTrack = (jobId: number, trackId: string) =>
  request<TrackMatchView>("POST", `/api/jobs/${jobId}/tracks/${enc(trackId)}/score`)

export const runBatchScoring = (limit = 25) =>
  request<BatchScoreResponse>("POST", "/api/scoring/run", { body: { limit } })

export const prepareJobCv = (jobId: number, trackId: string) =>
  request<PrepareCvResponse>("POST", `/api/jobs/${jobId}/tracks/${enc(trackId)}/prepare`)

export const updateApplication = (
  jobId: number,
  trackId: string,
  body: ApplicationUpdateRequest
) =>
  request<KanbanApplicationItem>(
    "PUT",
    `/api/jobs/${jobId}/tracks/${enc(trackId)}/application`,
    { body }
  )

export const getCvPdfUrl = (jobId: number, trackId: string) =>
  `/api/jobs/${jobId}/tracks/${enc(trackId)}/cv.pdf`

export const fetchTrackScoring = (trackId: string) =>
  request<TrackScoringConfigView>("GET", `/api/tracks/${enc(trackId)}/scoring`)

export const updateTrackScoring = (trackId: string, body: TrackScoringUpdateRequest) =>
  request<TrackScoringUpdateResponse>("PUT", `/api/tracks/${enc(trackId)}/scoring`, { body })
