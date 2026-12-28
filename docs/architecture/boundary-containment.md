# Boundary containment: shares of area, not a distance tolerance

Containment search asks whether a location lies inside a stored boundary, such as a city or a county. This note records a measurement of how two independently drawn boundary maps disagree, and the design decision that follows from it.

## Decision

Containment uses no distance tolerance. The boundary store follows this design (see [The store](#the-store)), and the search rules are in [Searching a stored boundary](#searching-a-stored-boundary). No public route uses the search yet.

- A point, or another shape with no boundary link, is tested exactly against the stored polygon (`ST_CoveredBy` with no buffer).
- At load time, the loader records every pair of boundaries that share area, with the share of each boundary's area inside the other. The store does not assume that one unit type nests inside another. A city can span counties, a county can lie inside a city (the five counties of New York City), and a city can equal its county (Baltimore).
- Containment comes from those shares:
  - Same source and same vintage: A is inside B when at least 99.99% of A's area is inside B. A share at or below 0.01% is no overlap. Anything between is a real split.
  - Containment is transitive. If A is inside B and B is inside C, A is inside C.
- A layer from a different source, such as a city's own neighborhood map, declares its parent: one boundary that contains every shape in the layer. The layer record stores the declared parent, who declared it, and the date. The declaration is the approval, one decision per layer. A city publishes its neighborhoods as parts of the city, so membership comes from the source, not from a comparison of two maps.
  - Each shape in the layer is inside the declared parent and its ancestors. No overlap is recorded between a shape and the other boundaries of the parent's source, so a drawing sliver over a neighboring boundary causes no partial match.
  - The geometry is a check. The loader prints the lowest shares inside the declared parent, and it stops if a shape has less than half its area inside. That catches a layer that includes land outside the city, or a declaration that names the wrong city.
  - A layer that cannot declare one parent, such as a county map that covers several towns, needs a per-shape review step. That step is not designed yet.
- The parent of a boundary is the smallest boundary that contains it and is not equivalent to it. A city that spans two counties has its state as its parent.
- A search by a stored boundary returns contained matches. It also returns, separately, locations linked to a boundary that only partly overlaps the search boundary, marked as partial with the share inside.

## The store

The tables are in `packages/backfield-db/src/backfield_db/boundary_models.py`. The rules that fill the overlap table are in `packages/backfield-entities/src/backfield_entities/geo/boundary_overlap.py`.

| Table | Holds |
|---|---|
| `backfield_unit_type` | The registry of unit types. `is_administrative` separates units of government (`state`, `county`, `city`) from other layers (`cdp`, `neighborhood`). A Census designated place is a statistical area, so it is not administrative. |
| `backfield_boundary_license` | The license and attribution of a source. |
| `backfield_boundary_layer` | One loaded file: owner, source, vintage year, license, and an optional declared parent with who declared it and when. The key is unique for each owner. |
| `backfield_boundary` | One MultiPolygon (SRID 4326) with its layer, unit type, source ID, `nesting_level`, `effective_from` and `effective_to`, and the computed parent. A CHECK refuses an invalid or empty shape. |
| `backfield_boundary_overlap` | One row for each pair of boundaries that share area: the share of each inside the other, the two containment flags, and the method (`same_source` or `declared_parent`). |

Each layer has an owner, `organization_id`. A layer with no owner is shared reference data that every organization sees, such as the TIGER states, counties, and places. A layer with an owner belongs to that organization, such as its neighborhood map or a named region, and other organizations do not see it. Each layer records its own license.

Overlaps only join layers that one organization can see together:

- Same-source comparison matches layers with the same source, vintage, and owner. Two organizations can load files under one source label, and their shapes are not compared.
- An organization layer can declare a parent in a shared layer or in a layer of its own organization. A shared layer can declare a parent only in a shared layer.
- So a shared boundary is never inside an organization's boundary, and its parent is always shared.

A read on behalf of an organization filters layers with `layer_visible_to` in `packages/backfield-entities/src/backfield_entities/geo/boundary_layers.py`: shared layers plus that organization's own. Deleting an organization deletes its layers, their boundaries, and their overlap rows. Shared layers stay.

`record_layer_overlaps` runs after a layer's shapes are inserted. It does these steps in this order:

1. When the layer names a parent, it checks the declaration. It refuses a parent that the layer's owner cannot see, and a parent in an organization layer for a shared layer. It refuses a parent from the layer's own source, vintage, and owner, because those shapes are compared by share of area. It stops when a shape has less than half its area inside the parent.
2. It writes the declared-parent rows: each shape is inside the parent and every boundary that contains the parent.
3. It applies the same-source rule to every boundary with the layer's source, vintage, and owner. A share comparison never replaces a declared-parent row.
4. It sets the inside flags that follow from chains: A inside B and B inside C makes A inside C.
5. It recomputes the parent of each affected boundary.

Search reads the stored flags and does not recompute them. `nesting_level` is a label only. Containment and the parent never come from it.

A declared-parent layer copies the containers of its parent when it runs. After a layer on that chain is reloaded with different shapes, run the declared-parent layers below it again.

Shares are areas on the spheroid (`geography`), so they do not depend on a local projection. The measurements below used Maryland State Plane meters. On the 2026 Maryland place and county files, the spheroid shares differ from the State Plane shares by at most 0.0001 percentage points over 652 pairs. No pair changes its decision: 529 places are inside one county, 7 are split, and no share falls in a suspect band.

## Searching a stored boundary

One predicate decides how a location relates to the search boundary. It is in `packages/backfield-entities/src/backfield_entities/geo/boundary_match.py`. Article search (`match_articles_in_boundary`), cell counts (`aggregate_article_geo_cells_in_boundary`), and canonical location search (`match_locations_in_boundary`) all use it. The point-and-radius search and the bbox search do not use it (see [Searching by point and radius](#searching-by-point-and-radius)).

A location can name the stored boundary that it stands for, in `boundary_id` on `substrate_location` and `stylebook_location_canonical`. The geocode agent sets this link (see [Linking a place](#linking-a-place)), and the shape of a linked location is the stored outline (see [The shape of a linked place](#the-shape-of-a-linked-place)). Deleting a boundary clears the link and keeps the location.

| Location | Contained | Partial |
|---|---|---|
| Linked to a stored boundary | It names the search boundary, or the overlap table records it as inside. | The table records only an overlap. The match has the table's share of the location's area. |
| Point | The polygon covers it. | Never. |
| Line, such as a street | The polygon covers the whole line. | Part of the line is inside. The match has that share of its length, in meters. |
| Box, or any other shape with no link | The polygon covers the whole shape. | The shape overlaps. The match is approximate and has no share. |

- **A link decides alone.** The geometry of a linked location is not read. When the overlap table has no row for the pair, there is no match, even where the two shapes cross on a map. Two boundaries from different vintages have no row, so a location linked to a 2026 county does not match a search for the 2027 county.
- **A box has no share** because it is larger than the place it stands for. A share of the box is not a share of the place. A box that is wholly inside is contained, because the place is then inside too. An unlinked polygon with the kind `boundary`, and a polygon with no kind, follow the box rule, because their source is not known.
- **A shape that only touches the search boundary is outside it.** A point on the line itself, or a street that runs exactly along it, is contained in both neighbors. A set of points (MultiPoint) follows the point rule: it is contained when every point is, and otherwise it does not match.
- **No cutoff hides a small share.** A location that is larger than the search boundary is also a partial match: a story linked to Maryland is a partial match in a search for Carroll County, with the small share of Maryland that the county covers.
- **A mention's `extent` has no effect.** The result has the match and its share, so the caller can sort or leave out weak matches.
- **An article takes its best match:** contained, then the highest share, then approximate. Cell counts use contained matches only.
- **The search boundary must be visible** to the project's organization (`layer_visible_to`). Another organization's boundary gives the same error as one that does not exist.

The predicate needs PostGIS. On SQLite the search raises an error, because an empty result would look like an answer.

On the 2026 Maryland files, Baltimore city lies inside the box of Baltimore County. A search for the county by its polygon does not return a story at a point in the city, or a story linked to the city. A story linked to Mount Airy is partial in Carroll County (66.6%) and in Frederick County (33.4%), and contained in Maryland.

## Searching by point and radius

A radius search asks what is near a point. The distance from a point to the state around it is zero, so distance alone would return every story about Maryland for a small circle anywhere in Maryland. The rule is in `packages/backfield-entities/src/backfield_entities/geo/radius_match.py`, and article search and canonical location search both use it.

| Location | Matches when |
|---|---|
| Linked to a unit of government (`is_administrative`: a state, a county, or a city) | The whole unit is inside the circle, for every `extent`. |
| Anything else: a point, a street, a neighborhood, a Census designated place, or a shape with no link | It is within the radius. A mention with the extent `within_place` also needs the whole shape inside the circle. |

- **The stored unit type decides, never the size.** A half-mile town follows the same rule as a state.
- **A story that is linked only to a city does not answer a small circle inside that city.** Search by the stored boundary to find it.
- **A large Census designated place, such as Columbia, still matches by distance,** because it is not a unit of government.
- **A box with no link still matches by distance,** also when it stands for a state. The rule applies to it after the place is geocoded again and linked.
- The bbox search has no such rule. It returns a state when the box touches it.

## Linking a place

The geocode agent decides the shape of an area before it asks any geocoder. An area is a country, state, county, city, neighborhood, region, natural place, road span, or political district. A street is a line, so it does not follow these rules.

- **A boundary exists:** the place is linked to it. The agent's output has the link and not the outline, because the outline of a state is hundreds of kilobytes. The worker saves the link and no copy of the outline. If the boundary was removed in the meantime, the place is saved with no link and no shape, and with the reason `outline_gone_before_save`.
- **No boundary exists:** the agent abstains. The place keeps its name, type, and Stylebook identity, and has no geometry. It is not sent to review. If the place was saved earlier with a box, the box is removed, unless an editor chose it. A place that is already linked keeps its link. A bounding box from a geocoder or a language model is not stored, because it also covers the neighbors of the place.
- **The lookup fails:** the place goes to review with the error. A failure is never recorded as "no boundary".

`geocode_disposition` on the place entry, and in `source_details_json` of the location, records the decision: `linked_boundary`, `abstained_no_boundary`, `abstained_ambiguous_boundary`, or `abstained_no_boundary_lookup` (the run had no database). A load that removes the outline of a linked place writes `outline_removed`. A save that finds that the boundary is gone already writes `outline_gone_before_save`. The check that a run got enough geometry does not count an abstention or a removed outline as a geocoder failure. The check that a new run does not erase an article's geography does the same, with one exception: `outline_gone_before_save` does not excuse the loss of an older shape. The new run then fails. The older geography stays only when the run did not commit before that check. A run that asks a model to match a place, a person, or an organization commits before it waits for the answer, and the older geography is already gone by then. So a failed run does not prove that the older geography is still there: look at the places of the article. In both cases, process the story again: the agent then finds that there is no boundary.

Two shapes are kept without a link. A shape that an editor drew in the Stylebook stays as it is. A natural place that is small enough for a point keeps its point.

The lookup (`packages/backfield-entities/src/backfield_entities/geo/boundary_lookup.py`) compares names and never shapes:

- The location type selects the unit. A `city` is a `city` or a `cdp` boundary, and a `county` is a `county` boundary.
- A county or a city needs its state, and is looked up inside the newest stored state with that name. A neighborhood also needs its city.
- Names are compared without case, accents, and punctuation, and `St.` equals `Saint`.
- A county matches its full name first, and then the name with a word such as "County". So a county called "Baltimore" is Baltimore County, and never Baltimore city.
- A city matches with or without its description ("Mount Airy", "Mount Airy town"). When several places share a name, the extracted county chooses, and then an incorporated place comes before a Census designated place. The county only breaks a tie, because an extracted county is often wrong.
- When more than one boundary is left, there is no link.

**Every write of a location's shape sets or clears the link.** `assign_geojson_geometry` clears it. `assign_geojson_geometry_exact_kind` requires the caller to state it.

A shared name can give the wrong unit. In Maryland, Bel Air, Chevy Chase, and Queen Anne are each a town and a Census designated place, and a mention with no county gets the town.

The public article and location routes return no `geometry_json` for a linked place. They return its `geometry_type`. The cleanup routes return the outline, because an edit needs the values before and after.

## The shape of a linked place

An outline is stored once, in `backfield_boundary`. A saved place, a Stylebook record, or a location cache row that has a `boundary_id` has no shape of its own: `geometry` and `geometry_json` are empty. It keeps `geometry_type`, `geometry_kind`, and its map cell, which are small. A place with no link, such as a point, a street, or a shape that an editor drew, keeps its shape on its own row.

**An empty `geometry` does not mean that a place has no shape.** Code that needs the shape reads it through `packages/backfield-entities/src/backfield_entities/geo/place_shape.py`:

| To | Use |
|---|---|
| Read the GeoJSON of one row, or of a list of rows | `place_shape`, `place_shapes` |
| Ask whether a loaded row has a shape | `row_has_shape` |
| Keep the rows that have a shape, in a query | `has_shape` |
| Search by radius or by box | `near_place_ctes` in `geo/radius_match.py` |

- **The link decides.** When a linked row still has a shape of its own, that shape is not read, also not by the matching of names and points (`unlinked_shape`). A save of the unchanged outline does not remove it.
- **The searches test each outline once.** `near_place_ctes` finds the near boundaries first, and then the places that are linked to them. Outlines and own shapes each use the spatial index on their table. A search over `COALESCE` of the two shapes could not use an index.
- **An editor who saves an unchanged outline keeps the link.** A changed shape goes on the row, and the link is cleared.
- **An export of a Stylebook has the outline and not the link**, because another database has other boundary ids. An imported record therefore has a shape of its own.

### When a layer is loaded again

A changed outline is the new shape of every linked place at once. No place is geocoded again.

- **The map cell** is stored on the place, so the load computes it again for each linked place, record, and cache row of a changed boundary, in the same transaction. The load report gives the number.
- **A load and the writers of linked places take turns.** A writer reads the outline and then saves the map cell, so it shares a lock from before the read until it commits, and a load waits for it (`geo/boundary_lock.py`). While a load runs, a story with places and an edit of a shape wait. So does each change that can touch more than one place or record, such as a link, an unlink, a merge, or a delete, because it could otherwise deadlock with the load. An edit in an API gives up after `BACKFIELD_PG_LOCK_TIMEOUT_MS`.
- **Each write of a shape locks its row and reads it again first** (`lock_shapes`), also when the row looks unlinked. A worker can link a place after an editor's request read it. Without the second read, the new link would stay next to the shape that the editor drew, and every reader would take the outline.
- **A record is applied to its saved places only with the shape that the editor saw.** The apply route answers 409 when the record has no shape now, or another one than the page sent, because the saved places can have shapes that an editor drew.
- **The extent of a mention** is not computed again. The worker sets a container mention to `within_place` when the story also names a smaller place inside it, and it compares the shapes when it saves the story. A new outline can change that answer only when the line moves across a whole place. The extent is set again when the story is processed again.

A new vintage is a new layer with new boundaries. A place stays linked to the old one until it is geocoded again, so do not delete an old layer while places are linked to it: each of them would lose its shape.

### When a boundary is deleted

The link is cleared, and the place has no shape, unless its row has another one (see below). **A Stylebook record stays**, with its name, aliases, and stories. It is active, no radius, box, or cell search finds it, and the Stylebook check for missing geography lists it. An editor can draw a shape or merge the record. The record is not linked again on its own: a saved place gets a link when a later story names it, and a record does not take a shape from its saved places.

The alternatives were to refuse the deletion, which would stop a layer from being loaded without a shape that its source removed, and to copy the outline to each place first. A copy looks like a shape that an editor drew, so nothing would replace it.

A load that removes a boundary also empties the type, the kind, the map cell, and any copy of the outline on its places, and the load report gives the number. When an editor gave a saved place the outline of its record, the load also clears the mark that protects that choice, so that a later story can link the place again. **Do not delete a boundary or a layer with SQL while a place, a record, or a cache row is linked to it.** The database then clears only the link. A row with another shape keeps the map cell of the deleted outline, so the cell searches find it in the wrong place, and no command corrects that row. A row with the mark of an editor stays without a shape until an editor changes it. To remove one boundary, load its layer again without it: a load makes the layer match its input exactly, and does the steps above. For Census files, that is a run of `backfield boundaries load-tiger` with files that do not have the unit. The last boundary of a layer cannot be removed this way: `load-tiger` refuses a file with no record for the state. That is on purpose, because a wrong file or state code would otherwise empty the layer. Nothing needs an empty layer today. If you must have one, call `load_boundary_layer` from Python with the `LayerSpec` of the layer and an empty list. It does the same steps for the places.

**A row with another shape keeps it.** A linked saved place or record can have a shape that is not the outline. A person wrote it with SQL, or it is an older outline that `remove-copies` left. Nothing on the row tells the two apart, so the load clears only the link, computes the map cell from that shape, and lists the row in its report. An operator must check these rows, because every search reads the shape from then on. The two shape columns can disagree. A column that is empty or holds the removed outline gets the shape of the other one. When both hold another shape, both stay, and the map cell follows `geometry_json`. A cache row always loses its shape.

### Removing the old copies

Linked places used to hold a copy of the outline. [Database migrations](../operations/migrations.md#copies-of-stored-outlines) describes the command that removes the copies, and the one that puts them back for an older version.

## The map cell of a place

Each location stores one H3 cell, not a set of cells that covers it. The cell counts add a place to the one cell that its cell rolls up to. `packages/backfield-entities/src/backfield_entities/geo/h3_index.py` chooses the cell from the shape alone:

- **An outline** (a valid Polygon or MultiPolygon that is not a rectangle) gets the cell of its centroid. When the centroid is outside the shape, it gets the cell of an interior point. This covers a crescent, a hole, and a gap between islands. The rule applies to every outline, also one that an editor drew.
- **A rectangle, a line, and an invalid shape** get the cell of the center of their bounding box.
- **The resolution** comes from the size of the bounding box in both cases. It decides the zoom levels at which a place is counted.

The point is inside the outline. The center of the cell can be outside it, because a cell is often larger than the place. The cell of Baltimore County has its center in Baltimore city.

A stored cell changes when the shape is written again, and when a layer is loaded with a changed outline.

## Loading TIGER/Line

`backfield boundaries load-tiger --state 24 --vintage 2026 --dir <directory>` loads the states, counties, and places of one state. The directory must hold `tl_<year>_us_state.zip`, `tl_<year>_us_county.zip`, and `tl_<year>_<state>_place.zip`, as the Census Bureau publishes them. The command does not download them; when a file is missing, it prints the file's URL. `--dry-run` loads, prints the review, and rolls back. `--json` prints the result as JSON.

- **Layers.** Each kind of each state is one layer: `tiger-2026-state-24`, `tiger-2026-county-24`, and `tiger-2026-place-24`. The three use one source (`census-tiger-line`), one vintage, and one owner, so the same-source rule compares them. If one of the three differed, no county would contain a city, and no error would say so. The owner is shared by default; `--organization-id` gives the layers an owner.
- **Unit types.** A state is `state` and a county or county equivalent is `county`. A place with a class code that starts with `C` is `city`, and one that starts with `U` or `M` (a Census designated place, also on a military installation) is `cdp`. The name is `NAMELSAD` ("Baltimore city", "Baltimore County").
- **License.** Every TIGER/Line layer cites the license `census-tiger-line-public-domain`: public domain, U.S. Census Bureau.
- **Rings.** A shapefile marks an outer ring clockwise and a hole counterclockwise. The reader keeps each hole inside its outer ring. The 2026 Maryland place file has 111 holes, Mount Airy among them. A reader that made each ring its own polygon, or that dropped the holes, gives invalid shapes, and the load refuses them.
- **Coordinates.** TIGER/Line coordinates are NAD83 (EPSG:4269). The loader stores them as SRID 4326 without a transformation. The two datums differ by about a meter or two in Maryland, which is below the precision of the boundaries. A transformation would make the stored coordinates depend on the PROJ grids of the machine.
- **Validity.** The load refuses an empty or invalid shape, names it, and writes nothing. It does not repair shapes.

The load is idempotent. The shapes go into a staging table and are compared with the stored rows by GEOID: attributes and the exact bytes of the geometry. Only a new, changed, or removed shape is written, and the overlaps of a layer are recorded again only when the layer changed. A second run of the same files writes no row: no license, layer, boundary, or overlap row gets a new row version. A shape that is no longer in the file is removed. The boundaries whose parent it was get their parent again.

Loads run one at a time. Each load takes a transaction-level advisory lock, so a load never compares its shapes with a half-written peer.

The review comes from the stored rows, so a second run prints the same review:

- the number of places inside one county (a place equivalent to its county counts),
- each place split across counties, with its share in each county and its parent,
- each same-source pair with a share in a suspect band,
- each county whose parent is not the state,
- the area of each shape against `ALAND + AWATER` from the file. The tolerance is 0.1%.

On the 2026 Maryland files the load gives 1 state, 24 counties, and 536 places, and 1,103 overlap rows. 529 places are inside one county and 7 are split, with the shares in the measurement below. Mount Airy town is 66.6% in Carroll County and 33.4% in Frederick County, and its parent is Maryland. Baltimore city (place `2404000`) and Baltimore city (county `24510`) are equivalent. Every county's parent is Maryland. No pair has a share in a suspect band. The largest area difference from the Census area is 0.0009% (Martin's Additions village). Maryland differs by 0.000007% and Baltimore city by 0.000015%. A wrong shape fails the check: Baltimore County's outline under Baltimore city's GEOID differs by 640%.

## Why not a buffer

The first plan widened the search polygon by a fixed distance, then tested `ST_CoveredBy`. The buffer was meant to absorb the drawing differences between two maps of the same line. It was set to 30 m from one pair of maps. A second pair did not confirm it:

| Pair | Neighborhoods | Fail at 0 m | 10 m | 20 m | 30 m | 40 m | 50 m | 100 m |
|---|---|---|---|---|---|---|---|---|
| Baltimore City NSA against TIGER place `2404000` | 279 (65 on the city line) | 36 | – | 7 | 0 | – | – | – |
| Salisbury neighborhoods against TIGER place `2469925` | 105 | 79 | 11 | 4 | 2 | 1 | 1 | 0 |

A dash means that the value was not measured for that pair.

In Salisbury, the two failures at 30 m differ in kind:

- Eastern Rt 50 Corridor reaches 31.6 m outside the city line, in thin slivers. This is a drawing difference, a little larger than the worst Baltimore case (26.6 m).
- Jersey Crossroads reaches 74.0 m outside, along a strip about 20 m wide. This is a real shape difference, such as a road right-of-way. It is still 98.6% inside the city.

A buffer has three problems:

1. Its size depends on the city that was measured. A third map can need a different value.
2. It also moves the line for every point. With a 40 m buffer, an address 35 m outside a city matches a search for that city.
3. It decides silently at query time. Nobody sees which locations it let in or kept out.

Share of area measures the question that membership asks, which is how much of the shape is inside. In Salisbury, the largest share outside the city is 1.41% (Tide Mill), whose edge never reaches 20 m out. Distance and area rank the cases differently. Computing the share once at load time keeps that cost out of search.

Applied to Salisbury, with the layer's declared parent set to Salisbury city: all 105 neighborhoods are inside Salisbury, Wicomico County, and Maryland. The lowest share inside the city is 98.6% (Tide Mill), far from the 50% stop. Every neighborhood lies 100% inside Wicomico County. Two neighborhoods have slivers over the line into Fruitland city (0.11% and 0.003%). Those make no overlap rows and no partial matches. A street address in the part of Tide Mill outside the city line is tested exactly, so it counts as Wicomico County and not Salisbury, while a story tagged with the neighborhood counts as Salisbury.

## Why 99.99% for boundaries from the same source

TIGER/Line cities, counties, and states come from one Census database, so their shared edges use the same vertices. Measured on the 2026 Maryland files (536 places, 24 counties):

- 529 places are inside one county with a share of exactly 1.0. `ST_CoveredBy` agrees for all 529. The result holds after a round trip through WGS84 GeoJSON at 7 decimal places.
- 7 places are split across counties: Templeville (51.3% / 48.7%), Jessup, Hillandale, Calverton, Millington (89.6% / 10.4%), Queen Anne, and Mount Airy (66.6% Carroll / 33.4% Frederick).
- Every other contact between a place and a county is a shared line with zero area. The smallest real split is 10.4%.

So the shares cluster at exactly 0, exactly 1, or well inside the range. The 99.99% and 0.01% thresholds guard against floating-point and processing noise, which the measurement did not show. On this data, any "inside" cut-off above 89.6% (Millington's larger share) gives the same result, and so does any "no overlap" cut-off below 10.4%. The value is not tuned to the data. A 30 m buffer, by contrast, sat between 26.6 m and 31.6 m, where a small change in the value changed the answer.

The loader lists any same-source pair where the smaller shape's share is between 99% and 99.99%, or between 0.01% and 1%. A share in those bands is not expected in one vintage, so it points to a data problem, such as files from different vintages or a processing step that moved vertices. The two shares of a pair divide one shared area by two different areas, so the larger share always belongs to the smaller shape, and only that share says how much of a shape crosses a line. The larger shape's share is small whenever the smaller shape is small: Maryland has 0.06% of its area inside Aberdeen. Checking both shares listed 733 such pairs on the Maryland files and hid the real signal.

## Method

Inputs for the Salisbury pair, retrieved on 2026-12-17:

- Salisbury neighborhoods: City of Salisbury GIS, `https://gis.salisbury.md/host/rest/services/Hosted/Neighborhoods/FeatureServer/35`. 105 features (the count endpoint also returns 105), all valid, last edited 2021-09-02. Requested as GeoJSON in NAD83 (`outSR=4269`). The geometry is not stored in this repository.
- 2026 TIGER/Line places for Maryland, `tl_2026_24_place.zip`: the feature with `NAME = 'Salisbury'`, `Salisbury city`, GEOID `2469925`, a valid MultiPolygon.

Both layers were transformed to Maryland State Plane meters (EPSG:26985), which is the native projection of the Salisbury layer. The queries ran in PostGIS 3.7 inside a transaction that was rolled back.

Method 1, the containment test with a buffer:

```sql
SELECT d AS tolerance_m,
       count(*) FILTER (WHERE NOT ST_CoveredBy(n.geom, ST_Buffer(c.geom, d))) AS fail_count,
       count(*) AS total
FROM nbhd n, city c, unnest(ARRAY[0,10,20,30,40,50,100,250]) AS d
GROUP BY d ORDER BY d;
```

Method 2, the check: the boundary of each neighborhood is sampled every 1 m, and the farthest sample outside the city is its distance. A neighborhood fails at `d` when that distance is greater than `d`.

```sql
CREATE TEMP TABLE dens AS
SELECT n.oid, n.name, max(ST_Distance(p.geom, c.geom)) AS max_out_m
FROM nbhd n CROSS JOIN city c
CROSS JOIN LATERAL ST_DumpPoints(ST_Segmentize(ST_Boundary(n.geom), 1)) p
GROUP BY 1, 2;

SELECT d AS tolerance_m, count(*) FILTER (WHERE max_out_m > d) AS fail_count
FROM dens, unnest(ARRAY[0,10,20,30,40,50,75,100]) d GROUP BY d ORDER BY d;
```

Both methods give the same count at each tolerance. A third check, which used only the vertices of each neighborhood without sampling the edges, undercounted (77, 9, and 2 at 0, 10, and 20 m). An edge can cross outside the city between two vertices that are inside it. A buffer with `quad_segs=64` gives the same result at 20 m as the default.

Share of area outside the city:

```sql
SELECT name, 100 * ST_Area(ST_Difference(n.geom, c.geom)) / ST_Area(n.geom) AS pct_outside
FROM nbhd n, city c ORDER BY 2 DESC;
```

The Baltimore figures come from the earlier measurement: the 2020 Neighborhood Statistical Areas (Open Baltimore, `Neighborhood_NSA`, 279 features) against the 2026 TIGER/Line place `Baltimore`, in a local projection. Of the 65 neighborhoods on the city line, 36 have a vertex outside the city. No outside vertex is more than 26.6 m from the line. The median is 5.7 m.

The county measurement used the 2026 TIGER/Line county file (`tl_2026_us_county.zip`, `STATEFP = '24'`) and the place file above, in the same projection:

```sql
SELECT p.geoid, p.name, c.name AS county,
       ST_Area(ST_Intersection(p.geom, c.geom)) / ST_Area(p.geom) AS share,
       ST_CoveredBy(p.geom, c.geom) AS covered
FROM plc p JOIN cty c ON ST_Intersects(p.geom, c.geom);
```
