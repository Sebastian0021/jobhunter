/**
 * Shared client-side helpers for MasterFacts tags and Track CV scope evaluation.
 * Mirrors backend `filter_facts_for_track` in `app/backend/llm/hermes_client.py`:
 *  1) If `evidence_tags` is non-empty AND entry `tags` is non-empty, they must intersect (case-insensitive).
 *  2) If `evidence_id` is in `excluded_evidence_ids`, the entry is always excluded.
 */
import type { MasterFacts, TrackSummary } from "@/lib/api"

export interface CareerTagCount {
  key: string
  label: string
  count: number
}

export type CareerScopeSectionKey =
  | "summary_facts"
  | "experience"
  | "projects"
  | "education"
  | "skills"
  | "certifications"
  | "languages"

export interface CareerScopeEntryRef {
  evidence_id?: string | null
  tags?: string[] | null
}

export interface ScopeFilterConfig {
  evidenceTags: string[]
  excludedEvidenceIds: string[]
}

export type EntryScopeStatus = "included" | "excluded_manual" | "excluded_by_tags"

export interface CareerScopeItem {
  section: CareerScopeSectionKey
  evidenceId: string
  title: string
  subtitle: string
  tags: string[]
  hasTags: boolean
}

export interface CareerScopeSection {
  key: CareerScopeSectionKey
  label: string
  items: CareerScopeItem[]
}

export interface TaggedFactsLike {
  summary_facts?: Array<{ tags?: string[] | null }>
  experience?: Array<{ tags?: string[] | null }>
  projects?: Array<{ tags?: string[] | null }>
  education?: Array<{ tags?: string[] | null }>
  certifications?: Array<{ tags?: string[] | null }>
  skills?: Array<{ tags?: string[] | null }>
}

function normalizeTokens(values: ReadonlyArray<string> | null | undefined): Set<string> {
  const result = new Set<string>()
  for (const raw of values ?? []) {
    const clean = raw.trim().toLowerCase()
    if (clean) result.add(clean)
  }
  return result
}

function truncateText(value: string, maxLength: number): string {
  const clean = value.replace(/\s+/g, " ").trim()
  if (clean.length <= maxLength) return clean
  return `${clean.slice(0, maxLength - 1).trimEnd()}…`
}

/** Collect all unique tags from a MasterFacts or draft object with item counts. */
export function collectMasterFactsTags(facts: TaggedFactsLike | null | undefined): CareerTagCount[] {
  if (!facts) return []
  const counts = new Map<string, CareerTagCount>()
  const collections = [
    facts.summary_facts ?? [],
    facts.experience ?? [],
    facts.projects ?? [],
    facts.education ?? [],
    facts.certifications ?? [],
    facts.skills ?? [],
  ]
  for (const items of collections) {
    for (const item of items) {
      const seenInItem = new Set<string>()
      for (const rawTag of item.tags ?? []) {
        const label = rawTag.trim()
        if (!label) continue
        const key = label.toLowerCase()
        if (seenInItem.has(key)) continue
        seenInItem.add(key)
        const existing = counts.get(key)
        if (existing) {
          existing.count += 1
        } else {
          counts.set(key, { key, label, count: 1 })
        }
      }
    }
  }
  return [...counts.values()].sort((a, b) => a.label.localeCompare(b.label, "es"))
}

/** Evaluate whether an entry is included, manually excluded, or outside track tags. */
export function evaluateEntryScope(
  entry: CareerScopeEntryRef,
  config: ScopeFilterConfig
): EntryScopeStatus {
  const allowedTags = normalizeTokens(config.evidenceTags)
  const entryTags = normalizeTokens(entry.tags)
  const tagsAllowed =
    allowedTags.size === 0 ||
    entryTags.size === 0 ||
    [...entryTags].some((tag) => allowedTags.has(tag))

  if (!tagsAllowed) {
    return "excluded_by_tags"
  }

  const evidenceId = entry.evidence_id?.trim() ?? ""
  if (evidenceId && config.excludedEvidenceIds.includes(evidenceId)) {
    return "excluded_manual"
  }

  return "included"
}

export function getTrackScopeConfig(track: TrackSummary): ScopeFilterConfig {
  return {
    evidenceTags: track.cv_settings?.evidence_tags ?? [],
    excludedEvidenceIds: track.cv_settings?.excluded_evidence_ids ?? [],
  }
}

export function evaluateEntryForTrack(
  entry: CareerScopeEntryRef,
  track: TrackSummary
): EntryScopeStatus {
  return evaluateEntryScope(entry, getTrackScopeConfig(track))
}

/** Return the list of tracks that effectively include this career entry. */
export function getTracksIncludingEntry(
  entry: CareerScopeEntryRef,
  tracks: TrackSummary[]
): TrackSummary[] {
  return tracks.filter((track) => evaluateEntryForTrack(entry, track) === "included")
}

