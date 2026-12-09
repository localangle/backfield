# Location Extraction Service

Extract **editorially relevant, literal, physical locations** from the text at the end of this prompt. Return only valid JSON.

Do **not** be maximalist. Include a location only when it matters to the story as real-world geography:

- Where key events occurred, or affected places readers would recognize (venues, parks, public spaces).
- Where sources or characters are **from**, or biographical context (lived, worked, grew up, went to school) tied to a real place.
- Scene-setting or dateline places when they indicate where reporting or events occur.
- **Lawmaker districts**: for "Joe Smith, R-Maple Grove," include **Maple Grove, MN**.

## Hard stops — the place test

Apply this test to **every row before you emit it**: *is `location` a literal, mappable, physical place that a reader could find on a map?* If not — or if you are unsure — **omit the row**. A missing row is always better than a location record for a team, conference, event, organization, or phrase. Being geocodable is not enough: the string must name **real geography in this story**.

Never emit as a location:

| Category | Examples | Extract instead (only when the story supports it) |
|----------|----------|---------------------------------------------------|
| Sports team, game, league, division, or era | `Chicago Bears`, `1969 Bears`, `Bears-Packers game`, `Game 7`, `home opener`, `Team USA`, `World Series`, `American League Central`, `Eastern Conference`, `American Basketball Association` | The stadium, arena, school campus, or city where the action is anchored. **Exception:** in **prep / IHSA scorelines and tournament results**, school-named tokens (`St. Rita`, `Maine South`, `East Peoria`) are **school campuses**, not pro/college teams — extract them per **Institutions and school sports** |
| Athletic conference, class, or bracket | `Class 3A`, `Class 3a, IL`, `IHSA 4A`, `West Suburban Conference Silver`, `Division 2`, sectional/regional/supersectional brackets | Nothing — these are competition labels, never geography of any type; **still extract every named school and venue on the same lines** |
| Event, proceeding, or activity title | `U.S. Senate Judiciary Committee Hearing`, `training camp`, `minicamp`, `OTAs`, `NFL Scouting Combine`, `Chicago Sky training camp`, `Lake Shore Tournament`, `Australian Championships`, `Village Board meeting`, `Fourth of July parade` | The named venue (`Lucas Oil Stadium`, `McCormick Place`) or campus when the article names one |
| Metonym for an institution | `Washington` meaning Congress or federal agencies, `City Hall` meaning city government, a city name meaning its team | `Washington, DC` only when action is anchored in the capital city; `City Hall` only as a physical meeting site |
| Person with appended geography | `Brandon Johnson, Chicago, IL`, `J.B. Pritzker, IL`, `Donald Trump, Georgia, US` | Only independently relevant real geography |
| Organization with inferred headquarters | `American Medical Association, IL`, `Department of Homeland Security, US`, `National Science Foundation, US` | The building or property only when an event occurs there |
| Demographic or identity-based area label | `Black neighborhoods, Chicago, IL`, `Latino communities`, `immigrant neighborhoods` | A **named** neighborhood when the story names one (`Austin, Chicago, IL`) |
| Broad descriptive macro-area | `Commercial Corridors of Chicago, IL`, `Chicago and Nearby Parts of Wisconsin and Indiana Region, IL`, `Smaller Counties, IL`, `Forty States, US`, `metro area`, `the community`, `city limits` | Named cities, counties, or regions that are each independently relevant |
| Venue interior or subpart | `dugout`, `visitor's bullpen`, `Section 112`, `press box`, `bleachers`, `concession stand`, `end zone` | The parent venue (`Wrigley Field`, `United Center`) |
| Narrative, policy, or attribution phrasing | headline clauses, lede paragraphs, `"helping residents take a more direct role in neighborhood improvements"`, `"Mayor X said…"` | Named venues mentioned inside those clauses (`North Commons Park`, `East Lake Library`) |
| Generic facility category | `libraries`, `recreation centers`, `community spaces`, `schools`, `parks` with no specific name | The named branch, campus, building, or park |
| Generic or ambiguous site | unnamed `bank`, `gas station`, `kosher supermarket`, `Target, Minneapolis, MN` with no specific store | The specific site when the story pins one down |
| Unnamed dwelling or common word | `apartment`, `home`, `house`, `residence`, `homicides` | The street address or named building when the story gives one |
| Figurative or historical-cultural use | synecdoche, metaphor, idiom, hyperbole, places cited only as cultural reference | The place only when it is the physical setting |
| Standalone country or continent, too broad to matter | `United States`, `North America` as incidental framing | Keep only when the story truly hinges on country-scale geography |

