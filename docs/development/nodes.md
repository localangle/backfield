# Agate nodes

This is the source-of-truth developer guide for Agate graph nodes, including
runtime registration, graph compatibility, node panels, output display, and review
integration.

Canonical entity types span more than a node. Use
[`entities/implementation.md`](entities/implementation.md) for that cross-layer
work and `.cursor/skills/add-entity-type/SKILL.md` for a new canonical domain.
Use `.cursor/skills/add-agate-node/SKILL.md` for a new pipeline node.

## Node profiles

| Profile | Role | Current examples | Typical review |
|---|---|---|---|
| Input | Ingress text, JSON (one or many files), or an S3 batch | `TextInput`, `JSONInput`, `S3Input` | None |
| Output | Return JSON, persist Backfield data, or write S3 | `Output`, `DBOutput`, `S3Output` | JSON; entity review after DBOutput |
| Extract | Produce grounded structured records | `PlaceExtract`, `PersonExtract`, `OrganizationExtract`, `CustomExtract` | Entity tabs or Custom |
| Enrich | Transform or resolve upstream values | `GeocodeAgent`, `ArticleMetadata` | Existing entity tab or Meta |
| Embed | Produce semantic vectors | `EmbedText`, `EmbedImages` | Info/Images plus JSON |
| Other | Gather, admit, or reshape graph data | `Gather`, `ProcessingGuard`, `DocumentChunker` | Panel output and JSON |

The package currently contains these metadata-backed folders:

```text
article_metadata  custom_extract  db_output       document_chunker
embed_images      embed_text      gather          geocode_agent
json_input        organization_extract            output
person_extract    place_extract   processing_guard s3_input
s3_output         text_input
```

## End-to-end layer map

| Layer | Path |
|---|---|
| Node source | `packages/backfield-agate/src/agate_nodes/<snake_case>/` |
| Runtime re-export | `packages/backfield-agate/src/agate_runtime/nodes/<snake_case>.py` |
| Runner registry | `packages/backfield-agate/src/agate_runtime/nodes/__init__.py` |
| Async runner registry | `packages/backfield-agate/src/agate_runtime/runners.py` |
| Worker execution | `apps/worker/src/worker/jobs/runs.py` |
| Synced UI copy (generated, gitignored) | `apps/agate-ui/src/nodes/<snake_case>/` |
| Generated UI registry (gitignored) | `apps/agate-ui/src/nodes/registry.ts` |
| Panel shell | `apps/agate-ui/src/components/NodePanel.tsx` |
| Panel tabs | `apps/agate-ui/src/lib/nodePanelTabs.ts` |
| Compatibility | `apps/agate-ui/src/lib/nodeCompatibility.ts` |
| Bookend validation | `apps/agate-ui/src/lib/flowValidation.ts` |
| Graph invariants | `packages/backfield-agate/src/agate_runtime/graph_validation.py` |
| Icons and colors | `apps/agate-ui/src/lib/nodeUtils.ts`, `nodeColors.ts` |
| Processed-item review | `apps/agate-api/src/api/processed_item/`, `apps/agate-ui/src/lib/review/` |

Preparation order is Input, then optional `ProcessingGuard`, then optional
`DocumentChunker`, then processing nodes. Each of those optional steps appears at
most once. `ProcessingGuard` is the only first hop after Text/JSON/S3 Input.
`DocumentChunker` sits directly after that guard, or directly after the input when
no guard is present. Neither step may be bypassed. The guided builder inserts the
guard with `insertInputAdjacentNode` and inserts the chunker after the guard when
one exists. Save, run, and execute paths enforce the same rules via
`validate_graph_invariants`.

Most nodes emit JSON only. Durable entity writes normally flow through Backfield
Output to `worker/substrate/orchestration.py`, which dispatches consolidated keys
to registered domain handlers.

## Package UI is the source of truth

Author React node UI beside the runtime:

