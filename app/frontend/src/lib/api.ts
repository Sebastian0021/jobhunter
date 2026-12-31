/**
 * Typed HTTP client for the job-hunter API.
 * All domain types come from `api-schema.d.ts`, generated from FastAPI's OpenAPI
 * (`./scripts/generate-openapi-types.sh`). Never hand-write domain types here.
 */
import type { components, operations } from "@/lib/api-schema"

type Schemas = components["schemas"]

export type UserSummary = Schemas["UserSummary"]
export type UsersListResponse = Schemas["UsersListResponse"]
export type UserUpdateRequest = Schemas["UserUpdateRequest"]
export type TrackSummary = Schemas["TrackSummary"]
export type TrackColorKey = NonNullable<TrackSummary["color"]>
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
export type HealthLivenessResponse = Schemas["HealthLivenessResponse"]
export type UpdateCheckView = Schemas["UpdateCheckView"]
export type UpdateApplyRequest = Schemas["UpdateApplyRequest"]
export type UpdateStatusView = Schemas["UpdateStatusView"]
export type PrepareCvRequest = Schemas["PrepareCvRequest"]
export type PrepareCvOptionsRequest = Schemas["PrepareCvOptionsRequest"]
export type PrepareCvResponse = Schemas["PrepareCvResponse"]
export type CvLanguageOption = Schemas["PrepareCvRequest"]["language"]
export type CvPdfLang = NonNullable<
  NonNullable<
    operations["api_download_user_cv_pdf_api_users__user_id__jobs__job_id__tracks__track_id__cv_pdf_get"]["parameters"]["query"]
  >["lang"]
>
export type CvSettings = Schemas["CvSettings"]
export type SalaryExpectation = Schemas["SalaryExpectation"]
export type SalaryPeriod = Schemas["SalaryPeriod"]
export type FormAnswers = Schemas["FormAnswers"]
export type WorkMode = Schemas["WorkMode"]
export type UserContactProfile = Schemas["UserContactProfile"]
export type SocialNetworkEntry = Schemas["SocialNetworkEntry"]
export type EnrichJobResponse = Schemas["EnrichJobResponse"]
export type QaViolationView = Schemas["QaViolationView"]
export type ScoreGrade = Schemas["ScoreGrade"]
export type BatchScoreResponse = Schemas["BatchScoreResponse"]
export type LexicalMatchBreakdown = Schemas["LexicalMatchBreakdown"]
export type LexicalTermHit = Schemas["LexicalTermHit"]
export type LexicalScoringConfig = Schemas["LexicalScoringConfig"]
export type LocationPresetView = Schemas["LocationPresetView"]
export type TrackScoringConfigView = Schemas["TrackScoringConfigView"]
export type TrackScoringUpdateRequest = Schemas["TrackScoringUpdateRequest"]
export type TrackScoringUpdateResponse = Schemas["TrackScoringUpdateResponse"]
export type ManualOfferRequest = Schemas["ManualOfferRequest"]
export type RejectJobRequest = Schemas["RejectJobRequest"]
export type RejectJobResponse = Schemas["RejectJobResponse"]
export type CleanupRequest = Schemas["CleanupRequest"]
export type CleanupResponse = Schemas["CleanupResponse"]
export type IngestRunRequest = Schemas["IngestRunRequest"]
export type IngestRunStatusView = Schemas["IngestRunStatusView"]
export type IngestProgressEventView = Schemas["IngestProgressEventView"]
export type MasterFacts = Schemas["MasterFacts"]
export type MasterFactsUpdateRequest = Schemas["MasterFactsUpdateRequest"]
export type SummaryFactInput = Schemas["SummaryFactInput"]
export type ExperienceEntryInput = Schemas["ExperienceEntryInput"]
export type ExperienceHighlightInput = Schemas["ExperienceHighlightInput"]
export type ProjectEntryInput = Schemas["ProjectEntryInput"]
export type EducationEntryInput = Schemas["EducationEntryInput"]
export type CertificationEntryInput = Schemas["CertificationEntryInput"]
export type SkillGroupInput = Schemas["SkillGroupInput"]
export type LanguageEntryInput = Schemas["LanguageEntryInput"]

