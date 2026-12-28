import { afterEach, describe, expect, it, vi } from 'vitest'
import { adoptSavedPlaceGeometry, isShapeChangedError } from './stylebookLocationsApi'

describe('adoptSavedPlaceGeometry', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('names the saved place and sends the shape that the review read', async () => {
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ message: 'ok', id: 'town' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    )
    vi.stubGlobal('fetch', fetchMock)
    const shape = { type: 'Point', coordinates: [-76.6, 39.3] }
    await adoptSavedPlaceGeometry('town', 'default', 7, shape)
    const [url, init] = fetchMock.mock.calls[0] ?? []
    expect(String(url)).toContain(
      '/v1/stylebooks/default/canonical-locations/town/geometry/adopt-from-substrate',
    )
    expect(init?.method).toBe('POST')
    expect(JSON.parse(String(init?.body))).toEqual({
      substrate_location_id: 7,
      shown_geometry_json: shape,
    })
  })

  it.each([
    [409, true],
    [400, false],
  ])('says for the answer %i if the shape changed', async (status, changed) => {
    const answer = new Response(JSON.stringify({ detail: 'Look again.' }), { status })
    vi.stubGlobal('fetch', vi.fn(async () => answer))
    const error: unknown = await adoptSavedPlaceGeometry('town', 'default', 7, {}).catch((e) => e)
    expect((error as Error).message).toBe('Look again.')
    expect(isShapeChangedError(error)).toBe(changed)
  })
})