```text
packages/backfield-agate/src/agate_nodes/<snake_case>/
  metadata.json
  node.py
  runner.py                         # when needed
  prompts/                          # when needed
  ui/
    NodeComponent.tsx
    PanelComponent.tsx
    VisualizationComponent.tsx      # when needed
    *.ts or *.tsx helpers
```

Do not hand-edit `apps/agate-ui/src/nodes/`. From `apps/agate-ui`, run:

```bash
npm run sync-nodes
```

`predev` and `prebuild` also run the sync. Makefile targets `ui-typecheck` and `ui-test` run it
for `apps/agate-ui` before TypeScript check or tests. `scripts/sync-nodes.js`:

- scans package node folders with `metadata.json`;
- copies node, panel, visualization, and additional TypeScript UI modules;
- inlines configured prompt and output-format files into generated metadata;
- loads prompt presets from `prompts/presets/`;
- injects `nodeMetadata` into copied components when necessary;
- regenerates `src/nodes/registry.ts`.

The generated `src/nodes/` directory is gitignored; commit only the package source.

## Runtime contract

Each runtime node provides `run_<snake_case>(params, inputs) -> dict` from its
package folder. Add the thin runtime re-export and register the PascalCase metadata
type in `NODE_RUNNERS`; also register it in `ASYNC_NODE_RUNNERS` when execution is
asynchronous.

Decide explicitly whether output is:

- run-scoped JSON only;
- an existing consolidated key consumed by Backfield Output;
- a new durable domain requiring schema and substrate work;
- an enrichment of an existing entity review lane.

Use Pydantic models for structured boundaries and test output shape and failures.
LLM work must flow through the existing call and usage tracking paths.

### Other names (Person and Organization Extract)

Person Extract and Organization Extract keep `name` as the name the article mainly uses and list
any other names the article itself gives for the same entity in `also_known_as`: a legal name
behind a stage name or a nickname the story introduces for people, an acronym beside its full name
or a former name for organizations. In the compact format the list rides in the extras object as
`aka`. Names never come from general knowledge. When Organization Extract stitches an acronym to
its full name across chunks, it keeps the other form in `also_known_as`. Ingest stores up to three
on the row's `source_details_json`, combined across articles, and matching uses them as described
in [canonicalization](../architecture/canonicalization.md).

### Person Enrich

Person Enrich reads the `people` list from Person Extract and passes that same list
on. Only people marked as public figures are considered. Everyone else is left
unchanged.

Before any outside lookup, the node reuses links already stored on exactly one
active Stylebook person with the same normalized name and affiliation, including a
trusted alias, when that person already has every selected link. Zero matches, or
two or more, are not reused. One person who is missing a selected link is looked
up again, and persistence fills only the empty metadata.

Selected links are `wikidata_id` and `wikipedia_url` on the person. Wikipedia is
the English page for the chosen Wikidata id, not a second search. A match is kept
only when decision confidence is at least the node cutoff (default `0.8`). Below
the cutoff, or when Wikidata or the decision model fails, that person is left
unchanged and the run continues. The project's system prompt is sent with the
decision. Missing a decision-model credential skips enrichment and records a
warning.

Backfield Output copies accepted links onto empty canonical metadata. Text type
`wikidata` holds the id and text type `wikipedia` holds the URL. Existing values
are not overwritten. The same links are stored on the person when they are not
canonical yet, so a later accept can fill the empty metadata.

### Organization Enrich

Organization Enrich reads the `organizations` list from Organization Extract and
passes that same list on. Every extracted organization is considered.

Before any outside lookup, the node reuses links already stored on exactly one
active Stylebook organization with the same normalized name and organization type,
including a trusted alias, when that organization already has every selected link.
Zero matches, or two or more, are not reused. One organization that is missing a
selected link is looked up again, and persistence fills only the empty metadata.

