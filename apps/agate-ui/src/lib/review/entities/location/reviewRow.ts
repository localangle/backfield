/**
 * Review merged-location row metadata from ``GET /runs/{id}/items/{item_id}``.
 * See ``docs/api/processed-item-review.md`` → *Entity review domains*.
 */

import type { ArticleContext } from '@/lib/api'
import { extractGeometryFromPlace, shallowMergePlacePatch } from './placeGeometry'

const ARTICLE_ID_INPUT_KEYS = ['input_article_id', 'article_id', 'substrate_article_id'] as const

const ARTICLE_ID_OUTPUT_KEYS = ['stylebook_output', 'geocode_agent', 'place_extract'] as const

function parseArticleIdFromPersistedOutput(
  output: Record<string, unknown> | undefined,
): number | null {
  if (!output || typeof output !== 'object') return null
  for (const key of ARTICLE_ID_OUTPUT_KEYS) {
    const block = output[key]
    if (!block || typeof block !== 'object') continue
    const hit = parsePositiveArticleId((block as Record<string, unknown>).article_id)
    if (hit !== null) return hit
  }
  return null
}

function parsePositiveArticleId(raw: unknown): number | null {
  if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
    return Math.trunc(raw)
  }
  if (typeof raw === 'string' && raw.trim()) {
    const n = Number(raw)
    if (Number.isFinite(n) && n > 0) return Math.trunc(n)
  }
  return null
}

/** Article id for story-scoped Stylebook calls (matches API ``processed_item.content.article_context``). */
export function resolveProcessedItemArticleId(
  articleContext: ArticleContext | undefined,
  itemInput: Record<string, unknown> | undefined,
  itemOutput?: Record<string, unknown> | undefined,
): number | null {
  const fromContext = parsePositiveArticleId(articleContext?.article_id)
  if (fromContext !== null) return fromContext
  if (!itemInput || typeof itemInput !== 'object') {
    return parseArticleIdFromPersistedOutput(itemOutput)
  }
  for (const key of ARTICLE_ID_INPUT_KEYS) {
    const hit = parsePositiveArticleId(itemInput[key])
    if (hit !== null) return hit
  }
  return parseArticleIdFromPersistedOutput(itemOutput)
}

export interface MergedRowStylebookLink {
  label: string
  has_geometry: boolean
  geometry_differs: boolean
  geometry: Record<string, unknown> | null
}

export function getMergedRowPersistedLocationId(row: Record<string, unknown>): number | null {
  const raw = row.persisted_location_id
  if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
    return Math.trunc(raw)
  }
  if (typeof raw === 'string' && raw.trim()) {
    const n = Number(raw)
    if (Number.isFinite(n) && n > 0) return Math.trunc(n)
  }
  return null
}

/**
 * The row with the editor's changes. The geography of a saved place comes from the place itself: an
 * editor's change to it is stored there too, and the copy in the review notes can be older.
 */
export function previewReviewRow(
  row: Record<string, unknown>,
  patch: Record<string, unknown> | undefined,
): Record<string, unknown> {
  const location = row.location as Record<string, unknown> | undefined
  if (!location || !patch) return row
  const merged = shallowMergePlacePatch(location, patch)
  if (getMergedRowPersistedLocationId(row) === null) return { ...row, location: merged }

  // The notes can hold a geography in either place, or no geocode at all.
  const { geometry: _noted, ...shown } = merged
  const geometry = extractGeometryFromPlace(location)
  const geocode = shown.geocode
  if (geocode && typeof geocode === 'object' && !Array.isArray(geocode)) {
    const { result, ...rest } = geocode as Record<string, unknown>
    const saved: Record<string, unknown> =
      result && typeof result === 'object' && !Array.isArray(result) ? { ...result } : {}
    delete saved.geometry
    if (geometry) saved.geometry = geometry
    shown.geocode = { ...rest, result: saved }
  } else if (geometry) {
    shown.geometry = geometry
  }
  return { ...row, location: shown }
}

export function getMergedRowStylebookCanonicalId(row: Record<string, unknown>): string | null {
  const raw = row.stylebook_location_canonical_id
  if (typeof raw === 'string' && raw.trim()) {
    return raw.trim()
  }
  return null
}

/** Stylebook that owns the linked canonical (preferred over the project's Stylebook). */
export function getMergedRowStylebookSlug(row: Record<string, unknown>): string | null {
  const raw = row.stylebook_slug
  if (typeof raw === 'string' && raw.trim()) {
    return raw.trim()
  }
  return null
}

/** Slug for deep links to a linked canonical; row slug wins over the project's Stylebook. */
export function resolveStylebookSlugForLinkedRow(
  row: Record<string, unknown>,
  projectStylebookSlug: string | null | undefined,
): string | null {
  return getMergedRowStylebookSlug(row) ?? (projectStylebookSlug?.trim() || null)
}

export function getMergedRowStylebookLink(row: Record<string, unknown>): MergedRowStylebookLink | null {
  const link = row.stylebook_link
  if (!link || typeof link !== 'object' || Array.isArray(link)) {
    return null
  }
  const o = link as Record<string, unknown>
  const label = typeof o.label === 'string' ? o.label.trim() : ''
  if (!label) return null
  return {
    label,
    has_geometry: o.has_geometry === true,
    geometry_differs: o.geometry_differs === true,
    geometry:
      o.geometry && typeof o.geometry === 'object' && !Array.isArray(o.geometry)
        ? (o.geometry as Record<string, unknown>)
        : null,
  }
}

export function isMergedRowLinkedToStylebook(row: Record<string, unknown>): boolean {
  return getMergedRowStylebookCanonicalId(row) !== null && getMergedRowStylebookLink(row) !== null
}

/** True when Adopt for Stylebook should appear (linked, saved geometry, differs from canonical). */
export function shouldShowAdoptForStylebook(row: Record<string, unknown>): boolean {
  if (!isMergedRowLinkedToStylebook(row)) {
    return false
  }
  const link = getMergedRowStylebookLink(row)
  if (!link?.geometry_differs) {
    return false
  }
  const loc = row.location
  return extractGeometryFromPlace(
    loc && typeof loc === 'object' && !Array.isArray(loc) ? (loc as Record<string, unknown>) : null,
  ) !== null
}

/**
 * What "Adopt for Stylebook" sends for a row: the ids and the shape that the review shows. Read it
 * before the editor confirms, and never from a later answer, which can have another shape.
 */
export function adoptionOfRow(row: Record<string, unknown>): {
  canonicalId: string
  savedPlaceId: number
  shape: Record<string, unknown>
} | null {
  const canonicalId = getMergedRowStylebookCanonicalId(row)
  const savedPlaceId = getMergedRowPersistedLocationId(row)
  const shape = extractGeometryFromPlace(row.location as Record<string, unknown> | undefined)
  if (canonicalId === null || savedPlaceId === null || shape === null) return null
  return { canonicalId, savedPlaceId, shape }
}

export function isReviewOnlyMergedRow(row: Record<string, unknown>): boolean {
  return getMergedRowPersistedLocationId(row) === null
}
