import { afterEach, describe, expect, it, vi } from 'vitest'
import { adoptSavedPlaceGeometry } from './stylebookLocationsApi'

describe('adoptSavedPlaceGeometry', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('names the saved place and sends no shape', async () => {
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ message: 'ok', id: 'town' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    )
    vi.stubGlobal('fetch', fetchMock)
    await adoptSavedPlaceGeometry('town', 'default', 7)
    const [url, init] = fetchMock.mock.calls[0] ?? []
    expect(String(url)).toContain(
      '/v1/stylebooks/default/canonical-locations/town/geometry/adopt-from-substrate',
    )
    expect(init?.method).toBe('POST')
    expect(JSON.parse(String(init?.body))).toEqual({ substrate_location_id: 7 })
  })
})
