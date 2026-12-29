import { useCallback, useEffect, useMemo, useState } from "react"
import { useAppMessage } from "@/components/AppMessageProvider"
import SimpleGeoJsonGeometry from "@/components/SimpleGeoJsonGeometry"
import { StylebookApiError } from "@/lib/stylebook-api/client"
import {
  applyCanonicalGeometryToSavedPlaces,
  listCanonicalLinkedSubstrates,
  updateCanonicalLocationGeometry,
  type LinkedSubstrateItem,
} from "@/lib/stylebook-api/locations"
import { defaultSelectedSavedPlaceIds } from "@/lib/applyCatalogGeography"
import { placeExtractTypeLabel } from "@/lib/place-extract-type-label"
import { cn } from "@/lib/utils"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { GeometryEditLeafletMap } from "@backfield/ui/GeometryEditLeafletMap"
import { useOrgMapDefaultViewport } from "@/lib/useOrgMapDefaultViewport"
import {
  boundsFromPolygonGeometry,
  isAxisAlignedRectanglePolygon,
} from "@backfield/ui/axisAlignedRectangle"
import { Info, MousePointer, Square, Trash2 } from "lucide-react"

type GeoJsonGeometry =
  | { type: "Point"; coordinates: [number, number] }
  | { type: "Polygon"; coordinates: [number, number][][] }
  | { type: "MultiPolygon"; coordinates: [number, number][][][] }
  | { type: "LineString"; coordinates: [number, number][] }
  | { type: "MultiLineString"; coordinates: [number, number][][] }

function isPointGeometry(geometry: Record<string, unknown> | null): geometry is {
  type: "Point"
  coordinates: [number, number]
} {
  if (!geometry || typeof geometry !== "object") return false
  const g = geometry as Record<string, unknown>
  if (g.type !== "Point") return false
  const c = g.coordinates
  return Array.isArray(c) && c.length === 2 && typeof c[0] === "number" && typeof c[1] === "number"
}

function isPolygonGeometry(geometry: Record<string, unknown> | null): geometry is {
  type: "Polygon"
  coordinates: number[][][]
} {
  if (!geometry || typeof geometry !== "object") return false
  const g = geometry as Record<string, unknown>
  if (g.type !== "Polygon") return false
  const c = g.coordinates
  return Array.isArray(c) && c.length > 0
}

function isMultiPolygonGeometry(geometry: Record<string, unknown> | null): boolean {
  if (!geometry || typeof geometry !== "object") return false
  const g = geometry as Record<string, unknown>
  return g.type === "MultiPolygon"
}

function axisAlignedRectangleDraft(geometry: Record<string, unknown> | null): boolean {
  if (!isPolygonGeometry(geometry)) return false
  return isAxisAlignedRectanglePolygon(geometry)
}

function geometryToFeatureCollections(
  geometry: Record<string, unknown> | null,
  opts?: { featureId?: string; label?: string; group?: string },
): { points: unknown; polygons: unknown } {
  if (!geometry || typeof geometry !== "object") {
    return {
      points: { type: "FeatureCollection", features: [] },
      polygons: { type: "FeatureCollection", features: [] },
    }
  }

  const featureId = opts?.featureId ?? "canonical"
  const label = opts?.label ?? "Canonical"
  const group = opts?.group ?? "canonical"

  const g = geometry as Partial<GeoJsonGeometry>
  const type = typeof g.type === "string" ? g.type : null

  if (type === "Point" && Array.isArray(g.coordinates) && g.coordinates.length === 2) {
    const coords = g.coordinates as [number, number]
    return {
      points: {
        type: "FeatureCollection",
        features: [
          {
            type: "Feature",
            properties: { id: featureId, label, group },
            geometry: { type: "Point", coordinates: coords },
          },
        ],
      },
      polygons: { type: "FeatureCollection", features: [] },
    }
  }

  if (
    (type === "Polygon" ||
      type === "MultiPolygon" ||
      type === "LineString" ||
      type === "MultiLineString") &&
    Array.isArray(g.coordinates) &&
    g.coordinates.length > 0
  ) {
    return {
      points: { type: "FeatureCollection", features: [] },
      polygons: {
        type: "FeatureCollection",
        features: [
          {
            type: "Feature",
            properties: { id: featureId, label, group },
            geometry: { type, coordinates: g.coordinates },
          },
        ],
      },
    }
  }

  return {
    points: { type: "FeatureCollection", features: [] },
    polygons: { type: "FeatureCollection", features: [] },
  }
}

export { geometryToFeatureCollections }

export interface LocationGeographySectionProps {
  canonicalId: string
  stylebookSlug: string
  geometry: Record<string, unknown> | null
  canEdit: boolean
  projectFilterSlug?: string
  onGeometrySaved: () => void | Promise<void>
}

