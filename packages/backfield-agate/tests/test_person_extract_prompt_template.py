"""Tests for PersonExtract prompt resolution."""

from __future__ import annotations

from pathlib import Path

import agate_nodes.person_extract as package
from agate_nodes.person_extract.legacy_prompts import LEGACY_PERSON_PROMPT_FINGERPRINTS
from agate_nodes.person_extract.prompt_template import resolve_person_extract_prompt
from agate_nodes.place_extract.prompt_template import (
    prompt_fingerprint,
    resolve_place_extract_prompt,
)


def test_resolve_person_extract_prompt_prefers_bundled_when_snapshot_matches() -> None:
    bundled = "Extract people.\n\nReturn {{ \"people\": [] }}.\n\n{text}"
    custom = 'Extract people.\n\nReturn { "people": [] }.\n\n{text}'
    assert resolve_person_extract_prompt(bundled=bundled, custom=custom) == bundled


def test_resolve_person_extract_prompt_keeps_real_custom_prompt() -> None:
    bundled = "Extract people from {text}"
    custom = "Only extract elected officials from {text}"
    assert resolve_person_extract_prompt(bundled=bundled, custom=custom) == custom


def test_resolve_person_extract_prompt_uses_bundled_when_custom_empty() -> None:
    bundled = "Extract people from {text}"
    assert resolve_person_extract_prompt(bundled=bundled, custom="") == bundled


def test_resolve_person_extract_prompt_replaces_an_earlier_bundled_version() -> None:
    from agate_nodes.person_extract.legacy_prompts import LEGACY_PERSON_PROMPT_FINGERPRINTS
    from agate_nodes.place_extract.prompt_template import prompt_fingerprint

    earlier = "Extract people the old way from {text}"
    bundled = "Extract people from {text}"
    legacy = {prompt_fingerprint(earlier)}
    assert (
        resolve_place_extract_prompt(bundled=bundled, custom=earlier, legacy_fingerprints=legacy)
        == bundled
    )
    assert all(len(fingerprint) == 64 for fingerprint in LEGACY_PERSON_PROMPT_FINGERPRINTS)


def test_current_bundled_person_prompt_is_not_listed_as_legacy() -> None:
    from pathlib import Path

    import agate_nodes.person_extract as package
    from agate_nodes.person_extract.legacy_prompts import LEGACY_PERSON_PROMPT_FINGERPRINTS
    from agate_nodes.place_extract.prompt_template import prompt_fingerprint

    bundled = (Path(package.__file__).parent / "prompts" / "extract.md").read_text()
    assert prompt_fingerprint(bundled) not in LEGACY_PERSON_PROMPT_FINGERPRINTS


def test_person_prompt_asks_for_article_stated_other_names() -> None:
    bundled = (Path(package.__file__).parent / "prompts" / "extract.md").read_text()
    assert "### also_known_as" in bundled
    assert "Never add names from general knowledge" in bundled
    assert prompt_fingerprint(bundled) not in LEGACY_PERSON_PROMPT_FINGERPRINTS