/** Flatten MasterFacts into displayable sections for the profile scope matrix. */
export function buildCareerScopeSections(
  facts: MasterFacts | null | undefined
): CareerScopeSection[] {
  if (!facts) return []

  const sections: CareerScopeSection[] = [
    {
      key: "summary_facts",
      label: "Resumen",
      items: (facts.summary_facts ?? []).map((item, idx) => ({
        section: "summary_facts",
        evidenceId: item.evidence_id,
        title: truncateText(item.statement || `Resumen ${idx + 1}`, 86),
        subtitle: item.evidence_id,
        tags: [...(item.tags ?? [])],
        hasTags: true,
      })),
    },
    {
      key: "experience",
      label: "Experiencia",
      items: (facts.experience ?? []).map((exp, idx) => {
        const range = [exp.start_date, exp.end_date || "actual"].filter(Boolean).join(" – ")
        return {
          section: "experience",
          evidenceId: exp.evidence_id,
          title:
            exp.role && exp.organization
              ? `${exp.role} · ${exp.organization}`
              : exp.role || exp.organization || `Experiencia ${idx + 1}`,
          subtitle: [range, exp.location].filter(Boolean).join(" · ") || exp.evidence_id,
          tags: [...(exp.tags ?? [])],
          hasTags: true,
        }
      }),
    },
    {
      key: "projects",
      label: "Proyectos",
      items: (facts.projects ?? []).map((proj, idx) => ({
        section: "projects",
        evidenceId: proj.evidence_id,
        title: proj.name || `Proyecto ${idx + 1}`,
        subtitle: proj.summary ? truncateText(proj.summary, 78) : proj.evidence_id,
        tags: [...(proj.tags ?? [])],
        hasTags: true,
      })),
    },
    {
      key: "education",
      label: "Educación",
      items: (facts.education ?? []).map((edu, idx) => ({
        section: "education",
        evidenceId: edu.evidence_id,
        title:
          edu.degree && edu.institution
            ? `${edu.degree} · ${edu.institution}`
            : edu.degree || edu.institution || `Estudio ${idx + 1}`,
        subtitle:
          [edu.area, [edu.start_date, edu.end_date].filter(Boolean).join(" – ")]
            .filter(Boolean)
            .join(" · ") || edu.evidence_id,
        tags: [...(edu.tags ?? [])],
        hasTags: true,
      })),
    },
    {
      key: "skills",
      label: "Skills",
      items: (facts.skills ?? []).map((skill, idx) => {
        const skillItems = skill.items ?? []
        return {
          section: "skills",
          evidenceId: skill.evidence_id,
          title: skill.category || `Categoría ${idx + 1}`,
          subtitle:
            skillItems.length > 0
              ? truncateText(skillItems.slice(0, 6).join(", "), 78)
              : skill.evidence_id,
          tags: [...(skill.tags ?? [])],
          hasTags: true,
        }
      }),
    },
    {
      key: "certifications",
      label: "Certificaciones",
      items: (facts.certifications ?? []).map((cert, idx) => ({
        section: "certifications",
        evidenceId: cert.evidence_id,
        title: cert.name || `Certificación ${idx + 1}`,
        subtitle: [cert.issuer, cert.date].filter(Boolean).join(" · ") || cert.evidence_id,
        tags: [...(cert.tags ?? [])],
        hasTags: true,
      })),
    },
    {
      key: "languages",
      label: "Idiomas",
      items: (facts.languages ?? []).map((lang, idx) => ({
        section: "languages",
        evidenceId: lang.evidence_id,
        title: lang.language || `Idioma ${idx + 1}`,
        subtitle: lang.proficiency || lang.evidence_id,
        tags: [],
        hasTags: false,
      })),
    },
  ]

  return sections.filter((section) => section.items.length > 0)
}

/** Count how many total entries across all sections are included vs excluded for a track. */
export function countTrackScopeSummary(
  facts: {
    summary_facts: CareerScopeEntryRef[]
    experience: CareerScopeEntryRef[]
    projects: CareerScopeEntryRef[]
    education: CareerScopeEntryRef[]
    certifications: CareerScopeEntryRef[]
    skills: CareerScopeEntryRef[]
    languages: CareerScopeEntryRef[]
  },
  track: TrackSummary
): { included: number; total: number } {
  const allEntries: CareerScopeEntryRef[] = [
    ...facts.summary_facts,
    ...facts.experience,
    ...facts.projects,
    ...facts.education,
    ...facts.certifications,
    ...facts.skills,
    ...facts.languages,
  ]
  let included = 0
  for (const entry of allEntries) {
    if (evaluateEntryForTrack(entry, track) === "included") {
      included += 1
    }
  }
  return { included, total: allEntries.length }
}