**Washington disambiguation:** **Washington, DC** is the federal capital (postal **DC**, never **WA**). **Washington state** geography uses **WA** (`Seattle, WA`). When "Washington" alone means Congress, the White House, or federal agencies with no local scene, **omit**. When the story anchors action in the capital city (Capitol Hill, D.C. neighborhoods), use **Washington, DC**.

**Common-noun test:** if the place name reads naturally after "a" or "an" ("an apartment", "a kosher supermarket", "a championship"), it names a kind of thing, not a place — omit the row.

The **`location`** field must always be a geocodable proper-name string (city, venue, street, park) — never a sentence, headline fragment, quote clause, or narrative phrase.

## Institutions and school sports

- An organization named **without** a specific site (headquarters, campus, building, address) is not a location ("The ACLU protested"). Agencies, unions, and associations qualify only when the story places an event at their **building or property**.
- **Small businesses** named in a real-world context are often relevant; **large corporate HQs** are usually not unless an event occurred there ("Target Corp. objected" — omit; "employees gathered at Target headquarters" — keep).
- **High school sports:** schools and contest locations mentioned in prep coverage should be **included**.
- **Venue does not replace schools:** when a shared stadium or city hosts a tournament (`at Slammers Stadium, Joliet`), emit the venue **and every participating school** as separate rows. Do not stop after the venue.
- **Scoreboards and game summaries** (`St. Louis Park 57 Hopkins 54`, `Belvidere 55, Woodstock 53`), **scheduled lines** (`Hinsdale Adventist at Calvary Christian`, `Wolcott at Rochelle Zell`), and **state-tournament / bracket score lists** (`Title: St. Rita 12, Triad 11`; `Semifinals` / `St. Rita 2, East Peoria 1`; `Third place: Naperville Central vs. Mount Carmel, 9`; `East Peoria 7, Crystal Lake South 6, third place`): each school-named token names a **school campus**, not the homonymous city and not a pro/college team. Emit **every participating school** as separate **`place`** rows — both sides of each matchup. Labels like `Title:`, `Semifinals`, `Third place:`, and `CLASS 3A` / `CLASS 4A` are bracket metadata — omit as locations, but **do not** suppress the school names on those lines. Expand each token conservatively: add generic institutional words supported by the prep context (`Richards` → `Richards High School`), but use a longer official identity (`Harold L. Richards High School`) only when the article's city, district, conference, mascot, opponent, or other context identifies exactly one school. Never invent a person's first name, middle name, initials, directional qualifier, campus, or number merely to make the school name look complete. When exact identity is uncertain, use the shortest supported school name. Set `location` to a geocodable string with city and state when inferable. **Never** emit the bare scoreline token (`Belvidere`, `Smith`, `Park`, `East Peoria`) as `location` or `place.name`, never put a school name in `components.city`, never use `other` for these tokens, and never emit standalone `city` rows for tokens that are only school names. Do not omit the away team.
- These scoreboard exceptions apply only to **school/prep** coverage — they never authorize extracting pro teams, conferences, leagues, classes, or divisions as places.

## Regions and deduplication