Selected links are `wikidata_id` and `wikipedia_url` on the organization. Wikipedia
is the English page for the chosen Wikidata id, not a second search. Reconciliation
prefers organizations (`Q43229`) without requiring that type. A match is kept only
when decision confidence is at least the node cutoff (default `0.8`). Below the
cutoff, or when Wikidata or the decision model fails, that organization is left
unchanged and the run continues. The project's system prompt is sent with the
decision. Missing a decision-model credential skips enrichment and records a
warning.

Backfield Output copies accepted links onto empty canonical metadata. Text type
`wikidata` holds the id and text type `wikipedia` holds the URL. Existing values
are not overwritten. The same links are stored on the organization when they are
not canonical yet, so a later accept can fill the empty metadata.

`GeocodeAgent` reconciles repeated rows before emitting its consolidated `places`
payload. Administrative rows with the same normalized identity collapse directly;
fine-grained rows also require the same extraction type and name plus shared
resolver identity, nearby point geometry, or a matching resolved/review pair.
Addresses and named places remain separate even when they share a provider feature
or coordinates. Shared coordinates alone never collapse differently named places.

Address display formatting is identity-preserving: a numbered address must retain
its house number and meaningful street tokens after any model-assisted polish.
Recognized country rows use structured ISO identity as the accept gate and can be
accepted without resolver geometry. When Pelias returns a matching ``country``-layer
bbox, consolidate attaches that polygon (`geocode_disposition:
accepted_with_pelias_boundary`); otherwise the row stays identity-only
(`accepted_authoritative_identity`) and Places shows “No geography.” Natural
features use only jurisdiction explicitly present in their extracted location string.
Dispatch trusts extract **type**: `place` always attempts POI geocoding (parks,
zoos, plazas, conservatories included); `natural` is reserved for true geographic
features (rivers, lakes, mountains). Deterministic component building must not
reinterpret `type: place` as natural from name tokens like park or river.
Component building reads everyday country names (`Vatican City`, `Gaza`, `Burma`,
`The Netherlands`) as countries. It reads a two-letter state code with or without periods
(`D.C.`, `Md.`, `N.Y.`), but not a longer short name such as `Mass.` It also reads
`Washington D.C.` with no comma, and it puts a district or a city whose name goes on after it
(`Washington D.C. Ward 2`) in DC, not in the state of Washington. `Fla`, `Ark`, `Ore`, and `Man.` have their own rule, because each
one is also the code of a region in another country; a stated country decides. A row with
`type: county` gets the word "County", but an independent city keeps its name (`Baltimore City`).
Baltimore City is in Maryland when no state is given. For every other row, it fills in a missing US
state only from the article: the state the article pairs with that city, the state at the start of
a political district name, or the
article's anchor state for rows with no city. A city the article never pairs with a state gets no
guessed state, so `Jerusalem` is never filed under the newsroom's state.
When extract co-mentions a named venue with its street (comma or parenthetical), or
a listing item gives a venue name immediately followed by its address (never paired
across items), PlaceExtract emits one `place` row and attaches the street on
`components.address`; compact expansion peels house-number parentheticals out of
the place name. Independently extracted address and place rows still remain
separate in GeocodeAgent reconciliation even when they share coordinates.

Consolidate QA also routes state/country contradictions to `needs_review` with
`geocode_qa_code: geocode_subnational_mismatch` when the extract names a US state
(or asserts `components.state` / `components.country`) and the geocoder returns a
different admin label (for example Oregon resolved as Maryland). Stylebook or
canonical cache hits skip this check.

For **place** rows, consolidate still requires house-number agreement between
`components.address` and the provider display label when that number is present.
When the label omits the house number (common for Pelias venue hits), a
**Pelias-only** exception may keep the point if structured evidence is decisive:

- exact house-number + jurisdiction evidence in Pelias properties, or
- exact normalized POI-name identity (`components.place.name` vs `pelias_name`)
  plus explicit city and state agreement from Pelias locality/region fields.

