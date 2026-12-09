"""Tests for OrganizationExtract prompt resolution."""

from __future__ import annotations

from pathlib import Path

import agate_nodes.organization_extract as package
from agate_nodes.organization_extract.legacy_prompts import (
    LEGACY_ORGANIZATION_PROMPT_FINGERPRINTS,
)
from agate_nodes.organization_extract.prompt_template import (
    resolve_organization_extract_prompt,
)
from agate_nodes.place_extract.prompt_template import prompt_fingerprint


def test_resolve_organization_extract_prompt_prefers_bundled_when_snapshot_matches() -> None:
    bundled = 'Extract organizations.\n\nReturn {{ "organizations": [] }}.\n\n{text}'
    custom = 'Extract organizations.\n\nReturn { "organizations": [] }.\n\n{text}'
    assert resolve_organization_extract_prompt(bundled=bundled, custom=custom) == bundled


def test_resolve_organization_extract_prompt_keeps_real_custom_prompt() -> None:
    bundled = "Extract organizations from {text}"
    custom = "Only extract government agencies from {text}"
    assert resolve_organization_extract_prompt(bundled=bundled, custom=custom) == custom


def test_resolve_organization_extract_prompt_uses_bundled_when_custom_empty() -> None:
    bundled = "Extract organizations from {text}"
    assert resolve_organization_extract_prompt(bundled=bundled, custom="") == bundled


def test_current_bundled_organization_prompt_is_not_listed_as_legacy() -> None:
    from pathlib import Path

    import agate_nodes.organization_extract as package
    from agate_nodes.organization_extract.legacy_prompts import (
        LEGACY_ORGANIZATION_PROMPT_FINGERPRINTS,
    )
    from agate_nodes.place_extract.prompt_template import prompt_fingerprint

    bundled = (Path(package.__file__).parent / "prompts" / "extract.md").read_text()
    assert prompt_fingerprint(bundled) not in LEGACY_ORGANIZATION_PROMPT_FINGERPRINTS
    assert all(len(fingerprint) == 64 for fingerprint in LEGACY_ORGANIZATION_PROMPT_FINGERPRINTS)


def test_organization_prompt_asks_for_article_stated_other_names() -> None:
    bundled = (Path(package.__file__).parent / "prompts" / "extract.md").read_text()
    assert "also_known_as" in bundled
    assert "Never add names from general knowledge" in bundled
    assert prompt_fingerprint(bundled) not in LEGACY_ORGANIZATION_PROMPT_FINGERPRINTS