/** Compare two coordinate arrays by value. */
function sameCoordinates(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, i) => sameCoordinates(item, b[i]))
  }
  return false
}

/**
 * True when two GeoJSON geometries have the same type and coordinates. Other members,
 * such as a bbox, do not change the shape.
 */
function sameGeometry(
  a: Record<string, unknown> | null,
  b: Record<string, unknown> | null,
): boolean {
  if (!a || !b) return a === b
  return a.type === b.type && sameCoordinates(a.coordinates, b.coordinates)
}

export default function LocationGeographySection({
  canonicalId,
  stylebookSlug,
  geometry,
  canEdit,
  projectFilterSlug,
  onGeometrySaved,
}: LocationGeographySectionProps) {
  const { showError, showConfirm, showMessage } = useAppMessage()
  const orgMapDefault = useOrgMapDefaultViewport()
  const [geometryEditing, setGeometryEditing] = useState(false)
  const [geometryDraft, setGeometryDraft] = useState<Record<string, unknown> | null>(geometry)
  // The shape as it was when editing began. `geometry` can change while the editor is open.
  const [geometryAtStart, setGeometryAtStart] = useState<Record<string, unknown> | null>(geometry)
  const [geometrySaving, setGeometrySaving] = useState(false)
  const [geometryAddMode, setGeometryAddMode] = useState<"point" | "rectangle" | null>(null)
  const [rectanglePreview, setRectanglePreview] = useState<{
    southWest: { lat: number; lng: number }
    northEast: { lat: number; lng: number }
  } | null>(null)
  // The shape that the editor saw when the dialog opened. `geometry` can change while it is open.
  const [applyShape, setApplyShape] = useState<Record<string, unknown> | null>(null)
  const [applyOpen, setApplyOpen] = useState(false)
  const [applyLoading, setApplyLoading] = useState(false)
  const [applySaving, setApplySaving] = useState(false)
  const [linkedPlaces, setLinkedPlaces] = useState<LinkedSubstrateItem[]>([])
  const [selectedPlaceIds, setSelectedPlaceIds] = useState<number[]>([])

  useEffect(() => {
    if (!geometryEditing) {
      setGeometryDraft(geometry)
    }
  }, [geometry, geometryEditing])

  const openApplyDialog = useCallback(
    async (shown: Record<string, unknown>, { quietIfEmpty }: { quietIfEmpty: boolean }) => {
      setApplyLoading(true)
      try {
        const response = await listCanonicalLinkedSubstrates(
          canonicalId,
          stylebookSlug,
          projectFilterSlug,
        )
        const places = response.substrates
        if (places.length === 0) {
          if (!quietIfEmpty) {
            showMessage("This location has no linked saved places.")
          }
          return
        }
        setLinkedPlaces(places)
        setSelectedPlaceIds(defaultSelectedSavedPlaceIds(places))
        setApplyShape(shown)
        setApplyOpen(true)
      } catch (e) {
        showError(e instanceof Error ? e.message : "Could not load linked saved places.")
      } finally {
        setApplyLoading(false)
      }
    },
    [canonicalId, projectFilterSlug, showError, showMessage, stylebookSlug],
  )

  const saveGeometry = async () => {
    setGeometrySaving(true)
    const changed = !sameGeometry(geometryDraft, geometryAtStart)
    try {
      // An unchanged shape is not sent. The stored one can be newer, and it would be replaced.
      if (changed) {
        // A shape changed by hand in the editor is a caller box.
        await updateCanonicalLocationGeometry(
          canonicalId,
          stylebookSlug,
          geometryDraft,
          "caller_box",
        )
      }
      setGeometryEditing(false)
      setGeometryAddMode(null)
      setRectanglePreview(null)
      await onGeometrySaved()
      // A deleted shape is not applied: the saved places keep theirs. Nor is an unchanged one: the
      // stored shape can be newer than the one that the editor saw.
      if (changed && geometryDraft) await openApplyDialog(geometryDraft, { quietIfEmpty: true })
    } catch (e) {
      console.error(e)
      const msg =
        e instanceof Error ? e.message : typeof e === "string" ? e : "Save geometry failed"
      showError(msg)
    } finally {
      setGeometrySaving(false)
    }
  }

  const applySelectedGeography = async () => {
    if (selectedPlaceIds.length === 0 || !applyShape) return
    setApplySaving(true)
    try {
      const result = await applyCanonicalGeometryToSavedPlaces(
        canonicalId,
        stylebookSlug,
        selectedPlaceIds,
        applyShape,
        projectFilterSlug,
      )
      setApplyOpen(false)
      const count = result.updated_ids.length
      showMessage(
        count === 1
          ? "Updated geography on 1 saved place."
          : `Updated geography on ${count} saved places.`,
      )
      await onGeometrySaved()
    } catch (e) {
      showError(e instanceof Error ? e.message : "Could not apply catalog geography.")
      if (e instanceof StylebookApiError && e.status === 409) {
        // The page behind the dialog then shows the shape that the location has now.
        setApplyOpen(false)
        await onGeometrySaved()
      }
    } finally {
      setApplySaving(false)
    }
  }

  const togglePlace = (placeId: number, checked: boolean) => {
    setSelectedPlaceIds((prev) => {
      if (checked) {
        return prev.includes(placeId) ? prev : [...prev, placeId]
      }
      return prev.filter((id) => id !== placeId)
    })
  }

  const geometrySource = geometryEditing ? geometryDraft : geometry
  const geometryDraftIsMultiPolygon = geometryEditing && isMultiPolygonGeometry(geometryDraft)
  const allowGeometryMapEditing = canEdit && geometryEditing && !geometryDraftIsMultiPolygon

  const leafletCollections = useMemo(() => {
    const base = geometryToFeatureCollections(geometrySource, {
      featureId: "canonical",
      label: "Canonical",
      group: "canonical",
    })

    const stripCanonicalPolygon = (polygons: unknown) => {
      const fc = polygons as {
        type?: string
        features?: Array<{ properties?: { id?: string } }>
      }
      if (!fc || fc.type !== "FeatureCollection" || !Array.isArray(fc.features)) return fc
      return {
        ...fc,
        features: fc.features.filter((f) => f?.properties?.id !== "canonical"),
      }
    }

    const hideCanonicalPolygon =
      geometryEditing &&
      (geometryAddMode === "rectangle" ||
        rectanglePreview != null ||
        axisAlignedRectangleDraft(geometryDraft))

    return {
      points: base.points,
      polygons: hideCanonicalPolygon ? stripCanonicalPolygon(base.polygons) : base.polygons,
    }
  }, [geometryAddMode, geometryDraft, geometryEditing, geometrySource, rectanglePreview])

  const leafletInitialCenter = useMemo((): [number, number] | null => {
    const g = (geometryEditing ? geometryDraft : geometry) as Record<string, unknown> | null
    if (!g) return null
    if (isPointGeometry(g)) {
      const c = g.coordinates
      return [c[1], c[0]]
    }
    if (isPolygonGeometry(g)) {
      const b = boundsFromPolygonGeometry(g)
      if (!b) return null
      const lat = (b.south + b.north) / 2
      const lng = (b.west + b.east) / 2
      return [lat, lng]
    }
    if (isMultiPolygonGeometry(g)) {
      const coords = (g as { coordinates?: number[][][][] }).coordinates?.[0]?.[0]?.[0]
      if (
        Array.isArray(coords) &&
        coords.length >= 2 &&
        typeof coords[0] === "number" &&
        typeof coords[1] === "number"
      ) {
        return [coords[1], coords[0]]
      }
    }
    return null
  }, [geometry, geometryDraft, geometryEditing])

  const cancelGeometryEdit = useCallback(() => {
    setGeometryDraft(geometry)
    setGeometryAddMode(null)
    setRectanglePreview(null)
    setGeometryEditing(false)
  }, [geometry])

  return (
    <>
    <Card
      className={cn(
        "relative z-0 isolate",
        geometryEditing && "border-2 border-foreground/80 bg-white shadow-sm transition-colors",
      )}
    >
      <CardHeader className="flex flex-row items-center justify-between gap-3 space-y-0">
        <div>
          <CardTitle className="flex items-center gap-2">
            <span>Geography</span>
            {geometryEditing ? (
              <Badge variant="secondary" className="font-normal">
                Editing draft
              </Badge>
            ) : null}
          </CardTitle>
          <CardDescription>
            {geometryEditing
              ? geometryAddMode === "point"
                ? "Click the map to place a point."
                : geometryAddMode === "rectangle"
                  ? "Hold Shift and drag on the map to draw an axis-aligned rectangle."
                  : "Edit canonical geometry (draft) and save or cancel."
              : "View canonical geometry."}
          </CardDescription>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {geometryEditing ? (
            <>
              <Button variant="outline" onClick={cancelGeometryEdit} disabled={geometrySaving}>
                Cancel
              </Button>
              <Button onClick={() => void saveGeometry()} disabled={geometrySaving}>
                {geometrySaving ? "Saving…" : "Save"}
              </Button>
            </>
          ) : (
            <>
              <Button
                variant="outline"
                onClick={() => geometry && void openApplyDialog(geometry, { quietIfEmpty: false })}
                disabled={!canEdit || !geometry || applyLoading || geometrySaving}
              >
                {applyLoading ? "Loading…" : "Apply to linked saved places"}
              </Button>
              <Button
                variant="outline"
                onClick={() => {
                  setGeometryDraft(geometry)
                  setGeometryAtStart(geometry)
                  setGeometryAddMode(null)
                  setRectanglePreview(null)
                  setGeometryEditing(true)
                }}
                disabled={!canEdit}
              >
                Edit geography
              </Button>
            </>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {geometryEditing && isMultiPolygonGeometry(geometryDraft) ? (
          <Alert>
            <Info className="h-4 w-4" />
            <AlertDescription>
              Editing is disabled for MultiPolygon geometries. These complex geometries contain
              multiple polygons and require specialized editing tools. You can delete the geometry,
              then add a point or rectangle replacement.
            </AlertDescription>
          </Alert>
        ) : null}

        {geometryEditing ? (
          <div className="flex flex-wrap gap-2">
            {!geometryDraft ? (
              <>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={geometryAddMode === "point" || geometrySaving}
                  onClick={() => {
                    setGeometryAddMode("point")
                    setRectanglePreview(null)
                  }}
                >
                  <MousePointer className="h-4 w-4 mr-2" />
                  Add point
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={geometryAddMode === "rectangle" || geometrySaving}
                  onClick={() => {
                    setGeometryAddMode("rectangle")
                    setRectanglePreview(null)
                  }}
                >
                  <Square className="h-4 w-4 mr-2" />
                  Add rectangle
                </Button>
              </>
            ) : (
              <Button
                type="button"
                variant="destructive"
                size="sm"
                disabled={geometrySaving}
                onClick={() => {
                  void (async () => {
                    const ok = await showConfirm("Delete this geometry?", {
                      title: "Delete geometry",
                      confirmLabel: "Delete",
                      destructive: true,
                    })
                    if (!ok) return
                    setGeometryDraft(null)
                    setGeometryAddMode(null)
                    setRectanglePreview(null)
                  })()
                }}
              >
                <Trash2 className="h-4 w-4 mr-2" />
                Delete geometry
              </Button>
            )}
          </div>
        ) : null}

        <div
          className={cn(
            "rounded-md overflow-hidden",
            geometryEditing && "bg-white ring-1 ring-foreground/25 border border-foreground/30",
          )}
        >
          <GeometryEditLeafletMap
            points={leafletCollections.points as Parameters<typeof GeometryEditLeafletMap>[0]["points"]}
            polygons={
              leafletCollections.polygons as Parameters<typeof GeometryEditLeafletMap>[0]["polygons"]
            }
            geometryEditing={allowGeometryMapEditing}
            geometryDraft={geometryDraft}
            onGeometryDraftChange={setGeometryDraft}
            geometryAddMode={geometryAddMode}
            onGeometryAddModeChange={setGeometryAddMode}
            editPointFeatureId="canonical"
            initialCenter={leafletInitialCenter ?? orgMapDefault.center}
            initialZoom={leafletInitialCenter == null ? orgMapDefault.zoom : null}
            rectanglePreview={rectanglePreview}
            onRectanglePreviewChange={setRectanglePreview}
            showPopups={false}
          />
        </div>
        {geometryEditing && !geometryDraftIsMultiPolygon ? (
          <SimpleGeoJsonGeometry value={geometryDraft} onChange={setGeometryDraft} />
        ) : null}
      </CardContent>
    </Card>
    <Dialog open={applyOpen} onOpenChange={(open) => !applySaving && setApplyOpen(open)}>
      <DialogContent className="max-w-lg max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Apply catalog geography?</DialogTitle>
          <DialogDescription>
            Search uses each saved place’s geography. Applying this catalog shape updates the
            selected saved places so they match this location.
          </DialogDescription>
        </DialogHeader>
        <ul className="space-y-2">
          {linkedPlaces.map((place) => {
            const checked = selectedPlaceIds.includes(place.id)
            return (
              <li key={place.id} className="flex items-start gap-3 rounded-md border p-3">
                <Checkbox
                  checked={checked}
                  onCheckedChange={(next) => togglePlace(place.id, next)}
                  disabled={applySaving}
                  aria-label={`Select ${place.name}`}
                />
                <div className="min-w-0">
                  <p className="text-sm font-medium leading-5">{place.name}</p>
                  <p className="text-xs text-muted-foreground">
                    {place.project_name}
                    {place.location_type
                      ? ` · ${placeExtractTypeLabel(place.location_type)}`
                      : ""}
                  </p>
                </div>
              </li>
            )
          })}
        </ul>
        <DialogFooter>
          <Button variant="outline" onClick={() => setApplyOpen(false)} disabled={applySaving}>
            Cancel
          </Button>
          <Button
            onClick={() => void applySelectedGeography()}
            disabled={applySaving || selectedPlaceIds.length === 0}
          >
            {applySaving ? "Applying…" : "Apply geography"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    </>
  )
}
