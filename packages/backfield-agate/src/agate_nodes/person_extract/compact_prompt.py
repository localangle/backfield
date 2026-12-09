"""Compact PersonExtract prompt instructions appended after extract.md."""

from __future__ import annotations

from agate_nodes.person_extract.compact_expand import PERSON_COMPACT_LEGEND

COMPACT_OUTPUT_INSTRUCTIONS = """\
Return ONLY compact JSON with this shape:
{"people": [
  [name, title, affiliation, pf, type_code, role_in_story, nature_code, mentions, extras?],
  ...
]}

IMPORTANT: Return each person as a JSON ARRAY using the positional schema below.
Ignore any earlier per-key object description in this prompt; emit arrays, not objects.

Rules for compact output:
- Apply all editorial inclusion, exclusion, typing, and formatting rules above —
  especially **Hard stops**.
- **Field 0 (`name`) is only for personal names.** Never emit role labels
  (`ICE agent`), agencies (`ATF`), boards (`Illinois Gaming Board`), companies or
  funds (`H&R Block`, `Engaged Capital`), schools, laws, media outlets, AI
  products (`Gemini AI`), places (`Buenos Aires`, `O'Hare Airport`),
  legislatures (`General Assembly`), or vague descriptors with no personal name
  (`18-year-old`, `the victim`, `a woman`, `unidentified man`). When unsure, omit the row.
- **Never emit the article's own writers.** A name that appears only in a byline or a credit line
  ("... contributed to this report", "... contributed reporting", "Reporting by ...") is not part of
  the story: omit it, unless the story is about that journalist or quotes them as a source.
- Each person is ONE JSON array with fields in this order:
  0. name — required string; personal name only (never a role or role-plus-agency phrase)
  1. title — role/position only; "" when none
  2. affiliation — institution name; "" when none
  3. pf — 0 or 1 for public_figure
  4. type_code — short type code (see legend); use "un" when unknown
  5. role_in_story — brief phrase
  6. nature_code — short nature code (see legend)
  7. mentions — array of [unit, quote] pairs: the unit number (see below) and quote as 0 or 1
  8. extras — optional object; omit entirely when empty (see legend)
- Do NOT emit sort_key, review fields, or nature_secondary_tags in the core array.
- Put review routing in extras.review only when review_handling is not "none".
- Put nature_secondary_tags in extras.st only when non-empty.
- Put surname_inferred_from_relative in extras.si as 1 only when true.
- Put also_known_as in extras.aka only when the article itself gives another name for the person.
- **Mentions point at numbered units; they never contain article text.** The article is
  shown as numbered units (`[12] Some sentence.`). This replaces any earlier description
  in this prompt of copying sentences or writing mention objects. Each mention is
  `[unit, quote]`, where `unit` is the number of a unit in which the person appears or is
  referred to by a pronoun. Never copy, trim, or paraphrase article text into `mentions`.
  Use only numbers
  that appear in the text. When one quote runs across neighboring units, give the range as
  `[[first, last], quote]`. The unit numbers in the example below are illustrative.
  `quote` is 1 only when the person is the speaker or source of words in the unit: a direct
  quote, indirect quote, or paraphrase attributed to them ("..., Herold said", "according
  to Herold", "He said ..." when he is the person). It is 0 when they are merely mentioned,
  including when someone else is speaking about them. Example: in `"Give me that bear
  spray," Khater said to Tanios.` Khater is 1 and Tanios is 0. In "Talley was identified,
  Herold said", Herold is 1 and Talley is 0. Do not set 1 for every unit by default; decide
  for each person and unit separately.
- Keep incomplete named references such as surnames after a fuller introduction
  ("Mayor Joe Smith" later called "Smith") as separate rows when they appear in
  the owned segment; do not invent pronouns-only people.
- If no people qualify, return {"people": []}.

""" + PERSON_COMPACT_LEGEND
