import { describe, expect, it } from 'vitest'
import {
  getMergedRowPersistedLocationId,
  getMergedRowStylebookCanonicalId,
  isMergedRowLinkedToStylebook,
  isReviewOnlyMergedRow,
  resolveProcessedItemArticleId,
  resolveStylebookSlugForLinkedRow,
  shouldShowAdoptForStylebook,
  adoptionOfRow,
  previewReviewRow,
} from './reviewRow'
import { extractGeometryFromPlace } from './placeGeometry'

describe('processedItemReviewRow', () => {
  it('reads persisted id and stylebook link', () => {
    const row = {
      persisted_location_id: 42,
      stylebook_location_canonical_id: 'uuid-1',
      stylebook_link: {
        label: 'City Hall',
        has_geometry: true,
        geometry_differs: true,
      },
      location: {
        geocode: { result: { geometry: { type: 'Point', coordinates: [1, 2] } } },
      },
    }
    expect(getMergedRowPersistedLocationId(row)).toBe(42)
    expect(getMergedRowStylebookCanonicalId(row)).toBe('uuid-1')
    expect(isMergedRowLinkedToStylebook(row)).toBe(true)
    expect(isReviewOnlyMergedRow(row)).toBe(false)
    expect(shouldShowAdoptForStylebook(row)).toBe(true)
  })

  it('hides adopt when geometry matches', () => {
    const row = {
      stylebook_location_canonical_id: 'uuid-1',
      stylebook_link: {
        label: 'X',
        has_geometry: true,
        geometry_differs: false,
      },
      location: {
        geocode: { result: { geometry: { type: 'Point', coordinates: [1, 2] } } },
      },
    }
    expect(shouldShowAdoptForStylebook(row)).toBe(false)
  })

  it('treats missing persisted id as review-only', () => {
    expect(isReviewOnlyMergedRow({ anchor: 'a' })).toBe(true)
  })

  it('resolves article id from context then input keys', () => {
    expect(
      resolveProcessedItemArticleId(
        { article_id: 9, body: '', resolution: 'substrate' },
        { input_article_id: 3 },
      ),
    ).toBe(9)
    expect(
      resolveProcessedItemArticleId(
        { article_id: null, body: 'x', resolution: 'inline_fallback' },
        { substrate_article_id: '12' },
      ),
    ).toBe(12)
    expect(resolveProcessedItemArticleId(undefined, {})).toBeNull()
    expect(
      resolveProcessedItemArticleId(
        { article_id: null, body: 'x', resolution: 'inline_fallback' },
        {},
        { stylebook_output: { article_id: 77 } },
      ),
    ).toBe(77)
  })

  it("prefers row stylebook_slug over the project's Stylebook for links", () => {
    const row = {
      stylebook_slug: 'illinois-stylebook',
      stylebook_location_canonical_id: 'uuid-1',
      stylebook_link: { label: 'X', has_geometry: true, geometry_differs: false },
    }
    expect(resolveStylebookSlugForLinkedRow(row, 'default')).toBe('illinois-stylebook')
    expect(resolveStylebookSlugForLinkedRow(row, null)).toBe('illinois-stylebook')
    expect(resolveStylebookSlugForLinkedRow({ anchor: 'a' }, 'default')).toBe('default')
  })
})

describe('adoptionOfRow', () => {
  const shape = { type: 'Point', coordinates: [1, 2] }
  const row = {
    persisted_location_id: 42,
    stylebook_location_canonical_id: 'uuid-1',
    stylebook_link: { label: 'Hall', geometry: { type: 'Point', coordinates: [8, 9] } },
    location: { geocode: { result: { geometry: shape } } },
  }

  it('takes the ids and the shape of the saved place, not the one of the Stylebook place', () => {
    expect(adoptionOfRow(row)).toEqual({ canonicalId: 'uuid-1', savedPlaceId: 42, shape })
  })

  it.each([
    { persisted_location_id: null },
    { stylebook_location_canonical_id: null },
    { location: {} },
  ])('has nothing to send for %o', (missing) => {
    expect(adoptionOfRow({ ...row, ...missing })).toBeNull()
  })
})

describe('previewReviewRow', () => {
  const drawn = { type: 'Point', coordinates: [-76.6, 39.3] }
  const outline = { type: 'MultiPolygon', coordinates: [] }
  const patch = {
    description: 'New',
    geocode: { geocode_type: 'manual', result: { formatted_address: 'Here', geometry: drawn } },
  }
  const row = (id: number | null, geometry?: Record<string, unknown>) => ({
    persisted_location_id: id,
    location: { type: 'city', geocode: { geocode_type: 'pelias', result: { geometry } } },
  })
  const shown = (r: Record<string, unknown>) => extractGeometryFromPlace(previewReviewRow(r, patch).location as never)

  it('shows the geography of the saved place, also when it has none now', () => {
    expect(shown(row(7, outline))).toEqual(outline)
    expect(shown(row(7))).toBeNull()
    const location = previewReviewRow(row(7), patch).location as Record<string, unknown>
    expect(location.description).toBe('New')
    expect(location.geocode).toEqual({
      geocode_type: 'manual',
      result: { formatted_address: 'Here' },
    })
    expect(patch.geocode.result.geometry).toEqual(drawn)
  })

  it.each([
    ['at the top', { geometry: drawn }],
    ['at the top and in the geocode', { ...patch, geometry: drawn }],
    ['with an empty geocode', { geocode: null }],
    ['with a geocode without a result', { geocode: { geocode_type: 'manual', result: null } }],
  ])('keeps the geography of the saved place for a note %s', (_where, noted) => {
    const show = (r: Record<string, unknown>) =>
      extractGeometryFromPlace(previewReviewRow(r, noted).location as never)
    expect(show(row(7, outline))).toEqual(outline)
    expect(show(row(7))).toBeNull()
  })

  it('shows the drawn geography of a place that is not saved', () => {
    expect(shown(row(null, outline))).toEqual(drawn)
  })

  it('keeps the row without a change to its geography', () => {
    const saved = row(7, outline)
    expect(previewReviewRow(saved, undefined)).toBe(saved)
    const named = previewReviewRow(saved, { description: 'New' })
    expect(extractGeometryFromPlace(named.location as never)).toEqual(outline)
  })
})
