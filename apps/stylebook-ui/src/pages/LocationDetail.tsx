import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { useNavigate, useParams, useSearchParams } from "react-router-dom"
import {
  deleteCanonicalLocation,
  getCanonicalLocation,
  getCanonicalLocationMentions,
  getLocation,
  listCanonicalLinkedSubstrates,
  patchCanonicalLocation,
  unlinkSubstrateFromCanonical,
  type CanonicalLocation,
  type LinkedMention,
  type LinkedSubstrateItem,
} from "@/lib/api"
import { locationTypeManualSelectOptions, placeExtractTypeLabel } from "@/lib/place-extract-type-label"
import { isStylebookApiNotFoundError } from "@/lib/stylebook-api/client"
import { useProjectCatalogScope } from "@/lib/catalogNavigation"
import type { CleanupEntityType } from "@/lib/cleanupChecks"
import { usePromptDeleteEmptyCanonical } from "@/lib/usePromptDeleteEmptyCanonical"
import {
  useSimilarCanonicalNotice,
  type SimilarCanonicalMatch,
} from "@/lib/useSimilarCanonicalNotice"
import { usePaginatedCanonicalMentions } from "@/lib/usePaginatedCanonicalMentions"
import { useSelectedMentionSubstrate } from "@/lib/useSelectedMentionSubstrate"
import { useScopeBreadcrumbRoot } from "@/lib/breadcrumbs"
import { useCanEditStylebook } from "@/lib/stylebookEditContext"
import { useAppMessage } from "@/components/AppMessageProvider"
import { CanonicalLinkModal } from "@/components/CanonicalLinkModal"
import CanonicalDetailLayout from "@/components/CanonicalDetailLayout"
import LocationGeographySection, {
  geometryToFeatureCollections,
} from "@/components/LocationGeographySection"
import LocationMetaTab from "@/components/LocationMetaTab"
import { locationCanonicalDetailConfig } from "@/lib/entityConfigs/location/canonicalDetail"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { SimilarCanonicalNotice } from "@/components/SimilarCanonicalNotice"
import { LeafletMap } from "@backfield/ui/LeafletMap"
import { StylebookApiError } from "@/lib/stylebook-api/client"
import { adoptSavedPlaceGeometry } from "@/lib/stylebook-api/locations"
import { mergeCleanupLocationCanonical } from "@/lib/stylebook-api/cleanup"
import { profileLinesForLocation } from "@/lib/connectionGraphEntityProfile"
import { useOrgMapDefaultViewport } from "@/lib/useOrgMapDefaultViewport"
import { Loader2 } from "lucide-react"

const ENTITY_TYPE: CleanupEntityType = "location"