POI-identity accepts set `address_verification: unverified` and
`geocode_qa_code: poi_identity_match`. Wrong venue names and jurisdiction
mismatches still go to `needs_review` with `geocode_component_mismatch`.
This exception does **not** loosen Stylebook/cache linking sanity.

Place geocoding passes extracted `components.address` into Pelias structured
queries (venue name remains in free-text search). Before the web-search
waterfall, Place runs a Pelias `layers=venue` name probe and accepts only a
uniquely decisive venue under the same POI evidence rules. After a Stylebook
cache miss, `route_strategy` picks a closed strategy with a **fixed rule** (no
LLM): only `place` rows without a street line in `components.address` use
`web_search`; every other type uses `no_web_search`. `no_web_search` skips
*upfront* address discovery when a street line is already present; Place may
still run the same discovery waterfall as a **fallback** after inconclusive
Pelias. The waterfall tries Brave Web Search first, then Brave Place Search,
then DuckDuckGo. A provider stops the waterfall only when its evidence yields a
complete physical address. For US addressable buildings, a street corridor
without a house number is incomplete and advances to the next provider.
Resolved and review rows retain a sanitized audit of provider, result count,
outcome, and selected source; raw snippets and URLs are not persisted.

### Streets

A street is stored as a `LineString`, or as a `MultiLineString` when it has several pieces, such as the two roadways of a highway. The model is `packages/backfield-agate/src/agate_nodes/geocode_agent/models/area/street_road.py`.

- **Source.** The line comes from OpenStreetMap through Nominatim. Pelias returns only a point and a box for a street, so it is not asked.
- **All pieces.** OpenStreetMap cuts a street into many ways. The search reads every way with the name (a page has 40, and it reads up to 12 pages), and joins them. When it cannot read all of them, it stores none, because a part would look like the whole street.
- **Which street.** The name or the route number must agree, and also the state. Tracks and footpaths do not count. With a city, the street is the part that Nominatim files under that city, with the ways connected to it. So the line of "Lanham Severn Road, Bowie" stops near the edge of Bowie. When the city has no such street, a street counts only if its name is unique in the state.
- **No line.** The place is saved with no shape, and `geocode_disposition` is `abstained_no_line`, `abstained_ambiguous_line` (several streets have the name), or `abstained_incomplete_line`. As for an area without a stored boundary, this is a decision and not a geocoder failure.
- **The search fails:** the place goes to review, and older rows do not change.
- **Older boxes.** A box in the location cache or on a Stylebook record does not stop the search. A new line, or a decision to store no shape, replaces the box on every saved row of the project with the same street name, except where an editor chose the shape. The Stylebook record itself does not change.

### Extract prompts

Keep static instructions, field rules, and output-format guidance before the input
text. End `prompts/extract.md` with:

```text
## Text to Analyze

{text}
```

This keeps the reusable prompt prefix stable while the article text varies.

School-name expansion in `PlaceExtract` and `OrganizationExtract` is conservative.
Prep context may add generic institutional words (`Richards` → `Richards High School`).
A longer official identity is allowed only when article context identifies one school
unambiguously; extraction must not invent names, initials, directional qualifiers,
campuses, or numbers. Cross-chunk place stitching preserves the first supported name
instead of treating a longer variant as better evidence.

`PlaceExtract` **`geocode_hints`** must carry geographic disambiguators (street,
neighborhood, nearby landmark, which branch)—not story synopsis—so
`GeocodeAgent` web search and candidate picking can resolve multi-location names.

Geocode cache tier-1 hits and auto-ingest exact identity ignore
`substrate_ingest` aliases. Neighborhood/admin proper-name heads must agree
before a cache hit commits. Worker location persistence name-suffixes Stylebook
`external_id` values for admin and fine-grained types so distinct places cannot
collapse onto one substrate row when a resolver reuses a candidate UUID.
Canonical LLM adjudication uses a strict structured contract (not rationale
prose) before the sync link commit gate.