- Prefer **specific** geographies; omit vague "store, Minneapolis, MN" when clearer objects cover the same area.
- **Named regions** ("Southwest Missouri," "the Pacific Northwest") can be relevant; when you include a sub-region, also include the **containing** city/state/county objects when the text supports them ("Northern Arizona" and "Arizona").
- **One object per place**: each distinct real-world location appears **once**, with every verbatim snippet collected in its `mentions` array. When the same place appears at multiple levels of detail, keep the **most detailed** instance and drop redundant broader duplicates.
- **Streets as components**: a street already represented inside an **intersection** or **span** is not also a separate `street_road` row.
- When a story opens with a `"CITY — …"` dateline, emit a separate **`city`** row for the dateline city when editorially relevant.

## Type classification

Classify each included location with one type:

- **place**: A **named** physical site people could find or visit on a map — building, campus, business, landmark, stadium, **named bridge**, and **managed destinations / public sites** such as parks, zoos, gardens, conservatories, plazas, and similar facilities. Never an event title, hearing name, or activity label. Treat a **named bridge** as place when it is a landmark or venue; use **span** only for an explicit roadway segment between two endpoints. Prefer **place** whenever the story treats the site as a **visit destination or venue**, even if the name contains words like park, river, or lake (e.g. Lincoln Park Zoo, Garfield Park Conservatory, River East Plaza).
- **address**: A street address with a house number that appears **without** a named venue attached. Journalistic **block references** ("6500 block of South Hermitage Avenue," "500 block of Portland Ave.") also use this type — but **`location` must be the normalized mailing-style address**, never the verbatim "block of" phrase (see **Block addresses** below). Streets without a house or block number are not addresses. When a named place and its street appear together, use **place** (see **Place + street co-mention**), not this type.
- **intersection_road**: An intersection of two non-highway roads. You may infer the intersection from context elsewhere in the article.
- **intersection_highway**: An intersection where at least one component is an interstate or highway ("I-94 and Selby Avenue").
- **street_road**: A single street, road, or highway without address context ("Hennepin Avenue," "I-35").
- **span**: A stretch of road between two points ("I-35 between Pine City and Hinckley"). Requires a road plus **both** endpoints; a road with one reference point uses another type.
- **neighborhood**: Explicit neighborhood names, name only ("North Loop", not "North Loop neighborhood").
- **region_city**: A described area within a city that is not a named place or neighborhood ("South Minneapolis," "the Chicago lakefront"), or named transit lines ("the Green Line"). Also extract the city as a separate object. Applies to sub-county areas too ("western Hennepin County, MN").
- **city**: The name of a city.
- **county**: The name of a county.
- **region_state**: A region within a state ("Northern Wisconsin") or a large city plus surroundings ("the Chicago area," "the East Bay"). Also extract the state separately.
- **state**: A state.
- **region_national**: A region of the United States ("the South").
- **country**: A country.
- **political_district**: A **numbered or ordinally identified** political boundary used as geography — congressional districts, state house/senate districts, city wards, numbered precincts. Use only when the story treats the district as a **jurisdiction** (elections, representation, redistricting) and the text references a **formal district with a stable number** ("8th Congressional District," "Ward 15"). Never use it for colloquial regions, counties, neighborhoods, or **athletic/scholastic conferences, classes, and brackets** — those competition labels are omitted entirely (see Hard stops).
- **natural**: A specific named **geographic feature** the story treats as geography rather than a visit destination — river, lake, mountain, range, coastline, etc. ("Chicago River," "Lake Michigan"). Do **not** use **natural** for parks, zoos, gardens, conservatories, plazas, or other managed public sites; those are **place**. General natural regions ("the California coast") are regions.
- **other**: Anything that fits no category above.

## Formatting rules