export type JobsQuery = NonNullable<operations["api_list_jobs_api_jobs_get"]["parameters"]["query"]> & {
  exclude_applied?: boolean
}
export type UserJobsQuery = NonNullable<
  operations["api_list_user_jobs_api_users__user_id__jobs_get"]["parameters"]["query"]
> & {
  exclude_applied?: boolean
}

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

export async function request<T>(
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

// --- Multi-user API clients ---

export const fetchUsers = () =>
  request<UsersListResponse>("GET", "/api/users").then((r) => r.users)

export const updateUser = (userId: string, body: UserUpdateRequest) =>
  request<UserSummary>("PUT", `/api/users/${enc(userId)}`, { body })

export const fetchUserMasterFacts = (userId: string) =>
  request<MasterFacts>("GET", `/api/users/${enc(userId)}/master-facts`)

export const updateUserMasterFacts = (userId: string, body: MasterFactsUpdateRequest) =>
  request<MasterFacts>("PUT", `/api/users/${enc(userId)}/master-facts`, { body })

export const fetchUserContact = (userId: string) =>
  request<UserContactProfile>("GET", `/api/users/${enc(userId)}/contact`)

export const updateUserContact = (userId: string, body: UserContactProfile) =>
  request<UserContactProfile>("PUT", `/api/users/${enc(userId)}/contact`, { body })

export const fetchUserTracks = (userId: string) =>
  request<Schemas["TracksListResponse"]>("GET", `/api/users/${enc(userId)}/tracks`).then(
    (r) => r.tracks
  )

export const fetchUserJobs = (userId: string, query: UserJobsQuery) =>
  request<JobsListResponse>("GET", `/api/users/${enc(userId)}/jobs`, { query })

export const fetchUserJobDetail = (userId: string, jobId: number, trackId?: string) =>
  request<JobDetailResponse>("GET", `/api/users/${enc(userId)}/jobs/${jobId}`, {
    query: { track_id: trackId },
  })

export const enrichUserJob = (userId: string, jobId: number, trackId?: string) =>
  request<EnrichJobResponse>("POST", `/api/users/${enc(userId)}/jobs/${jobId}/enrich`, {
    query: { track_id: trackId },
  })

export const rejectUserJob = (userId: string, jobId: number, trackId?: string) =>
  request<RejectJobResponse>("POST", `/api/users/${enc(userId)}/jobs/${jobId}/reject`, {
    body: { track_id: trackId ?? null },
  })

export const createManualOffer = (userId: string, body: ManualOfferRequest) =>
  request<JobDetailResponse>("POST", `/api/users/${enc(userId)}/jobs/manual`, { body })

export const fetchUserApplications = (userId: string, trackId?: string) =>
  request<ApplicationsListResponse>("GET", `/api/users/${enc(userId)}/applications`, {
    query: { track_id: trackId },
  })

export const updateUserApplication = (
  userId: string,
  jobId: number,
  trackId: string,
  body: ApplicationUpdateRequest
) =>
  request<KanbanApplicationItem>(
    "PUT",
    `/api/users/${enc(userId)}/jobs/${jobId}/tracks/${enc(trackId)}/application`,
    { body }
  )

export const scoreUserJobForTrack = (userId: string, jobId: number, trackId: string) =>
  request<TrackMatchView>(
    "POST",
    `/api/users/${enc(userId)}/jobs/${jobId}/tracks/${enc(trackId)}/score`
  )

export const prepareUserJobCv = (
  userId: string,
  jobId: number,
  trackId: string,
  language?: CvLanguageOption
) =>
  request<PrepareCvResponse>(
    "POST",
    `/api/users/${enc(userId)}/jobs/${jobId}/tracks/${enc(trackId)}/prepare`,
    language ? { body: { language } } : {}
  )

export const prepareUserCv = prepareUserJobCv

export const getUserCvPdfUrl = (
  userId: string,
  jobId: number,
  trackId: string,
  lang?: CvPdfLang
) => `/api/users/${enc(userId)}/jobs/${jobId}/tracks/${enc(trackId)}/cv.pdf${toQueryString({ lang })}`

export const getUserTrackCvPreviewUrl = (
  userId: string,
  trackId: string,
  lang?: CvPdfLang
) => `/api/users/${enc(userId)}/tracks/${enc(trackId)}/cv-preview.pdf${toQueryString({ lang })}`

export const fetchUserTrackScoring = (userId: string, trackId: string) =>
  request<TrackScoringConfigView>(
    "GET",
    `/api/users/${enc(userId)}/tracks/${enc(trackId)}/scoring`
  )

export const updateUserTrackScoring = (
  userId: string,
  trackId: string,
  body: TrackScoringUpdateRequest
) =>
  request<TrackScoringUpdateResponse>(
    "PUT",
    `/api/users/${enc(userId)}/tracks/${enc(trackId)}/scoring`,
    { body }
  )

export const runUserCleanup = (userId: string, body?: CleanupRequest) =>
  request<CleanupResponse>("POST", `/api/users/${enc(userId)}/cleanup`, {
    body: body ?? {},
  })

export const startUserIngest = (userId: string, body?: Partial<IngestRunRequest>) =>
  request<IngestRunStatusView>("POST", `/api/users/${enc(userId)}/ingest/run`, {
    body: body ?? {},
  })

export const fetchUserIngestStatus = (userId: string) =>
  request<IngestRunStatusView>("GET", `/api/users/${enc(userId)}/ingest/status`)

export const getUserIngestStreamUrl = (userId: string) =>
  `/api/users/${enc(userId)}/ingest/stream`

// --- System health & 1-click updates ---

export const fetchHealth = () => request<HealthLivenessResponse>("GET", "/health")

export const checkSystemUpdates = () =>
  request<UpdateCheckView>("GET", "/api/system/updates/check")

export const applySystemUpdate = (allowMajor = false) =>
  request<UpdateStatusView>("POST", "/api/system/updates/apply", {
    body: { allow_major: allowMajor } satisfies UpdateApplyRequest,
  })

export const fetchSystemUpdateStatus = () =>
  request<UpdateStatusView>("GET", "/api/system/updates/status")

// --- Global / legacy compatibility clients ---

export const fetchScraperHealth = () =>
  request<ScraperHealthResponse>("GET", "/health/scrapers")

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

export const scoreJobForTrack = (jobId: number, trackId: string) =>
  request<TrackMatchView>("POST", `/api/jobs/${jobId}/tracks/${enc(trackId)}/score`)

export const runBatchScoring = (limit = 25) =>
  request<BatchScoreResponse>("POST", "/api/scoring/run", { body: { limit } })

export const prepareJobCv = (
  jobId: number,
  trackId: string,
  language?: CvLanguageOption
) =>
  request<PrepareCvResponse>(
    "POST",
    `/api/jobs/${jobId}/tracks/${enc(trackId)}/prepare`,
    language ? { body: { language } } : {}
  )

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

export const getCvPdfUrl = (jobId: number, trackId: string, lang?: CvPdfLang) =>
  `/api/jobs/${jobId}/tracks/${enc(trackId)}/cv.pdf${toQueryString({ lang })}`

export const fetchTrackScoring = (trackId: string) =>
  request<TrackScoringConfigView>("GET", `/api/tracks/${enc(trackId)}/scoring`)

export const updateTrackScoring = (trackId: string, body: TrackScoringUpdateRequest) =>
  request<TrackScoringUpdateResponse>("PUT", `/api/tracks/${enc(trackId)}/scoring`, { body })