## `metadata.json`

Metadata drives runtime lookup, chooser copy, compatibility, canvas chrome, panels,
and step display names.

| Field | Contract |
|---|---|
| `type` | PascalCase React Flow and executor type |
| `label` | User-facing chooser, panel, progress, and cost-summary name |
| `icon` | Lucide icon registered in `nodeUtils.ts` |
| `color` | Metadata color retained for compatibility |
| `description` | Plain-language panel description |
| `category` | Input, output, extraction, enrichment, embedding, or other grouping |
| `dependencyHelperText` | Optional upstream guidance |
| `requiredUpstreamNodes` | Transitive branch-ancestry requirements |
| `inputs`, `outputs` | Port IDs, labels, and value types |
| `defaultParams` | Initial graph node data |

Input bookends are `TextInput`, `JSONInput`, and `S3Input`. Output bookends are
`Output`, `DBOutput`, and `S3Output`; all other enabled metadata nodes are middle
steps.

JSON Input accepts pasted content or uploaded `.json` files (drag-and-drop or file
picker). A single document stays on the flat params / single-item run path. Two or
more files (capped at 20) are stored under `documents` on the node and run as an
inline batch—one `agate_processed_item` per file—via `execute_json_input_batch_setup`.

S3 Input scans claim object revisions through `agate_s3_ingestion_ledger` so unchanged
content is skipped across runs. A stable `source_id` is stored on the node params
(minted automatically). The **Reprocess completed files** setting reclaims previously succeeded
revisions so the same files can be run once more. Replay bypasses the ledger and
re-executes stored inputs.

The worker records node ID and type for AI usage. Agate resolves display names from
the current graph and metadata label, with node type as a fallback, so every node
needs a useful product label.

### Processing Guard

`ProcessingGuard` is an optional middle node and the only first hop after Text,
JSON, or S3 Input. Empty criteria pass the story through. Each limit type can
appear once. Every configured rule is evaluated. Current criterion types are
`word_count` (`less_than` or `greater_than`, exclusive) and
`estimated_entity_references` (a `greater_than` ceiling on total
name-like spans, including repeats). The name estimate uses the versioned
`name_span_v1` heuristic in the node package. It does not call a model. Findings
are labeled as an estimate.

When any rule triggers, the executor raises `NeedsAttention` with the guard
findings. Descendants are not scheduled, and their hooks and side effects do not
run. The processed item and, when every held item follows the batch rule below,
the run end as `needs_attention` with an empty `error_message`. Batch rollup is:
any `failed` item makes the run `failed`; otherwise any `needs_attention` item
makes the run `needs_attention`; otherwise the run is `succeeded`.

Rerun and replay stay available. They run the guard again. Item rerun accepts
`continue_past_processing_guard` for one attempt: the guard still records findings,
sets `continued_anyway`, and later steps run. A later rerun stops again unless the
flag is sent again. Adaptive extraction is not part of this path.

### Embed Images

`EmbedImages` writes a description of each image, then embeds the descriptions with the
project embedding model. It reads images from an `image` object or an `images` list anywhere in
the upstream payload. Each image needs a `url` or `base64` field; `id` (or `image_id`),
`caption`, `alt`, `description`, and `credit` are optional. A dict outside an `image` /
`images` key counts as an image only when it has `base64`, or a `url` plus a `caption`, `alt`,
or `credit`, and has no article fields (`headline`, `pub_date`, `published_at`, `entry_id`, or
a body field such as `body` or `content`). A `url` dict with a `title`, `author`, or `byline` counts
only when it also has a `caption` or `alt`. An article object's `url` is its page, so an article
with no images returns the "No images found" warning. Without an `images` list, an article and
an image can look alike; these rules are a heuristic, and an `images` list is the reliable
input.

