import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import LocationGeographySection from "./LocationGeographySection"
import {
  listCanonicalLinkedSubstrates,
  updateCanonicalLocationGeometry,
} from "@/lib/stylebook-api/locations"

const drawn = { type: "Point", coordinates: [-76.6, 39.3] }

vi.mock("@/lib/stylebook-api/locations", () => ({
  applyCanonicalGeometryToSavedPlaces: vi.fn(),
  listCanonicalLinkedSubstrates: vi.fn(),
  updateCanonicalLocationGeometry: vi.fn(),
}))
const message = { showError: vi.fn(), showConfirm: vi.fn(), showMessage: vi.fn() }
vi.mock("@/components/AppMessageProvider", () => ({ useAppMessage: () => message }))
vi.mock("@/lib/useOrgMapDefaultViewport", () => ({
  useOrgMapDefaultViewport: () => ({ center: [39, -76], zoom: 8 }),
}))
vi.mock("@/components/SimpleGeoJsonGeometry", () => ({ default: () => null }))
vi.mock("@backfield/ui/GeometryEditLeafletMap", () => ({
  GeometryEditLeafletMap: ({
    onGeometryDraftChange,
  }: {
    onGeometryDraftChange: (shape: Record<string, unknown>) => void
  }) => (
    <button type="button" onClick={() => onGeometryDraftChange(drawn)}>
      Draw
    </button>
  ),
}))

function outline(west: number): Record<string, unknown> {
  const ring = [
    [west, 39],
    [west + 1, 39],
    [west + 1, 40],
    [west, 39],
  ]
  return { type: "MultiPolygon", coordinates: [[ring]] }
}

describe("LocationGeographySection", () => {
  beforeEach(() => {
    vi.mocked(listCanonicalLinkedSubstrates).mockResolvedValue({ substrates: [] } as never)
  })
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  function open() {
    const onGeometrySaved = vi.fn()
    const section = (geometry: Record<string, unknown>) => (
      <LocationGeographySection
        canonicalId="town"
        stylebookSlug="default"
        geometry={geometry}
        canEdit
        onGeometrySaved={onGeometrySaved}
      />
    )
    const { rerender } = render(section(outline(-77)))
    fireEvent.click(screen.getByRole("button", { name: "Edit geography" }))
    return { onGeometrySaved, reload: () => rerender(section(outline(-78))) }
  }

  it("does not send a shape that was not redrawn, also when the stored one changed", async () => {
    const { onGeometrySaved, reload } = open()
    reload()
    fireEvent.click(screen.getByRole("button", { name: /save/i }))
    await waitFor(() => expect(onGeometrySaved).toHaveBeenCalled())
    expect(updateCanonicalLocationGeometry).not.toHaveBeenCalled()
    expect(await screen.findByRole("button", { name: "Edit geography" })).toBeInTheDocument()
    // Nor does it offer to apply the newer shape, which the editor did not see. The editor can
    // still ask for it from the page.
    const apply = await screen.findByRole("button", { name: "Apply to linked saved places" })
    expect(apply).toBeEnabled()
    expect(listCanonicalLinkedSubstrates).not.toHaveBeenCalled()
    fireEvent.click(apply)
    await waitFor(() => expect(listCanonicalLinkedSubstrates).toHaveBeenCalledTimes(1))
  })

  it("does not offer to apply a deleted shape to the saved places", async () => {
    const { onGeometrySaved } = open()
    message.showConfirm.mockResolvedValue(true)
    fireEvent.click(screen.getByRole("button", { name: "Delete geometry" }))
    await screen.findByRole("button", { name: "Add point" })
    fireEvent.click(screen.getByRole("button", { name: /save/i }))
    await waitFor(() => expect(onGeometrySaved).toHaveBeenCalled())
    await screen.findByRole("button", { name: "Edit geography" })
    expect(updateCanonicalLocationGeometry).toHaveBeenCalledWith(
      "town",
      "default",
      null,
      "caller_box",
    )
    expect(listCanonicalLinkedSubstrates).not.toHaveBeenCalled()
  })

  it("sends a redrawn shape", async () => {
    const { onGeometrySaved } = open()
    fireEvent.click(screen.getByRole("button", { name: "Draw" }))
    fireEvent.click(screen.getByRole("button", { name: /save/i }))
    await waitFor(() => expect(onGeometrySaved).toHaveBeenCalled())
    expect(updateCanonicalLocationGeometry).toHaveBeenCalledWith(
      "town",
      "default",
      drawn,
      "caller_box",
    )
    await waitFor(() => expect(listCanonicalLinkedSubstrates).toHaveBeenCalledTimes(1))
  })
})
