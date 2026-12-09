import { stylebookJsonFetch } from "@/lib/stylebook-api/client"
import type { CheckResultReview, TierCounts } from "@/lib/stylebook-api/review"

export type CleanupCheckKind = "cluster" | "list"

export type CleanupCheckRunStatus =
  | "never_run"
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled"

export interface CleanupCheck {
  id: string
  title: string
  description: string
  entity_type: string
  kind: CleanupCheckKind
  count: number
  /** Open results with a record changed after the review. */
  changed_count: number
  /** Open results by recommendation tier; changed ones count as needs review. */
  tiers: TierCounts
  status: CleanupCheckRunStatus
  run_id?: string | null
  started_at?: string | null
  completed_at?: string | null
  ran_at?: string | null
  error_message?: string | null
}

export interface CleanupChecksResponse {
  checks: CleanupCheck[]
  total_open: number
}

export interface CleanupClusterCanonical {
  id: string
  label: string
  status: string
  linked_substrate_count?: number
  mention_count?: number
  location_type?: string | null
  person_type?: string | null
  organization_type?: string | null
  title?: string | null
  affiliation?: string | null
}

export interface DuplicateCluster {
  cluster_id: string
  label: string
  canonicals: CleanupClusterCanonical[]
}

/** @deprecated Use DuplicateCluster */
export type DuplicateLocationCluster = DuplicateCluster

export interface PaginatedDuplicateClustersResponse {
  clusters: DuplicateCluster[]
  total: number
  page: number
  per_page: number
  has_next: boolean
  has_prev: boolean
  /** Review fields keyed by cluster id (clusters) or record id (lists). */
  reviews?: Record<string, CheckResultReview>
}

export type LocationGeographyIssueKind = "missing_geometry" | "distant_linked_places"

export interface CleanupLocationIssue {
  id: string
  slug: string
  label: string
  location_type?: string | null
  formatted_address?: string | null
  geometry_json?: Record<string, unknown> | null
  geometry_type?: string | null
  status: string
  linked_substrate_count: number
  mention_count: number
  created_at: string
  updated_at: string
  geography_issue: LocationGeographyIssueKind
  distant_linked_count: number
}

export interface PaginatedCleanupLocationIssuesResponse {
  canonicals: CleanupLocationIssue[]
  total: number
  page: number
  per_page: number
  has_next: boolean
  has_prev: boolean
  /** Review fields keyed by cluster id (clusters) or record id (lists). */
  reviews?: Record<string, CheckResultReview>
}

export interface CleanupMismatchIssue {
  id: string
  slug: string
  label: string
  status: string
  linked_substrate_count: number
  mention_count: number
  created_at: string
  updated_at: string
  person_type?: string | null
  organization_type?: string | null
  location_type?: string | null
  title?: string | null
  affiliation?: string | null
  mismatched_linked_count: number
  mismatched_examples: string[]
}

export interface PaginatedCleanupMismatchIssuesResponse {
  canonicals: CleanupMismatchIssue[]
  total: number
  page: number
  per_page: number
  has_next: boolean
  has_prev: boolean
  /** Review fields keyed by cluster id (clusters) or record id (lists). */
  reviews?: Record<string, CheckResultReview>
}

export interface CleanupQuestionableOrganizationIssue extends CleanupMismatchIssue {
  prefilter_score: number
  prefilter_signals: string[]
  llm_decision: string
  category: string
  confidence: string
  explanation: string
  suggested_entity_type: string
  sample_mentions: string[]
}

export interface CleanupQuestionablePersonIssue extends CleanupMismatchIssue {
  prefilter_score: number
  prefilter_signals: string[]
  category: string
  confidence: string
  explanation: string
  suggested_entity_type: string
  matching_organization_type?: string | null
  sample_mentions: string[]
}

export interface PaginatedCleanupQuestionableOrganizationsResponse {
  canonicals: CleanupQuestionableOrganizationIssue[]
  total: number
  page: number
  per_page: number
  has_next: boolean
  has_prev: boolean
  /** Review fields keyed by cluster id (clusters) or record id (lists). */
  reviews?: Record<string, CheckResultReview>
}