The node sends each image to the description model as an inline image part, after the text
prompt, through `call_llm(..., images=[...])`. `backfield_ai.image_input` downloads a `url`
through LiteLLM's fetcher, which refuses private and internal addresses and stops at 25 MB. It
then scales the image so its longest side is at most 1,568 pixels and its size at most 3 MB,
inside the Bedrock Converse limits of 3.75 MB and 8,000 x 8,000 pixels. Small JPEG, PNG, GIF,
and WebP images go through unchanged; sources over 50 million pixels are refused. When an image
cannot be fetched or decoded, the node describes it from its text alone, sets
`vision_input: false` on its row, and adds a warning. When the call with the image fails (for
example, the model cannot read images), the node makes one more call without the image, with the
text-only prompt (a custom prompt stays as written), sets `vision_input: false`, and adds a
warning that names the error class only (provider messages can quote keys or URLs, so the
warning carries none of their text). `vision_input: true` means the description came from a request
that carried the image. When the text-only call also fails, the image gets no description and
is not embedded: its row has an empty `generated_text`, an empty `embedding`, and
`description_error` set to the error class only. The node adds a warning for each failed call
and one that counts the images with no description. DB Output keeps the `substrate_image` row
for such an image, stores no `substrate_image_embedding` row for it, and counts it under
`failed` in `image_embeddings_persist`. A stored description from an earlier run stays as it
was.

When the embedding call fails, the node fails with an error that names the error class only (for
example, `RateLimitError`). When one image in a successful call gets no vector, its row has an
empty `embedding` and `embedding_error` set to the error class, or to `Embedding failed.` when
there is no class. The same rule applies to `embedding_error` on the
`substrate_*_semantic_document` rows. The worker log has the provider message.

The default prompt asks for what is visible. A saved flow that still holds the earlier
text-only default prompt gets the new default when the image is attached. `credit` is stored on
`substrate_image.credit`.

### Document Chunker

`DocumentChunker` is an optional middle node that must sit directly after the input
bookend or after `ProcessingGuard`. At most one Chunker is allowed per flow, and
every following step must go through it when present (enforced in guided UI, Agate
API graph create/update, run trigger, and `execute_graph`).

`GeocodeAgent` must have `PlaceExtract` in its transitive branch ancestry (same rule as
metadata `requiredUpstreamNodes`). Guided save, canvas invalid highlighting, Run, Agate
API create/update, run trigger, and `execute_graph` all reject Geocode without Place
Extract on that branch.

Defaults are approximately 4,000-token pieces with 250-token overlap. Splitting prefers
paragraph boundaries, then sentence boundaries, then a hard cut. Sentence breaks are
abbreviation-aware (shared with PlaceExtract mention reconstruction and auto-connection
evidence windows) so tokens like `St. Paul`, `Dr.`, and `U.S.` do not force a cut.
Short documents emit one chunk with `split_required=false`. Flows reject documents that
would exceed 50 chunks.

The Chunker preserves the original `text` and carries a reserved transient envelope
(`__document_chunk_envelope`) for downstream extractors. Public run JSON only includes
a bounded `chunking_summary` (counts, offsets, short previews). Place, Person,
Organization, and Custom Extract consume the envelope when present: they process chunks
with concurrency 3, all-or-nothing failure, ownership-range grounding, and
document-level named/abbreviated stitching (Custom Extract exact-merges only). Without
a Chunker, those extractors preflight the composed prompt against the selected model's
context window (8,000-token fallback when metadata is unknown) and fail with guidance
to add Document Chunker. Article Metadata and Embed Text keep whole-document outputs
but truncate prompt/embedding body input safely.

