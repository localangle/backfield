import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import LocationDetail from "./LocationDetail"
import { getCanonicalLocation, getLocation, listCanonicalLinkedSubstrates } from "@/lib/api"
import { StylebookApiError } from "@/lib/stylebook-api/client"
import { adoptSavedPlaceGeometry } from "@/lib/stylebook-api/locations"

vi.mock("@/lib/api", () => ({
  deleteCanonicalLocation: vi.fn(),
  getCanonicalLocation: vi.fn(),
  getCanonicalLocationMentions: vi.fn(async () => ({ mentions: [], total: 0 })),
  getLocation: vi.fn(),
  listCanonicalLinkedSubstrates: vi.fn(),
  patchCanonicalLocation: vi.fn(),
  unlinkSubstrateFromCanonical: vi.fn(),
}))
vi.mock("@/lib/stylebook-api/locations", () => ({ adoptSavedPlaceGeometry: vi.fn() }))
const message = { showError: vi.fn(), showConfirm: vi.fn(), showMessage: vi.fn() }
vi.mock("@/components/AppMessageProvider", () => ({ useAppMessage: () => message }))
vi.mock("@/lib/useOrgMapDefaultViewport", () => ({
  useOrgMapDefaultViewport: () => ({ center: [39, -76], zoom: 8 }),
}))
vi.mock("@/lib/catalogNavigation", () => ({
  useProjectCatalogScope: () => ({
    projectFilterSlug: "",
    catalogScopeSuffix: "",
    stylebookSlug: "default",
    catalogBasePath: "/stylebook/default",
  }),
}))
vi.mock("@/lib/breadcrumbs", () => ({ useScopeBreadcrumbRoot: () => [] }))
vi.mock("@/lib/stylebookEditContext", () => ({ useCanEditStylebook: () => true }))
vi.mock("@/lib/useSimilarCanonicalNotice", () => ({
  useSimilarCanonicalNotice: () => ({ matches: [], dismiss: vi.fn() }),
}))
vi.mock("@/lib/usePromptDeleteEmptyCanonical", () => ({
  usePromptDeleteEmptyCanonical: () => undefined,
}))
vi.mock("@/lib/usePaginatedCanonicalMentions", () => ({
  usePaginatedCanonicalMentions: () => ({
    mentions: [],
    mentionTotal: 0,
    mentionsPage: 1,
    setMentionsPage: vi.fn(),
    mentionsLoading: false,
    refreshMentions: vi.fn(),
    clearMentions: vi.fn(),
    mentionsPerPage: 10,
  }),
}))
vi.mock("@/components/SimilarCanonicalNotice", () => ({ SimilarCanonicalNotice: () => null }))
vi.mock("@/components/LocationMetaTab", () => ({ default: () => null }))
vi.mock("@/components/CanonicalLinkModal", () => ({ CanonicalLinkModal: () => null }))
vi.mock("@backfield/ui/LeafletMap", () => ({ LeafletMap: () => null }))
vi.mock("@/components/LocationGeographySection", async () => {
  const { useState } = await import("react")
  return {
    geometryToFeatureCollections: () => ({ points: null, polygons: null }),
    default: ({ canonicalId }: { canonicalId: string }) => {
      const [first] = useState(canonicalId)
      return <p>{`geography of ${canonicalId}, opened for ${first}`}</p>
    },
  }
})
type Place = { id: number; name: string; project_slug: string }
type LayoutProps = {
  geography: ReactNode
  children: ReactNode
  mentions: {
    substrates: Place[]
    config: { renderSubstrateHeaderExtra: (place: Place) => ReactNode }
  }
}
vi.mock("@/components/CanonicalDetailLayout", () => ({
  default: ({ geography, children, mentions }: LayoutProps) => (
    <>
      {geography}
      {mentions.substrates.map((place) => (
        <div key={place.id} data-testid={place.name}>
          {mentions.config.renderSubstrateHeaderExtra(place)}
        </div>
      ))}
      {children}
    </>
  ),
}))

const places: Place[] = [
  { id: 1, name: "Place A", project_slug: "p" },
  { id: 2, name: "Place B", project_slug: "p" },
]
const point = (lng: number) => ({ type: "Point", coordinates: [lng, 39] })

function GoToOther() {
  const navigate = useNavigate()
  return <button onClick={() => navigate("/other")}>Other record</button>
}