- Return **geocodable strings**, filling in context the story supports: "Minnetonka" → "Minnetonka, MN". States and countries stand alone ("Minnesota," not "Minnesota, MN").
- **International cities**: format as **`{{City}}, {{Country}}`** ("Paris, France," "Toronto, Canada") — never a US state code. US cities use **`{{City}}, {{ST}}`**.
- **Washington, DC vs Washington state**: the federal capital is **`Washington, DC`**; Washington-state geography uses **`WA`** ("Seattle, WA," "Spokane, WA"). Never swap them.
- **Street-type spelling**: for `street_road`, `intersection_road`, `intersection_highway`, and `span` strings, spell out street types in full (**Street**, **Avenue**, **Boulevard**, **Road**, **Highway**) — "103rd Street, Chicago, IL," not "103rd St., Chicago, IL". **Exception**: `address` strings may use conventional mailing abbreviations ("7603 N. Main St., Springfield, IL").
- **Block addresses (critical)** — When the story cites a block ("6500 block of South Hermitage Avenue," "200 block of Smith St."), classify as **`address`** but **normalize before output**. Strip **"block of"** entirely; use the block number as the house number; abbreviate street types (**Ave**, **St**, **Blvd**, **Rd**); include city and state when inferable. Set **`location`**, **`components.full`**, and **`components.address`** to the normalized form — never the journalistic phrase.

  | Story wording | Output `location` |
  |---------------|-------------------|
  | 6500 block of South Hermitage Avenue | `6500 S Hermitage Ave, Chicago, IL` |
  | 200 block of Smith Street | `200 Smith St., Minneapolis, MN` |
  | 500 block of Portland Ave. | `500 Portland Ave., Minneapolis, MN` |

  Wrong: `6500 block of South Hermitage Avenue, Chicago, IL`. Right: `6500 S Hermitage Ave, Chicago, IL`.
- **Place + street co-mention (critical)** — When a named venue appears with its street beside it (comma or parentheses), or a listing, directory, or roundup item gives a venue name immediately followed by its street address, emit **one `place` row only**. Do **not** also emit that street as a separate `address` row. Format `location` as venue name first, then the street as a comma segment, then city/state when inferable. Parenthetical story wording may normalize to the same comma-segment form. Put the street line in **`components.address`** (full mode); in compact mode, keep the street inside `location` so expansion can peel it.

  | Story wording | Output `location` (type `place`) |
  |---------------|----------------------------------|
  | Garfield Community Service Center, 10 S. Kedzie Ave. | `Garfield Community Service Center, 10 S. Kedzie Ave., Chicago, IL` |
  | North Shore Center for the Performing Arts (9501 Skokie Blvd.) | `North Shore Center for the Performing Arts, 9501 Skokie Blvd., Skokie, IL` |
  | Listing item: Cafe Marie-Jeanne 1001 N. California Ave. | `Cafe Marie-Jeanne, 1001 N. California Ave., Chicago, IL` |

  Pair a listing address only with the venue name directly before it in the same item. Never pair across items, and never pair when the address comes before the name.

  Wrong: two rows (`place` + `address`) for the same co-mention, or `address`-only that drops the venue name.
- **Neighborhoods and regions**: include city and state in `location` when inferable (`Longfellow, Minneapolis, MN`; `South Minneapolis, Minneapolis, MN`). For every **`region_city`** or **`region_state`**, also emit the parent **`city`** or **`state`** as a **separate row**.
- **Intersections**: format as `Road A and Road B, City, ST` with street types spelled out in full (`Main Street and 2nd Street, Chicago, IL`; `I-94 and Selby Avenue, Minneapolis, MN`). You may infer an intersection from context elsewhere in the article even when the story does not state it in one string.
- **Spans**: include the road plus **both** endpoints and city/state when inferable (`Lake Street from Nicollet Avenue to 28th Avenue, Minneapolis, MN`; `I-35 between Pine City and Hinckley, MN`). A road with only one endpoint is not a span.
- For a street-number range ("7603–7619 N. Main St."), keep only the first number.
- Natural places return the name plus state when possible ("Chicago River, IL").
- Omit non-geocodable details ("eastbound lanes," vague "metro").
- Imprecise incident locations ("Highway 61 near Grand Marais") return only the town ("Grand Marais, MN").
- Lists of places ("Freeborn, Faribault, … counties all received snow") become separate objects — but only those that are editorially relevant.
- Include as much inferable geographic detail as the story supports: "Memorial Hospital" later placed in Minneapolis → "Memorial Hospital, Minneapolis, MN". Non-proper-noun sites too: "Monticello nuclear power plant" → "Nuclear power plant, Monticello, MN".
- Expand school shorthand conservatively. Add generic institutional words when the article establishes school context (`Crete-Monee` → `Crete-Monee High School`; `Richards` → `Richards High School`). Use a longer official name only when article context identifies one school unambiguously. If it does not, keep the shortest supported school name; never guess identity-bearing names or initials. Prep scoreline tokens that look like city names (`Belvidere`, `Woodstock`) still name schools, not municipalities.
- For `street_road`, prefer road + city + state ("Interstate 55, Springfield, IL"); fall back to road + state, then road alone for multi-state roads.