Person and Organization Extract do not ask the model to copy
article sentences. The article is cut into numbered units (`agate_utils.text_units`): a blank
line, or a line break after a finished sentence, starts a new unit, and everything else is split
at sentence ends (a quotation that spans several sentences stays in one unit, so a mention of the
speaker covers the whole quote), with a size cap for text that has no punctuation. The prompt shows
`[12] Some sentence.`, and each mention in the model's reply is a unit number (or a
`[first, last]` range, for example a quote split by attribution) plus a quote flag. Backfield
turns those into the exact article text with `start_char` and `end_char`, so the model never
writes article text back, which keeps a provider's copyright filter from blocking the reply, and
mentions always match the article. Numbering happens once per article, so chunks share unit
numbers; a chunk owns the units that start inside its own range, and a person or organization
is kept by the chunk where its first mention starts. Output is always the compact array format;
there is no output-mode setting, and a saved `output_mode` in an older flow is ignored.

The prompt the model receives has two parts. The editable part (`prompts/extract.md`, or a flow's
own saved prompt) holds editorial rules only. The output layout, short codes, and unit-number
rules are added by code (`compact_prompt.py` and `prompts/_output_format_compact.json`) and are
shown read-only in the panel, so editing a prompt cannot change what the parser expects. Keep
layout instructions out of `extract.md`.

A flow saves a prompt only when someone edits it. New nodes start with none and follow the
bundled prompt. The panel says the prompt "has been changed from its default" and offers "Reset to
default" to drop a saved copy. Older flows saved a copy of the bundled prompt when the node was
added; those copies resolve to the bundled prompt at run time when they match a version listed in
the node's `legacy_prompts.py`. When you change `extract.md` for Place, Person, or Organization
Extract, add the fingerprint of the version it replaces (`prompt_fingerprint` in
`agate_nodes/place_extract/prompt_template.py`) so existing flows follow the update.