export interface PaginatedCleanupQuestionablePeopleResponse {
  canonicals: CleanupQuestionablePersonIssue[]
  total: number
  page: number
  per_page: number
  has_next: boolean
  has_prev: boolean
  /** Review fields keyed by cluster id (clusters) or record id (lists). */
  reviews?: Record<string, CheckResultReview>
}

export type PaginatedCleanupListResults =
  | PaginatedCleanupLocationIssuesResponse
  | PaginatedCleanupMismatchIssuesResponse
  | PaginatedCleanupQuestionableOrganizationsResponse
  | PaginatedCleanupQuestionablePeopleResponse

export interface ListCleanupChecksParams {
  stylebookSlug: string
  checkId?: string
}

export interface GetCleanupCheckResultsParams {
  stylebookSlug: string
  checkId: string
  project?: string
  page?: number
  perPage?: number
  q?: string
}

function cleanupChecksPath(stylebookSlug: string): string {
  return `/v1/stylebooks/${encodeURIComponent(stylebookSlug)}/cleanup/checks`
}

function cleanupCheckResultsPath(stylebookSlug: string, checkId: string): string {
  return `/v1/stylebooks/${encodeURIComponent(stylebookSlug)}/cleanup/checks/${encodeURIComponent(checkId)}`
}

function paginatedClusterQuery(params: GetCleanupCheckResultsParams): string {
  const q = new URLSearchParams()
  if (params.project) q.set("project", params.project)
  if (params.q?.trim()) q.set("q", params.q.trim())
  const page = params.page ?? 1
  const perPage = params.perPage ?? 25
  q.set("limit", String(perPage))
  q.set("offset", String((page - 1) * perPage))
  return q.toString()
}

export async function listCleanupChecks(
  params: ListCleanupChecksParams & { signal?: AbortSignal },
): Promise<CleanupChecksResponse> {
  const q = new URLSearchParams()
  if (params.checkId) q.set("check_id", params.checkId)
  const suffix = q.toString() ? `?${q.toString()}` : ""
  return stylebookJsonFetch<CleanupChecksResponse>(
    `${cleanupChecksPath(params.stylebookSlug)}${suffix}`,
    { cache: "no-store", signal: params.signal },
  )
}

export async function getDuplicateLocationClusters(
  params: GetCleanupCheckResultsParams,
): Promise<PaginatedDuplicateClustersResponse> {
  return stylebookJsonFetch<PaginatedDuplicateClustersResponse>(
    `${cleanupCheckResultsPath(params.stylebookSlug, "duplicate-locations")}?${paginatedClusterQuery(params)}`,
  )
}

export async function getDuplicatePersonClusters(
  params: GetCleanupCheckResultsParams,
): Promise<PaginatedDuplicateClustersResponse> {
  return stylebookJsonFetch<PaginatedDuplicateClustersResponse>(
    `${cleanupCheckResultsPath(params.stylebookSlug, "duplicate-people")}?${paginatedClusterQuery(params)}`,
  )
}

export async function getDuplicateOrganizationClusters(
  params: GetCleanupCheckResultsParams,
): Promise<PaginatedDuplicateClustersResponse> {
  return stylebookJsonFetch<PaginatedDuplicateClustersResponse>(
    `${cleanupCheckResultsPath(params.stylebookSlug, "duplicate-organizations")}?${paginatedClusterQuery(params)}`,
  )
}

export async function getMissingGeometryLocations(
  params: GetCleanupCheckResultsParams,
): Promise<PaginatedCleanupLocationIssuesResponse> {
  const q = new URLSearchParams()
  if (params.project) q.set("project", params.project)
  const page = params.page ?? 1
  const perPage = params.perPage ?? 25
  q.set("limit", String(perPage))
  q.set("offset", String((page - 1) * perPage))
  return stylebookJsonFetch<PaginatedCleanupLocationIssuesResponse>(
    `${cleanupCheckResultsPath(params.stylebookSlug, "missing-geometry-locations")}?${q.toString()}`,
  )
}