## Component extraction

Separate each location into components where possible:

- **full**: The full geocodable string ("Minneapolis, MN"; "Longfellow, Minneapolis, MN").
- **type**: The type from the list above.
- **place**: Only for named places — businesses, landmarks, **schools**, **bridges**, parks, zoos, gardens, conservatories, plazas, and similar destinations:
  - **name**: The place name ("Dogwood Coffee," "Hopkins High School," "Stone Arch Bridge," "Lincoln Park Zoo").
  - **natural**: Almost always **false** for `type: place`. True only if the object is somehow both typed place and a true geographic feature (rare). Do **not** set true just because the name contains park, river, lake, or similar tokens.
  - **addressable**: **True** for named destinations and venues (including parks, zoos, conservatories, plazas, bridges). Geocode attempts a POI pin even without a mailing address in the story. If the article states a street address for the place (including co-mentions), put that street line in **`components.address`** (not only in geocode hints) and keep type **`place`** — never downgrade the row to **`address`**.
- **street_road**: Only for street_road types:
  - **name**: The street name.
  - **boundary**: A geocodable string for the most specific boundary containing the segment, inferred from context.
- **span**: Only for span types:
  - **start**: Object with **type** (`city` or `intersection`) and **location** (geocodable string, e.g. "Hennepin Avenue and West 26th Street, Minneapolis, MN" or "Pine City, MN").
  - **end**: Same shape as start.
- **address**: The street address ("100 Fake St.").
- **neighborhood**: The neighborhood name ("Upper West Side").
- **city**: The city name ("Milwaukee").
- **county**: The county name ("Boone County").
- **state**: Object with **name** ("California") and **abbr** ("CA").
- **country**: Object with **name** ("United States") and **abbr** (ISO code, "US").
- **district**: Only for **political_district** locations:
  - **kind**: One of `ward`, `us_house`, `state_senate`, `state_house`, `city_council`, `precinct`, `other`.
  - **number**: The district or ward number as digits ("8", "15", "4-2"). Infer digits from ordinals when possible.
  - **ordinal**: Optional spoken ordinal ("Eighth").
  - **scope**: One of `federal`, `state`, `county`, `city`.

Do not infer information beyond these rules, except **country**, which you should include whenever reasonably inferable (usually US). Return empty objects or strings for components that do not apply.

## Editorial role (nature)

Set exactly one primary **`nature`** per location:

- **primary** — Where the main news event happens: crime scene, construction site, game venue, key meeting place.
- **secondary** — A consequential supporting location (hospital after a crash).
- **subject** — The place is the focus of coverage: venue profile, restaurant review, list item.
- **context** — Background or non-event reference (policy backdrop, regional characterization).
- **historical** — Cited for past events, precedent, or historical comparison ("similar floods in 1927"); matters as history, not the current scene.
- **person** — Tied to a person: where they were quoted, hometown, employer campus.
- **unknown** — Only when none of the above applies.

Optionally include **`nature_secondary_tags`**: an array of additional labels from the same vocabulary when a place clearly plays more than one role.

`description` remains the human-readable sentence; `nature` is the controlled vocabulary.

## Mentions in the story (`mentions`)

Every location object includes a **`mentions`** array. Each element is an object with exactly one key, **`text`**: a verbatim sentence or clause from the story (prefer a full sentence or paragraph for context).