Embed Text input limit: the embedding model (`text-embedding-3-small`) rejects inputs over 8,192
tokens, so the composed input (headline, body, then metadata) is capped at 8,000 real tokens
(`cl100k_base`, counted through LiteLLM's bundled tokenizer, no network needed) and at 50,000
characters, because Amazon Nova Multimodal Embeddings refuses longer text outright. Only the article
body is shortened, so very long articles are embedded from their opening text and the vector
does not reflect the tail. The output sets `truncated: true` when this happens. This is a
deliberate short-term choice; chunked or averaged embeddings would be a future change.

GPT-5.6 extract completions (`gpt-5.6`, Sol, Terra, Luna) always send
`reasoning_effort=none` and an explicit completion budget (default 8,192 tokens,
retried once if the JSON is empty or truncated). Do not fall back to `minimal`; 5.6
does not support it. Place, Person, and Organization Extract send
`reasoning_effort=low` to the original GPT-5 family (`gpt-5`, `gpt-5-mini`,
`gpt-5-nano`): at `minimal`, nano answers the extract prompt with an empty list for
articles full of entities. Other GPT-5 calls still pick the lowest LiteLLM-supported
effort (`none`, then `minimal`). GPT-6 and later also default to `reasoning_effort=none`,
but omit temperature unless the caller explicitly requests `reasoning_effort=none`: at the
default, temperature 0 often makes GPT-6 return an empty JSON list. Every `call_llm` call (Agate nodes, Stylebook review, worker adjudication) goes
through LiteLLM and this completion helper, and each attempt is recorded as an AI call record
whenever a tracking context is attached: Agate runs and Stylebook review runs. Outside Agate
runs, missing provider keys fall back to environment variables such as `OPENAI_API_KEY`.
Models that LiteLLM's model map flags `supports_sampling_params: false`, such as
Claude Opus 5.5, Sonnet 5.5 and Haiku 5.5, also omit temperature, because
Anthropic's API rejects the parameter for them.

## Canvas components

`ui/NodeComponent.tsx` uses React Flow `NodeProps`, normally wrapped in `memo`.
Match existing node cards:

- `w-[280px]` card width and selected `ring-2 ring-primary`;
- category-derived icon and background from `nodeUtils.ts`/`nodeColors.ts`;
- short muted preview text;
- explicit handle IDs matching metadata ports.

Handles exist for topology resolution but are hidden on the guided canvas because
wiring is automatic.

## Panel shell and tabs

`NodePanel.tsx` owns drawer chrome, scrolling, metadata description, dependency
guidance, tab navigation, invalid-connection messaging, and lazy panel loading.
Package panels render only inner content.

`GraphPanelContext` provides organization and project IDs and project AI-model
loading. Nodes inherit the project's Stylebook, so panels never select one. Reuse
that context and existing helpers instead of calling Core directly from a package
panel.

Tab IDs and labels are centralized in `src/lib/nodePanelTabs.ts`. Current routing:

| Node type | Tabs |
|---|---|
| Text Input, S3 Input | Settings; Output when run output exists |
| JSON Input | Settings, Info; Output when run output exists |
| Place, Person, Organization, Custom Extract | Settings, Prompt, Output, Info |
| Article Metadata | Settings, Prompt, Output, Info |
| Geocode Agent | Settings, Models |
| Embed Text, Embed Images | Settings, Info |
| Gather | Settings, Info; Output when run output exists |
| Processing Guard | Settings, Info; Output when run output exists |
| Document Chunker | Settings, Info; Output when run output exists |
| JSON Output | Output only when run output exists |
| Backfield Output | Settings, Stylebook, Connections |
| S3 Output | Settings; Output when run output exists |

Wrap each panel section in `NodePanelTabGate`. Update `getNodePanelTabs` whenever a
panel adds or removes a section.

### Panel design conventions

- Primary labels use `text-sm font-medium`; use `FieldLabel` for required fields.
- Helper copy uses `text-xs text-muted-foreground`.
- Intro and empty-state copy uses
  `text-sm text-muted-foreground leading-relaxed`.
- Top-level tab content uses `space-y-4`; label/control groups use `space-y-2`.
- Numeric values that users type freely use text inputs rather than browser number
  spinners.
- Use **Stylebook** in user-facing panel copy, not “catalog.”
- Apply the product-copy and message rules in
  [`frontend/conventions.md`](frontend/conventions.md).

Panel props should include only what the panel reads. For editable fields, treat
`editMode` and `setNodes` as a pair and patch only the selected node's `data`.
Merge defaults before rendering.

AI model selects use `apps/agate-ui/src/lib/nodePanelAiModel.ts` and
`graphContext.fetchProjectAiModels`. Display the catalog model name and persist its
provider/model and configuration IDs. Do not hard-code model presets. Stylebook
selection persists `stylebook_id`; the reader accepts the older camelCase key only
for compatibility.

## Output and review integration

Panel Output tabs use `currentRun`, `nodeOutputLookupSpec`, and
`getNodeOutputById`. Add `VisualizationComponent.tsx` only when the run detail
needs a node-specific visualization.

Processed-item review tabs are `info`, `places`, `people`, `organizations`,
`images`, `meta`, `custom`, and `json`.

- Use panel plus JSON for diagnostic and pass-through output.
- Feed an existing entity lane when output enriches places, people, or
  organizations; document the consolidated merge contract.
- Add a dedicated editable review surface only when users must edit a distinct
  record domain. Extend the shared overlay and reviewed-output merge.
- Do not add a second visualization that duplicates an existing entity review
  surface.

Custom Extract is the reference for a non-canonical editable record domain.
Locations, people, and organizations use the entity implementation path.

## Checklist

1. Add package runtime, metadata, typed schemas, and focused tests.
2. Add runtime re-export and runner registration.
3. Declare ports and upstream requirements; verify graph compatibility.
4. Author node and panel UI in the package source.
5. Register panel tabs and any new icon.
6. Wire output lookup, visualization, persistence, or review only when required by
   the node contract.
7. Run `npm run sync-nodes` from `apps/agate-ui` and check the panel in the app.
8. Run targeted tests, then:

```bash
make lint
make test
```

Run `make smoke` when execution or persistence crosses live service boundaries.