export default function LocationDetail() {
  const { showError, showConfirm } = useAppMessage()
  const orgMapDefault = useOrgMapDefaultViewport()
  const {
    projectFilterSlug,
    catalogScopeSuffix,
    stylebookSlug,
    catalogBasePath,
  } = useProjectCatalogScope()
  const [searchParams] = useSearchParams()
  const crumbRoot = useScopeBreadcrumbRoot()
  const canEdit = useCanEditStylebook()
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const [canonical, setCanonical] = useState<CanonicalLocation | null>(null)
  const [loading, setLoading] = useState(true)
  const [editing, setEditing] = useState(false)
  const evidenceProjectSlug = projectFilterSlug || ""
  const [label, setLabel] = useState("")
  const [locationType, setLocationType] = useState("")
  const [formattedAddress, setFormattedAddress] = useState("")
  const orderedLocationTypeOptions = useMemo(
    () => locationTypeManualSelectOptions(locationType),
    [locationType],
  )
  const [saving, setSaving] = useState(false)
  const [deleteOpen, setDeleteOpen] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [substrates, setSubstrates] = useState<LinkedSubstrateItem[]>([])
  const [substratesLoading, setSubstratesLoading] = useState(false)
  const [moveSubstrate, setMoveSubstrate] = useState<LinkedSubstrateItem | null>(null)
  const [unlinkingId, setUnlinkingId] = useState<number | null>(null)
  const [substrateGeometryOpen, setSubstrateGeometryOpen] = useState(false)
  const [substrateGeometryLoading, setSubstrateGeometryLoading] = useState(false)
  const [substrateGeometrySubstrate, setSubstrateGeometrySubstrate] =
    useState<LinkedSubstrateItem | null>(null)
  const [substrateGeometryJson, setSubstrateGeometryJson] = useState<Record<string, unknown> | null>(
    null,
  )
  // Counts the previews, so that a late answer for an earlier place does not replace this one.
  const substrateGeometryRequest = useRef(0)
  const [adoptingSubstrateGeometry, setAdoptingSubstrateGeometry] = useState(false)
  const [mergingSimilarId, setMergingSimilarId] = useState<string | null>(null)

  const canonicalListHref = useMemo(() => {
    const base = `${catalogBasePath}/locations/canonical`
    const qs = searchParams.toString()
    if (qs) return `${base}?${qs}`
    return catalogScopeSuffix ? `${base}${catalogScopeSuffix}` : base
  }, [catalogBasePath, searchParams, catalogScopeSuffix])

  const loadCanonical = useCallback(
    async (canonicalId: string, sbSlug: string, quiet = false): Promise<boolean> => {
      try {
        if (!quiet) setLoading(true)
        const row = await getCanonicalLocation(canonicalId, sbSlug, evidenceProjectSlug || undefined)
        setCanonical(row)
        setLabel(row.label)
        setLocationType(row.location_type ?? "")
        setFormattedAddress(row.formatted_address ?? "")
        return true
      } catch (e) {
        if (isStylebookApiNotFoundError(e)) {
          setCanonical(null)
          return false
        }
        console.error(e)
        if (!quiet) setCanonical(null)
        return false
      } finally {
        if (!quiet) setLoading(false)
      }
    },
    [evidenceProjectSlug],
  )

  useEffect(() => {
    if (!id || !stylebookSlug || deleting) return
    void loadCanonical(id, stylebookSlug)
  }, [id, stylebookSlug, deleting, evidenceProjectSlug, loadCanonical])

  const {
    selectedSubstrateId: selectedMentionSubstrateId,
    setSelectedSubstrateId: setSelectedMentionSubstrateId,
    resetKey: mentionsResetKey,
  } = useSelectedMentionSubstrate(substrates)

  const fetchLocationMentionsPage = useCallback(
    (
      canonicalId: string,
      sbSlug: string,
      limit: number,
      offset: number,
      projectFilter?: string,
    ) =>
      getCanonicalLocationMentions(
        canonicalId,
        sbSlug,
        limit,
        offset,
        undefined,
        "desc",
        projectFilter,
        selectedMentionSubstrateId ?? undefined,
      ),
    [selectedMentionSubstrateId],
  )

  const {
    mentions,
    mentionTotal,
    mentionsPage,
    setMentionsPage,
    mentionsLoading,
    refreshMentions,
    clearMentions,
    mentionsPerPage,
  } = usePaginatedCanonicalMentions<LinkedMention>({
    canonicalId: id,
    stylebookSlug,
    projectFilterSlug: evidenceProjectSlug,
    resetKey: mentionsResetKey,
    enabled: Boolean(id && stylebookSlug && !deleting && canonical?.id === id),
    fetchPage: fetchLocationMentionsPage,
  })

  const loadSubstrates = useCallback(
    async (canonicalId: string, sbSlug: string, quiet = false) => {
      if (!quiet) setSubstratesLoading(true)
      try {
        const r = await listCanonicalLinkedSubstrates(
          canonicalId,
          sbSlug,
          evidenceProjectSlug || undefined,
        )
        setSubstrates(r.substrates)
      } catch {
        setSubstrates([])
      } finally {
        if (!quiet) setSubstratesLoading(false)
      }
    },
    [evidenceProjectSlug],
  )

  const canonicalId = canonical?.id
  useEffect(() => {
    if (!id || !stylebookSlug || deleting || canonicalId !== id) return
    void loadSubstrates(id, stylebookSlug)
  }, [id, stylebookSlug, deleting, canonicalId, loadSubstrates])

  const refreshCanonicalPage = useCallback(
    async (quiet = false) => {
      if (!id || !stylebookSlug || deleting) return
      const found = await loadCanonical(id, stylebookSlug, true)
      if (!found) {
        setSubstrates([])
        clearMentions()
        return
      }
      await loadSubstrates(id, stylebookSlug, quiet)
      await refreshMentions(quiet)
    },
    [id, stylebookSlug, deleting, loadCanonical, refreshMentions, loadSubstrates, clearMentions],
  )

  const tableLoading = substratesLoading || mentionsLoading

  const resetEditFieldsFromCanonical = useCallback((row: CanonicalLocation) => {
    setLabel(row.label)
    setLocationType(row.location_type ?? "")
    setFormattedAddress(row.formatted_address ?? "")
  }, [])

  async function handleUnlinkSubstrate(sub: LinkedSubstrateItem) {
    if (!sub.project_slug) {
      showError("Missing project for this linked place.")
      return
    }
    setUnlinkingId(sub.id)
    try {
      const result = await unlinkSubstrateFromCanonical(sub.id, sub.project_slug)
      if (result.canonical_pruned) {
        setDeleting(true)
        navigate(canonicalListHref)
        return
      }
      setSubstrates((prev) => prev.filter((item) => item.id !== sub.id))
      setCanonical((prev) =>
        prev
          ? {
              ...prev,
              linked_substrate_count: Math.max(0, Number(prev.linked_substrate_count ?? 0) - 1),
            }
          : prev,
      )
      await refreshMentions(true)
    } catch (e) {
      showError(e instanceof Error ? e.message : "Unlink failed")
    } finally {
      setUnlinkingId(null)
    }
  }

  const saveEdits = async () => {
    if (!canonical || !id || !stylebookSlug) return
    setSaving(true)
    try {
      const canonicalId = id
      const updated = await patchCanonicalLocation(
        canonicalId,
        stylebookSlug,
        {
          label: label.trim(),
          location_type: locationType.trim() === "" ? null : locationType.trim().toLowerCase(),
          formatted_address: formattedAddress.trim() === "" ? null : formattedAddress.trim(),
        },
        evidenceProjectSlug || undefined,
      )
      setCanonical(updated)
      setEditing(false)
      await loadCanonical(canonicalId, stylebookSlug)
      await loadSubstrates(canonicalId, stylebookSlug)
      await refreshMentions()
    } catch (e) {
      console.error(e)
      showError(e instanceof Error ? e.message : "Save failed")
    } finally {
      setSaving(false)
    }
  }

  const onDelete = useCallback(async () => {
    if (!id || !stylebookSlug) return
    setDeleting(true)
    try {
      await deleteCanonicalLocation(id, stylebookSlug)
      navigate(canonicalListHref)
    } catch (e) {
      if (isStylebookApiNotFoundError(e)) {
        navigate(canonicalListHref)
        return
      }
      showError(e instanceof Error ? e.message : "Delete failed")
    } finally {
      setDeleting(false)
      setDeleteOpen(false)
    }
  }, [id, navigate, stylebookSlug, showError, canonicalListHref])

  usePromptDeleteEmptyCanonical({
    canonicalKey: `${stylebookSlug}:${evidenceProjectSlug}:${id ?? ""}`,
    enabled: Boolean(id && !deleting),
    mentions,
    mentionTotal,
    mentionsLoading,
    substrates,
    substratesLoading,
    showConfirm,
    onDelete,
  })

  const loadSubstrateGeometry = useCallback(
    async (sub: LinkedSubstrateItem) => {
      if (!sub.project_slug) {
        showError("Missing project for this linked place.")
        return
      }
      const request = ++substrateGeometryRequest.current
      setSubstrateGeometrySubstrate(sub)
      setSubstrateGeometryJson(null)
      setSubstrateGeometryLoading(true)
      try {
        const row = await getLocation(sub.id, sub.project_slug)
        if (request !== substrateGeometryRequest.current) return
        const g = (row.geometry_json as Record<string, unknown> | undefined) ?? null
        setSubstrateGeometryJson(g)
      } catch (e) {
        if (request !== substrateGeometryRequest.current) return
        showError(e instanceof Error ? e.message : "Could not load substrate geometry")
      } finally {
        if (request === substrateGeometryRequest.current) setSubstrateGeometryLoading(false)
      }
    },
    [showError],
  )

  const openSubstrateGeometry = useCallback(
    (sub: LinkedSubstrateItem) => {
      if (sub.project_slug) setSubstrateGeometryOpen(true)
      void loadSubstrateGeometry(sub)
    },
    [loadSubstrateGeometry],
  )

  const handleAdoptSubstrateGeometry = useCallback(async () => {
    if (!canonical || !substrateGeometrySubstrate || !stylebookSlug) return
    if (!substrateGeometryJson || typeof substrateGeometryJson !== "object") return
    const request = substrateGeometryRequest.current
    setAdoptingSubstrateGeometry(true)
    try {
      await adoptSavedPlaceGeometry(
        canonical.id,
        stylebookSlug,
        substrateGeometrySubstrate.id,
        substrateGeometryJson,
      )
      await loadCanonical(canonical.id, stylebookSlug, true)
      setSubstrateGeometryOpen(false)
    } catch (e) {
      showError(e instanceof Error ? e.message : "Could not adopt geometry")
      const changed = e instanceof StylebookApiError && e.status === 409
      if (changed && request === substrateGeometryRequest.current) {
        void loadSubstrateGeometry(substrateGeometrySubstrate)
      }
    } finally {
      setAdoptingSubstrateGeometry(false)
    }
  }, [
    canonical,
    loadCanonical,
    loadSubstrateGeometry,
    stylebookSlug,
    showError,
    substrateGeometryJson,
    substrateGeometrySubstrate,
  ])

  const mentionsConfig = useMemo(
    () => ({
      ...locationCanonicalDetailConfig.mentions,
      renderSubstrateHeaderExtra: (s: LinkedSubstrateItem) => (
        <button
          type="button"
          className="relative z-10 text-xs text-primary hover:underline shrink-0"
          onClick={() => openSubstrateGeometry(s)}
        >
          View geometry
        </button>
      ),
    }),
    [openSubstrateGeometry],
  )

  const geometry = (canonical?.geometry_json as Record<string, unknown> | undefined) ?? null
  const similarNotice = useSimilarCanonicalNotice({
    stylebookSlug,
    canonicalId: canonical?.id,
    canonicalLabel: canonical?.label,
    entityType: ENTITY_TYPE,
    project: evidenceProjectSlug || undefined,
    enabled: !deleting,
  })

  const similarDetailHref = useCallback(
    (canonicalId: string) => {
      const base = `${catalogBasePath}/locations/canonical/${encodeURIComponent(canonicalId)}`
      return catalogScopeSuffix ? `${base}${catalogScopeSuffix}` : base
    },
    [catalogBasePath, catalogScopeSuffix],
  )

  const entityProfileLines = useMemo(
    () => (canonical ? profileLinesForLocation(canonical) : undefined),
    [canonical],
  )

  const handleMergeIntoSimilar = useCallback(
    async (match: SimilarCanonicalMatch) => {
      if (!stylebookSlug || !canonical) return
      const confirmed = await showConfirm(
        `Move all linked places from "${canonical.label}" into "${match.label}" and delete "${canonical.label}"?`,
        { title: "Merge possible duplicate?", confirmLabel: "Merge" },
      )
      if (!confirmed) return
      setMergingSimilarId(match.id)
      try {
        await mergeCleanupLocationCanonical(stylebookSlug, canonical.id, match.id)
        navigate(similarDetailHref(match.id))
      } catch (error) {
        showError(error instanceof Error ? error.message : "Could not merge records")
      } finally {
        setMergingSimilarId(null)
      }
    },
    [canonical, navigate, showConfirm, showError, similarDetailHref, stylebookSlug],
  )

  return (
    <CanonicalDetailLayout
      config={locationCanonicalDetailConfig}
      loading={loading || !canonical}
      breadcrumbs={[
        { label: crumbRoot.label, to: crumbRoot.to },
        { label: locationCanonicalDetailConfig.listBreadcrumbLabel, to: canonicalListHref },
        { label: canonical?.label ?? "" },
      ]}
      title={canonical?.label ?? ""}
      editing={editing}
      saving={saving}
      canEdit={canEdit}
      onStartEdit={() => {
        if (canonical) resetEditFieldsFromCanonical(canonical)
        setEditing(true)
      }}
      onCancelEdit={() => {
        if (canonical) resetEditFieldsFromCanonical(canonical)
        setEditing(false)
      }}
      onSave={() => void saveEdits()}
      onDeleteClick={() => setDeleteOpen(true)}
      deleteOpen={deleteOpen}
      onDeleteOpenChange={setDeleteOpen}
      deleting={deleting}
      onDelete={onDelete}
      stylebookSlug={stylebookSlug}
      entityId={canonical?.id}
      entityDisplayName={canonical?.label}
      entityProfileLines={entityProfileLines}
      topNotice={
        <SimilarCanonicalNotice
          entityNounPlural="locations"
          matches={similarNotice.matches}
          canEdit={canEdit}
          mergingId={mergingSimilarId}
          onMerge={(match) => void handleMergeIntoSimilar(match)}
          onIgnore={similarNotice.ignore}
          detailHref={similarDetailHref}
        />
      }
      details={
        <Card>
          <CardHeader>
            <CardTitle>Details</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4 max-w-xl">
            <div>
              <Label>Label</Label>
              {editing ? (
                <Input value={label} onChange={(e) => setLabel(e.target.value)} />
              ) : (
                <p className="text-sm mt-1.5">{canonical?.label || "—"}</p>
              )}
            </div>
            <div>
              <Label htmlFor="location-type">Location type</Label>
              {editing ? (
                <Select
                  value={locationType || "none"}
                  onValueChange={(v) => setLocationType(v === "none" ? "" : v)}
                  disabled={!canEdit || saving}
                >
                  <SelectTrigger id="location-type" className="mt-1.5">
                    <SelectValue placeholder="Select location type" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">None</SelectItem>
                    {orderedLocationTypeOptions.map((t) => (
                      <SelectItem key={t} value={t}>
                        {placeExtractTypeLabel(t)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              ) : (
                <p className="text-sm mt-1.5">
                  {canonical?.location_type ? placeExtractTypeLabel(canonical.location_type) : "—"}
                </p>
              )}
            </div>
            <div>
              <Label>Formatted address</Label>
              {editing ? (
                <Input
                  value={formattedAddress}
                  onChange={(e) => setFormattedAddress(e.target.value)}
                  placeholder="e.g. Chicago, IL, USA"
                />
              ) : (
                <p className="text-sm mt-1.5">{canonical?.formatted_address || "—"}</p>
              )}
            </div>
          </CardContent>
        </Card>
      }
      geography={
        canonical && stylebookSlug ? (
          <LocationGeographySection
            key={canonical.id} // a draft or a list of places must not go over to another location
            canonicalId={canonical.id}
            stylebookSlug={stylebookSlug}
            geometry={geometry}
            canEdit={canEdit}
            projectFilterSlug={evidenceProjectSlug || undefined}
            onGeometrySaved={() => void refreshCanonicalPage(true)}
          />
        ) : null
      }
      mentions={{
        config: mentionsConfig,
        substrates,
        mentions,
        loading: tableLoading,
        unlinkingId,
        onUnlink: (s) => void handleUnlinkSubstrate(s),
        onMove: setMoveSubstrate,
        selectedSubstrateId: selectedMentionSubstrateId,
        onSelectedSubstrateChange: setSelectedMentionSubstrateId,
        pagination: {
          page: mentionsPage,
          perPage: mentionsPerPage,
          total: mentionTotal,
          onPageChange: setMentionsPage,
        },
      }}
      meta={
        canonical && stylebookSlug ? (
          <LocationMetaTab
            locationId={canonical.id}
            stylebookSlug={stylebookSlug}
            onMetaUpdated={() => void loadCanonical(canonical.id, stylebookSlug, true)}
          />
        ) : null
      }
    >
      <Dialog open={substrateGeometryOpen} onOpenChange={setSubstrateGeometryOpen}>
        <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Instance Geometry</DialogTitle>
            <DialogDescription>
              {substrateGeometrySubstrate ? substrateGeometrySubstrate.name : "—"}
            </DialogDescription>
          </DialogHeader>

          {substrateGeometryLoading ? (
            <div className="flex items-center gap-2 text-sm text-muted-foreground py-4">
              <Loader2 className="h-4 w-4 animate-spin" />
              Loading geometry…
            </div>
          ) : !substrateGeometryJson ? (
            <p className="text-sm text-muted-foreground">No geometry found on this substrate.</p>
          ) : (
            <div className="space-y-3">
              <div className="h-[18rem] rounded-md border overflow-hidden">
                <LeafletMap
                  points={
                    geometryToFeatureCollections(substrateGeometryJson, {
                      featureId: "substrate",
                      label: "Instance",
                      group: "substrate",
                    }).points as Parameters<typeof LeafletMap>[0]["points"]
                  }
                  polygons={
                    geometryToFeatureCollections(substrateGeometryJson, {
                      featureId: "substrate",
                      label: "Instance",
                      group: "substrate",
                    }).polygons as Parameters<typeof LeafletMap>[0]["polygons"]
                  }
                  showPopups={false}
                  fitToData
                  initialCenter={orgMapDefault.center}
                  initialZoom={orgMapDefault.zoom}
                />
              </div>
              <details className="rounded-md border bg-muted/30 group">
                <summary className="cursor-pointer select-none px-3 py-2 text-sm font-medium text-foreground list-none [&::-webkit-details-marker]:hidden flex items-center gap-2">
                  <span className="text-muted-foreground group-open:hidden">▸</span>
                  <span className="text-muted-foreground hidden group-open:inline">▾</span>
                  GeoJSON
                </summary>
                <div className="border-t px-3 pb-3 pt-1">
                  <pre className="text-xs whitespace-pre-wrap break-words max-h-[12rem] overflow-y-auto">
                    {JSON.stringify(substrateGeometryJson, null, 2)}
                  </pre>
                </div>
              </details>
            </div>
          )}

          <DialogFooter className="gap-2">
            <Button variant="outline" onClick={() => setSubstrateGeometryOpen(false)}>
              Close
            </Button>
            <Button
              className="bg-black text-white hover:bg-black/90 focus-visible:ring-black/40"
              disabled={
                substrateGeometryLoading ||
                adoptingSubstrateGeometry ||
                !substrateGeometryJson ||
                !canonical
              }
              onClick={() => void handleAdoptSubstrateGeometry()}
            >
              {adoptingSubstrateGeometry ? "Adopting…" : "Adopt for canonical"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {moveSubstrate ? (
        <CanonicalLinkModal
          open={moveSubstrate !== null}
          onOpenChange={(o) => {
            if (!o) setMoveSubstrate(null)
          }}
          projectSlug={moveSubstrate.project_slug}
          stylebookSlug={stylebookSlug}
          substrateLocationId={moveSubstrate.id}
          excludeCanonicalId={canonical?.id ?? ""}
          title="Move linked place to another canonical"
          onDone={() => void refreshCanonicalPage(true)}
        />
      ) : null}
    </CanonicalDetailLayout>
  )
}
