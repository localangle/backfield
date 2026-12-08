# Stylebook frontend

`apps/stylebook-ui` is the editorial UI for Stylebook canonicals, project-scoped
candidate queues, imports, and data-quality review.

## URL and scope contracts

Every Stylebook is addressed by a stable path:

```text
/stylebook/<stylebook-slug>/...
```

The path slug is mirrored to Stylebook API requests as `stylebook_slug`.
Project scope has two distinct query keys:

- `project_scope` carries workflow and shell context. When the URL omits it, or when
  it names a project that does not own the path Stylebook, the shell picks a visible
  project that owns that catalog (from Agate project `stylebook_id`, with workspace
  assignment as fallback). Prefer `general` only among owners. If no owner is known,
  leave the mismatched scope alone rather than rewriting in a loop. Catalog switches
  reset `project_scope` the same way so home-card stats stay aligned with `/v1/stats`.
- `project` filters evidence, mentions, and linked substrate rows.

Canonical metadata and connections are Stylebook-wide and must not change when the
project evidence filter changes. When a canonical list receives `project` without
`project_scope`, it promotes the inherited value to `project_scope` and clears the
filter so arriving from an Agate project does not accidentally prefilter the list.

Canonical list state is URL-backed. Shared keys are `q`, `type`, `sort`,
`min_mentions`, `page`, `project`, and `project_scope`. People additionally use
`public_figure`, `title`, and `affiliation`. Filters are applied server-side before
pagination. Detail links carry the current query so breadcrumbs and browser back
restore the list.

## Active compatibility redirects

Keep these redirects unless a separate migration removes their consumers:

- `/` and `/?stylebook=<slug>` → `/stylebook/<slug>`
- unprefixed location, people, and organization list, detail, create, candidate, and
  import routes → the equivalent `/stylebook/<slug>/...` route
- `/import` → `/stylebook/<slug>/import/locations`
- unprefixed `/works/candidates` and `/agents/:agentType` → their prefixed stubs
- unknown protected routes → `/stylebook/default`

Redirects remove the legacy `stylebook` query parameter and preserve the other
query parameters.

## Current entity routes

Locations, people, and organizations each have implemented candidate, canonical
list, detail, and create routes:

```text
/stylebook/<slug>/<locations|people|organizations>/candidates
/stylebook/<slug>/<locations|people|organizations>/canonical
/stylebook/<slug>/<locations|people|organizations>/canonical/<uuid>
/stylebook/<slug>/<locations|people|organizations>/create
```

Imports are GeoJSON for locations and CSV for people and organizations:

```text
/stylebook/<slug>/import/locations
/stylebook/<slug>/import/people
/stylebook/<slug>/import/organizations
```

Works and agent routes remain UI stubs. Work has no backing API or editorial surface and is
omitted from the home cards.

## Shared entity shells

Per-type pages are thin wrappers around shared shells and
`src/lib/entityConfigs/<type>/`:

```text
apps/stylebook-ui/src/
  components/
    CandidateQueuePage.tsx
    CanonicalLinkModalGeneric.tsx
    CanonicalListPage.tsx
    CanonicalDetailLayout.tsx
    CanonicalMentionsSection.tsx
    LocationGeographySection.tsx
  lib/
    useCandidateQueuePage.ts
    useCanonicalListUrlState.ts
    entityRegistry.ts
    entityTypes.ts
    entityConfigs/
      candidateQueueTypes.ts
      canonicalLinkModalTypes.ts
      canonicalListTypes.ts
      canonicalDetailTypes.ts
      connectionPickers.ts
      location/
      person/
      organization/
  pages/
    LocationCandidates.tsx
    PersonCandidates.tsx
    OrganizationCandidates.tsx
    Locations.tsx
    People.tsx
    Organizations.tsx
    LocationDetail.tsx
    PersonDetail.tsx
    OrganizationDetail.tsx
```

Each implemented type supplies `candidateQueue`, `canonicalLinkModal`,
`canonicalList`, and `canonicalDetail` configuration. Import and create forms stay
as type-specific pages while sharing their common shells and form classes.

## Candidate queues

