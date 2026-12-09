"""Compact OrganizationExtract prompt instructions appended after extract.md."""

from __future__ import annotations

from agate_nodes.organization_extract.compact_expand import ORG_COMPACT_LEGEND

COMPACT_OUTPUT_INSTRUCTIONS = (
    """\
Return ONLY compact JSON with this shape:
{"organizations": [[name, type_code, role_in_story, nature_code, mentions, extras?], ...]}

IMPORTANT: Return each organization as a JSON ARRAY using the positional schema below.
Ignore any earlier per-key object description in this prompt; emit arrays, not objects.

Rules for compact output:
- Apply all editorial inclusion, exclusion, typing, and formatting rules above —
  especially **Hard stops**.
- **Field 0 (`name`) is only for named institutions.** Never emit people
  (`Ayo Dosunmu`), bands (`Pearl Jam`), bare brands (`Budweiser`), laws or funds
  (`Affordable Care Act`), events (`Grammy Awards`), creative works, places or
  landmarks (`Grant Park`), broad descriptors (`Arizona families`), generic public-service
  groups (`Illinois police departments`, `Illinois DMVs`), or geography-qualified laws
  (`Illinois state law`). When unsure, omit the row.
- For school and team names, add generic institutional words supported by prep context
  (`Richards` → `Richards High School`). Use a longer official identity only when
  article context identifies exactly one school. Never invent names, initials,
  directional qualifiers, campuses, or numbers; when uncertain, use the
  shortest supported school name.
- Each organization is ONE JSON array with fields in this order:
  0. name — required string; institution or group name only (never an individual person's name).
     In prep scorelines, never a bare token—expand conservatively per the rules above.
  1. type_code — short type code (see legend); use "oth" for other only when a named institution
     clearly fits no listed type; omit the row instead of using "oth" for laws, places, or topics
  2. role_in_story — brief phrase
  3. nature_code — short nature code (see legend)
  4. mentions — array of [unit, quote] pairs: the unit number (see below) and quote as 0 or 1
  5. extras — optional object; omit entirely when empty (see legend)
- Do NOT emit nature_secondary_tags or organization_boundary in the core array.
- Put organization_boundary in extras.b only for borderline cousin mentions.
- Put nature_secondary_tags in extras.st only when non-empty.
- Put also_known_as in extras.aka only when the article itself gives the organization
  another name.
- **Mentions point at numbered units; they never contain article text.** The article is
  shown as numbered units (`[12] Some sentence.`). This replaces any earlier description
  in this prompt of copying sentences or writing mention objects. Each mention is
  `[unit, quote]`, where `unit` is the number of a unit in which the organization appears.
  Never copy, trim, or paraphrase article text into `mentions`. Use only numbers that appear
  in the text. When
  one quote runs across neighboring units, give the range as `[[first, last], quote]`.
  The unit numbers in the example below are illustrative. `quote` is 1 only for a direct quotation.
- If no organizations qualify, return {"organizations": []}.

"""
    + ORG_COMPACT_LEGEND
)
