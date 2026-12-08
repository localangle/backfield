"""Tests for PlaceExtract prompt resolution against earlier bundled versions."""

from __future__ import annotations

from pathlib import Path

import agate_nodes.place_extract as package
from agate_nodes.place_extract.legacy_prompts import LEGACY_PLACE_PROMPT_FINGERPRINTS
from agate_nodes.place_extract.prompt_template import prompt_fingerprint


def test_current_bundled_place_prompt_is_not_listed_as_legacy() -> None:
    bundled = (Path(package.__file__).parent / "prompts" / "extract.md").read_text()
    assert prompt_fingerprint(bundled) not in LEGACY_PLACE_PROMPT_FINGERPRINTS
    assert all(len(fingerprint) == 64 for fingerprint in LEGACY_PLACE_PROMPT_FINGERPRINTS)