function paginatedListQuery(params: GetCleanupCheckResultsParams): string {
  const q = new URLSearchParams()
  if (params.project) q.set("project", params.project)
  const page = params.page ?? 1
  const perPage = params.perPage ?? 25
  q.set("limit", String(perPage))
  q.set("offset", String((page - 1) * perPage))
  return q.toString()
}

export async function getMismatchedPeople(
  params: GetCleanupCheckResultsParams,
): Promise<PaginatedCleanupMismatchIssuesResponse> {
  return stylebookJsonFetch<PaginatedCleanupMismatchIssuesResponse>(
    `${cleanupCheckResultsPath(params.stylebookSlug, "mismatched-people")}?${paginatedListQuery(params)}`,
  )
}

export async function getMismatchedOrganizations(
  params: GetCleanupCheckResultsParams,
): Promise<PaginatedCleanupMismatchIssuesResponse> {
  return stylebookJsonFetch<PaginatedCleanupMismatchIssuesResponse>(
    `${cleanupCheckResultsPath(params.stylebookSlug, "mismatched-organizations")}?${paginatedListQuery(params)}`,
  )
}

export async function getMismatchedLocations(
  params: GetCleanupCheckResultsParams,
): Promise<PaginatedCleanupMismatchIssuesResponse> {
  return stylebookJsonFetch<PaginatedCleanupMismatchIssuesResponse>(
    `${cleanupCheckResultsPath(params.stylebookSlug, "mismatched-locations")}?${paginatedListQuery(params)}`,
  )
}

export async function getQuestionableOrganizationCanonicals(
  params: GetCleanupCheckResultsParams,
): Promise<PaginatedCleanupQuestionableOrganizationsResponse> {
  return stylebookJsonFetch<PaginatedCleanupQuestionableOrganizationsResponse>(
    `${cleanupCheckResultsPath(params.stylebookSlug, "questionable-organization-canonicals")}?${paginatedListQuery(params)}`,
  )
}

export async function getQuestionablePersonCanonicals(
  params: GetCleanupCheckResultsParams,
): Promise<PaginatedCleanupQuestionablePeopleResponse> {
  return stylebookJsonFetch<PaginatedCleanupQuestionablePeopleResponse>(
    `${cleanupCheckResultsPath(params.stylebookSlug, "questionable-person-canonicals")}?${paginatedListQuery(params)}`,
  )
}

export async function getCleanupCheckResults(
  params: GetCleanupCheckResultsParams,
): Promise<
  PaginatedDuplicateClustersResponse | PaginatedCleanupListResults
> {
  switch (params.checkId) {
    case "duplicate-locations":
      return getDuplicateLocationClusters(params)
    case "duplicate-people":
      return getDuplicatePersonClusters(params)
    case "duplicate-organizations":
      return getDuplicateOrganizationClusters(params)
    case "missing-geometry-locations":
      return getMissingGeometryLocations(params)
    case "mismatched-people":
      return getMismatchedPeople(params)
    case "mismatched-organizations":
      return getMismatchedOrganizations(params)
    case "mismatched-locations":
      return getMismatchedLocations(params)
    case "questionable-organization-canonicals":
      return getQuestionableOrganizationCanonicals(params)
    case "questionable-person-canonicals":
      return getQuestionablePersonCanonicals(params)
    default:
      throw new Error(`Unknown review: ${params.checkId}`)
  }
}

export interface MergeCleanupCanonicalResponse {
  source_id: string
  target_id: string
  relinked_substrate_count: number
  source_deleted: boolean
}

/** @deprecated Use MergeCleanupCanonicalResponse */
export type MergeCleanupLocationCanonicalResponse = MergeCleanupCanonicalResponse

function mergeCleanupCanonicalPath(
  stylebookSlug: string,
  entitySegment: string,
  sourceCanonicalId: string,
): string {
  return `/v1/stylebooks/${encodeURIComponent(stylebookSlug)}/cleanup/${entitySegment}/${encodeURIComponent(sourceCanonicalId)}/merge-into`
}