Candidate queues are Stylebook-wide inboxes across all accessible projects assigned to that
Stylebook. “All accessible projects” is the default; when several projects contribute, the page
shows each candidate's project and offers a project filter. The filter stays hidden when only one
project contributes. The page still opens as the combined inbox, and that project is the scope
for the subtitle and the per-tier counts. Link and create actions use the candidate's own project. The shared shell
provides:

- Open and deferred queues with server-side filtering and pagination.
- Optional project filtering, with each candidate's project shown only when several projects
  contribute.
- Product-readable review reasons and inline editor notes.
- Suggested-canonical lookup plus manual Stylebook search.
- Create-new confirmation with a "link instead" prompt when the server marks a suggestion `strong`.
- The shared recommendation row (`RecommendationSummary`): tier, source, rationale, and a
  changed-since-review warning. The recommended row action (link, create, or defer) is highlighted
  instead of a separate Accept button; a Dismiss recommendation action clears it.
- One bulk accept per tier ("Accept all confident" / "Accept all likely"), which skips changed items.
- A banner for candidates recommended as the same new record (`review_group`); accepting one creates
  it once and links the rest.
- Post-action notices and an optional related-candidates follow-up.

For rolling deployments, deploy the Stylebook-scoped candidate list, count, and type endpoints
before deploying this UI. The combined inbox intentionally has no project-route fallback.

Location, person, and organization pages all use this shell. New types must extend
the configuration seams instead of copying a page body.

## Canonical lists and details

Canonical lists share search, project, minimum-mention, sort, and pagination
behavior. Type-specific filters live in the list configuration.

Each canonical detail page uses this section order:

1. Details
2. Geography for locations only (including applying catalog geography to linked saved places)
3. Mentions grouped by linked substrate row
4. Metadata
5. Connections

Mentions respect the project filter. Metadata and connections remain
Stylebook-wide. Move/link dialogs exclude the source canonical. Ingest-only
canonicals with no remaining linked evidence are removed automatically. When
unlinking leaves an editorial empty canonical (manual, import, or review-created),
the shared delete prompt is used. Do not show canonical status in the detail card.

## Stylebook Review

The Stylebook home and `/cleanup` routes share **Entities** and **Review** tabs.
Reviews are explicit: opening the page does not start work. **Run review** opens an estimate with
an AI model picker (preselected with the previous review's model; the editor chooses when there is
none) and, for the chosen model, AI requests and "About $X", with a warning for large reviews)
before starting one review over the whole Stylebook. While it runs, the hub polls the latest review
and shows phase progress with a **Stop review** button; afterward it shows when the review finished, how fresh
it is, and the actual cost. Queues are listed in run order (candidate queues, then each check) with
open, changed, and per-tier counts. Check pages and check counts always cover the whole Stylebook;
the project filter narrows only candidate queues. Individual checks do not have their own run
buttons.

Implemented checks cover:

- duplicate and geography-quality checks for locations;
- duplicate and mismatched-record checks for people;
- duplicate and mismatched-record checks for organizations;
- questionable person and organization canonicals, with individual and bulk keep/delete actions.

Duplicate review supports merge, delete-empty, and keep-separate decisions.
Dismissals are durable. Each flagged item shows its recommendation in the same row component as
candidate queues, and accepting one uses the same backend operations as manual review. Merge,
split, and keep-separate recommendations can be accepted individually or by tier; flag and keep
recommendations on questionable and mismatch lists are informational, so the editor still decides.
Every flagged item links to its canonical detail page.

## Cross-app navigation

Agate builds Stylebook links through `apps/agate-ui/src/lib/platformUrls.ts` and
passes the project's own Stylebook slug plus optional project context. Never pass a
workspace Stylebook slug: a workspace only supplies the default offered at project
creation, so it points at the wrong Stylebook for any project created with a choice.
Stylebook workspace and project links return to Agate through its own platform URL
helpers. Leave origins unset for Backfield Cloud split hosts (sibling origins are
derived from the current hostname) or same-origin local deploys; set the paired
`VITE_*_UI_ORIGIN` values only for custom host layouts.

Apply [`conventions.md`](conventions.md) to all Stylebook copy and UI behavior.