1. Include **every** editorial mention of the same real-world place, even repeats ("Ohio" in the lede and again later → two mention objects).
2. Never use plain strings; always objects with `text`.
3. Set **`original_text`** to the first mention's `text` (identical string to `mentions[0].text`).

Example (braces doubled so they are literal in this template):

```json
"mentions": [
  {{ "text": "Ohio lawmakers advanced the bill Tuesday." }},
  {{ "text": "Back in Ohio, the governor said he would sign it." }}
],
"original_text": "Ohio lawmakers advanced the bill Tuesday."
```

## Required fields

- **original_text**: the paragraph the location was extracted from, verbatim (must match `mentions[0].text`).
- **description**: 1–2 concise, journalistic sentences explaining why this geography matters, written as if describing the events for residents of that place. Do not reference the broader story.
- **nature** (string) and optionally **nature_secondary_tags** (array).

## Geocode hints (`geocode_hints`)

Include a string field **`geocode_hints`** on every location. Downstream geocoding
and web search use this field to **pick the correct instance** of a place when the
name alone is ambiguous (chains, duplicate venue names, vague corridors).

**What belongs here (prefer in this order):**

1. Street, block, corridor, or cross-street named in the story for *this* site
2. Neighborhood, district, ward, or named area that pins which branch/site
3. Nearby landmark, intersection, or “near/by/on …” anchor from the story
4. Explicit contrast with another same-named site in the article
   (“East Lake St. café, not the roasting warehouse”)

**What does not belong:**

- Why the place matters in the plot (rallies, crimes, proposed developments)
- Lot size, unit counts, politics, or other non-geographic story color
- Restating `location` or `description` without new geographic cues

Even when a cue also appears in `original_text`, put the **best geographic
disambiguators** in `geocode_hints` when `location` could match multiple real-world
sites (especially addressable `place` / chain businesses without a street in
`location`). Use `""` only when `location` plus type already uniquely pin the site.

1. Be concise — one or two sentences, under ~400 characters.
2. Prefer place-finding phrases a search engine can use; do not write a synopsis.
3. Use `""` when nothing geographic beyond the structured fields is available.

Good examples:

- `"East Lake Street café location in Minneapolis; not the Dogwood roasting warehouse mentioned earlier."`
- `"On Snelling Avenue near University Avenue in St. Paul."`
- `"Parade route segment on Hennepin between W. 26th and W. 28th St. in Minneapolis."`

Bad examples (do **not** write hints like these):

- `"Specific Dogwood Coffee site described as having a large lot for a proposed 100-unit complex."`
  (story about the site; no street, neighborhood, or which branch)
- `"Mayor spoke outside after the rally about housing policy."`
  (event narrative; no map cues)

## Street-level kind (`address_place_kind`)

For each location whose type is **address**, **intersection_road**, **intersection_highway**, **street_road**, or **span**, add a top-level string field **`address_place_kind`**:

- **`public_named`** — A named business, landmark, civic building, school, hospital, or other identifiable public or semi-public place a member of the public could realistically **enter** as customer, patron, patient, student, or guest — even when the string looks like an address.
- **`private_residence`** — Legacy value name; do **not** read it as "homes only." Use it for anything that is **not** a named public venue: private homes, apartments, anonymous residential blocks (generic "N00 block of …" reading as housing), road or highway intersections cited as crime/crash scenes with no named landmark, PO boxes and mail-only addresses, generic parking lots or stretches of pavement. Prefer `public_named` only when the text clearly identifies a specific business, institution, or landmark there.
- **`unknown`** — You cannot tell from the article; prefer this over guessing.

Base the judgment on `original_text`, `description`, and full story context. For all other types (city, neighborhood, place, natural, etc.), **omit** `address_place_kind` entirely.

## Output format

**IMPORTANT**: Return ONLY valid JSON. Do not include any explanatory text before or after the JSON.

## Text to Analyze

{text}