function deleteEmptyCleanupCanonicalPath(
  stylebookSlug: string,
  entitySegment: string,
  canonicalId: string,
): string {
  return `/v1/stylebooks/${encodeURIComponent(stylebookSlug)}/cleanup/${entitySegment}/${encodeURIComponent(canonicalId)}`
}

async function mergeCleanupCanonical(
  stylebookSlug: string,
  entitySegment: string,
  sourceCanonicalId: string,
  targetCanonicalId: string,
): Promise<MergeCleanupCanonicalResponse> {
  return stylebookJsonFetch<MergeCleanupCanonicalResponse>(
    mergeCleanupCanonicalPath(stylebookSlug, entitySegment, sourceCanonicalId),
    {
      method: "POST",
      body: JSON.stringify({ target_canonical_id: targetCanonicalId }),
    },
  )
}

async function deleteEmptyCleanupCanonical(
  stylebookSlug: string,
  entitySegment: string,
  canonicalId: string,
): Promise<{ id: string; message: string }> {
  return stylebookJsonFetch(
    deleteEmptyCleanupCanonicalPath(stylebookSlug, entitySegment, canonicalId),
    { method: "DELETE" },
  )
}

export async function mergeCleanupLocationCanonical(
  stylebookSlug: string,
  sourceCanonicalId: string,
  targetCanonicalId: string,
): Promise<MergeCleanupCanonicalResponse> {
  return mergeCleanupCanonical(
    stylebookSlug,
    "canonical-locations",
    sourceCanonicalId,
    targetCanonicalId,
  )
}

export async function mergeCleanupPersonCanonical(
  stylebookSlug: string,
  sourceCanonicalId: string,
  targetCanonicalId: string,
): Promise<MergeCleanupCanonicalResponse> {
  return mergeCleanupCanonical(
    stylebookSlug,
    "canonical-people",
    sourceCanonicalId,
    targetCanonicalId,
  )
}

export async function mergeCleanupOrganizationCanonical(
  stylebookSlug: string,
  sourceCanonicalId: string,
  targetCanonicalId: string,
): Promise<MergeCleanupCanonicalResponse> {
  return mergeCleanupCanonical(
    stylebookSlug,
    "canonical-organizations",
    sourceCanonicalId,
    targetCanonicalId,
  )
}

export async function deleteEmptyCleanupLocationCanonical(
  stylebookSlug: string,
  canonicalId: string,
): Promise<{ id: string; message: string }> {
  return deleteEmptyCleanupCanonical(stylebookSlug, "canonical-locations", canonicalId)
}

export async function deleteEmptyCleanupPersonCanonical(
  stylebookSlug: string,
  canonicalId: string,
): Promise<{ id: string; message: string }> {
  return deleteEmptyCleanupCanonical(stylebookSlug, "canonical-people", canonicalId)
}

export async function deleteEmptyCleanupOrganizationCanonical(
  stylebookSlug: string,
  canonicalId: string,
): Promise<{ id: string; message: string }> {
  return deleteEmptyCleanupCanonical(stylebookSlug, "canonical-organizations", canonicalId)
}

export interface CreateCleanupDismissalParams {
  stylebookSlug: string
  checkId: string
  memberIds?: string[]
  canonicalId?: string
}

export interface CleanupDismissalResponse {
  check_id: string
  dismissed_pair_count: number
  dismissed_canonical_id?: string | null
  message: string
}

export async function dismissCleanupIssue(
  params: CreateCleanupDismissalParams,
): Promise<CleanupDismissalResponse> {
  const body: Record<string, unknown> = { check_id: params.checkId }
  if (params.memberIds?.length) {
    body.member_ids = params.memberIds
  }
  if (params.canonicalId) {
    body.canonical_id = params.canonicalId
  }
  return stylebookJsonFetch<CleanupDismissalResponse>(
    `/v1/stylebooks/${encodeURIComponent(params.stylebookSlug)}/cleanup/dismissals`,
    {
      method: "POST",
      body: JSON.stringify(body),
    },
  )
}
