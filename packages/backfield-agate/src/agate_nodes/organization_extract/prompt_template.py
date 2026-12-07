"""OrganizationExtract prompt source resolution and placeholder substitution."""

from __future__ import annotations

from agate_nodes.organization_extract.legacy_prompts import LEGACY_ORGANIZATION_PROMPT_FINGERPRINTS
from agate_nodes.place_extract.prompt_template import (
    resolve_place_extract_prompt,
    substitute_prompt_placeholders,
)


def resolve_organization_extract_prompt(*, bundled: str, custom: str | None) -> str:
    """Use the bundled prompt unless the saved one is a real customization."""
    return resolve_place_extract_prompt(
        bundled=bundled,
        custom=custom,
        legacy_fingerprints=LEGACY_ORGANIZATION_PROMPT_FINGERPRINTS,
    )


__all__ = ["resolve_organization_extract_prompt", "substitute_prompt_placeholders"]