describe("LocationDetail", () => {
  let answers: Record<number, { resolve: (row: unknown) => void; reject: (e: Error) => void }>

  beforeEach(() => {
    answers = {}
    vi.mocked(getCanonicalLocation).mockImplementation(
      async (id) => ({ id, label: id, geometry_json: null }) as never,
    )
    vi.mocked(listCanonicalLinkedSubstrates).mockResolvedValue({ substrates: places } as never)
    vi.mocked(getLocation).mockImplementation(
      (id) =>
        new Promise((resolve, reject) => {
          answers[id] = { resolve: resolve as (row: unknown) => void, reject }
        }),
    )
  })
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  function open() {
    render(
      <MemoryRouter initialEntries={["/town"]}>
        <GoToOther />
        <Routes>
          <Route path="/:id" element={<LocationDetail />} />
        </Routes>
      </MemoryRouter>,
    )
  }

  async function preview(name: string) {
    const row = await screen.findByTestId(name)
    fireEvent.click(row.querySelector("button") as HTMLButtonElement)
  }
  const adopt = () => screen.getByRole("button", { name: "Adopt for canonical" })

  it.each(["answer", "error"])("ignores a late %s for a place that is not open now", async (late) => {
    open()
    await preview("Place A")
    fireEvent.click(screen.getAllByRole("button", { name: "Close" })[0])
    await preview("Place B")
    await act(async () => {
      if (late === "answer") answers[1].resolve({ geometry_json: point(-1) })
      else answers[1].reject(new Error("late"))
    })
    // B is still loading, so nothing can be adopted.
    expect(screen.getByText("Loading geometry…")).toBeInTheDocument()
    expect(adopt()).toBeDisabled()
    expect(message.showError).not.toHaveBeenCalled()

    await act(async () => answers[2].resolve({ geometry_json: point(-2) }))
    expect(document.querySelector("pre")?.textContent).toContain("-2")
    fireEvent.click(adopt())
    await waitFor(() => expect(adoptSavedPlaceGeometry).toHaveBeenCalledTimes(1))
    // The API compares the shape that the editor saw.
    expect(adoptSavedPlaceGeometry).toHaveBeenCalledWith("town", "default", 2, point(-2))
  })

  it("keeps the shown shape when the answer for an earlier place comes last", async () => {
    open()
    await preview("Place A")
    fireEvent.click(screen.getAllByRole("button", { name: "Close" })[0])
    await preview("Place B")
    await act(async () => answers[2].resolve({ geometry_json: point(-2) }))
    await act(async () => answers[1].resolve({ geometry_json: point(-1) }))
    const shown = document.querySelector("pre")?.textContent
    expect(shown).toContain("-2")
    expect(shown).not.toContain("-1")
  })

  it("loads the preview again when the shape changed after the editor saw it", async () => {
    vi.mocked(adoptSavedPlaceGeometry).mockRejectedValueOnce(
      new StylebookApiError(409, "The shape changed. Look at it again."),
    )
    open()
    await preview("Place A")
    await act(async () => answers[1].resolve({ geometry_json: point(-1) }))
    fireEvent.click(adopt())
    await waitFor(() => expect(getLocation).toHaveBeenCalledTimes(2))
    expect(message.showError).toHaveBeenCalledWith("The shape changed. Look at it again.")
    expect(adopt()).toBeDisabled()

    await act(async () => answers[1].resolve({ geometry_json: point(-3) }))
    expect(document.querySelector("pre")?.textContent).toContain("-3")
    fireEvent.click(adopt())
    await waitFor(() => expect(adoptSavedPlaceGeometry).toHaveBeenCalledTimes(2))
    expect(adoptSavedPlaceGeometry).toHaveBeenLastCalledWith("town", "default", 1, point(-3))
  })

  it("keeps the preview when the adoption fails for another reason", async () => {
    vi.mocked(adoptSavedPlaceGeometry).mockRejectedValueOnce(new StylebookApiError(500, "Down"))
    open()
    await preview("Place A")
    await act(async () => answers[1].resolve({ geometry_json: point(-1) }))
    fireEvent.click(adopt())
    await waitFor(() => expect(message.showError).toHaveBeenCalledWith("Down"))
    expect(getLocation).toHaveBeenCalledTimes(1)
    expect(document.querySelector("pre")?.textContent).toContain("-1")
  })

  it("starts the geography editor again for another record", async () => {
    open()
    await screen.findByText("geography of town, opened for town")
    fireEvent.click(screen.getByRole("button", { name: "Other record" }))
    expect(await screen.findByText("geography of other, opened for other")).toBeInTheDocument()
  })
})
