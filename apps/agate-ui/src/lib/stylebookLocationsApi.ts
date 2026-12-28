/**
 * Stylebook saved-place and canonical geometry APIs for Agate Review.
 * Proxied via ``/api/stylebook`` (see ``vite.config.ts``).
 */

import { handleTenantResponse } from '@backfield/ui/tenantSession'

const stylebookBase = () => import.meta.env.VITE_STYLEBOOK_API_BASE ?? '/api/stylebook'

function formatDetail(detail: unknown): string {
  if (detail == null) return ''
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (typeof item === 'string') return item
        if (item && typeof item === 'object' && 'msg' in item) {
          return String((item as { msg?: unknown }).msg ?? '')
        }
        try {
          return JSON.stringify(item)
        } catch {
          return String(item)
        }
      })
      .filter((s) => s.length > 0)
      .join('; ')
  }
  if (typeof detail === 'object') {
    try {
      return JSON.stringify(detail)
    } catch {
      return String(detail)
    }
  }
  return String(detail)
}

class StylebookApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message)
  }
}

async function stylebookJsonFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await handleTenantResponse(await fetch(`${stylebookBase()}${path}`, {
    ...init,
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...init?.headers,
    },
  }))
  if (!r.ok) {
    let msg = r.statusText
    try {
      const body = (await r.json()) as { detail?: unknown }
      if (body.detail !== undefined) {
        const f = formatDetail(body.detail)
        if (f) msg = f
      }
    } catch {
      /* ignore */
    }
    throw new StylebookApiError(r.status, msg)
  }
  return (await r.json()) as T
}

export async function updateSavedPlace(
  locationId: number,
  projectSlug: string,
  body: {
    name?: string | null
    location_type?: string | null
    formatted_address?: string | null
  },
): Promise<void> {
  const payload: Record<string, unknown> = {}
  if (body.name !== undefined) payload.name = body.name
  if (body.location_type !== undefined) payload.location_type = body.location_type
  if (body.formatted_address !== undefined) payload.formatted_address = body.formatted_address
  await stylebookJsonFetch(`/v1/locations/${locationId}?project_slug=${encodeURIComponent(projectSlug)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export type CreateSavedPlaceFromArticleEvidenceBody = {
  article_id: number
  run_id: string
  label: string
  location_type: string
  mention_text: string
  quote_text: string
  start_char: number
  end_char: number
  role_in_story?: string | null
}

export type CreatedSavedPlaceFromArticleEvidence = {
  location: {
    id: number
    project_id: number
    name: string
    location_type: string
    formatted_address: string | null
    geometry_json: Record<string, unknown> | null
    geometry_type: string | null
    status: string
    mention_count: number
  }
  mention_id: number
  occurrence_id: number
  anchor: string
}

export async function createSavedPlaceFromArticleEvidence(
  projectSlug: string,
  body: CreateSavedPlaceFromArticleEvidenceBody,
): Promise<CreatedSavedPlaceFromArticleEvidence> {
  return stylebookJsonFetch(
    `/v1/locations/from-article-evidence?project_slug=${encodeURIComponent(projectSlug)}`,
    {
      method: 'POST',
      body: JSON.stringify(body),
    },
  )
}

export async function deleteSavedPlace(
  locationId: number,
  projectSlug: string,
  articleId?: number | null,
  stylebookSlug?: string | null,
): Promise<{
  message: string
  mentions_removed: number
  location_deleted: boolean
  candidates_created?: number
}> {
  const params = new URLSearchParams({ project_slug: projectSlug })
  const slug = typeof stylebookSlug === 'string' ? stylebookSlug.trim() : ''
  if (slug) {
    params.set('stylebook_slug', slug)
  }
  if (articleId != null && Number.isFinite(articleId) && articleId > 0) {
    params.set('article_id', String(Math.trunc(articleId)))
  }
  return stylebookJsonFetch(
    `/v1/locations/${locationId}?${params.toString()}`,
    { method: 'DELETE' },
  )
}

export async function updateSavedPlaceGeometry(
  locationId: number,
  projectSlug: string,
  geometryJson: Record<string, unknown> | null,
): Promise<void> {
  await stylebookJsonFetch(
    `/v1/locations/${locationId}/geometry?project_slug=${encodeURIComponent(projectSlug)}`,
    {
      method: 'PATCH',
      body: JSON.stringify({ geometry_json: geometryJson }),
    },
  )
}

export type MentionOccurrencePayload = {
  id?: number
  client_id?: string
  mention_text: string
  quote_text?: string
  start_char?: number | null
  end_char?: number | null
  occurrence_order?: number
  suppressed?: boolean
}

export async function replaceSavedPlaceMentionOccurrences(
  locationId: number,
  projectSlug: string,
  articleId: number,
  occurrences: MentionOccurrencePayload[],
): Promise<{ occurrences: Array<{ id: number; mention_text: string }> }> {
  const params = new URLSearchParams({
    project_slug: projectSlug,
    article_id: String(Math.trunc(articleId)),
  })
  return stylebookJsonFetch(
    `/v1/locations/${locationId}/mention-occurrences?${params.toString()}`,
    {
      method: 'PUT',
      body: JSON.stringify({ occurrences }),
    },
  )
}

/**
 * True when the API changed nothing, because the review is out of date: the saved place has another
 * shape (409), or it is gone or belongs to another Stylebook place (404).
 */
export function isOutdatedAdoptionError(error: unknown): boolean {
  return error instanceof StylebookApiError && [404, 409].includes(error.status)
}

/**
 * Give the Stylebook place the geography that this story's saved place has now. The API answers
 * 409 when that is not the shape that the review showed.
 */
export async function adoptSavedPlaceGeometry(
  canonicalId: string,
  stylebookSlug: string,
  savedPlaceId: number,
  shownGeometry: Record<string, unknown>,
): Promise<void> {
  await stylebookJsonFetch<{ message: string; id: string }>(
    `/v1/stylebooks/${encodeURIComponent(stylebookSlug)}/canonical-locations/${encodeURIComponent(
      canonicalId,
    )}/geometry/adopt-from-substrate`,
    {
      method: 'POST',
      body: JSON.stringify({
        substrate_location_id: savedPlaceId,
        shown_geometry_json: shownGeometry,
      }),
    },
  )
}
