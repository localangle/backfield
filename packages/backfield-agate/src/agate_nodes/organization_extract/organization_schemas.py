"""Pydantic schemas for OrganizationExtract output (consolidated ``organizations`` shape)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class OrganizationMention(BaseModel):
    text: str
    quote: bool = False
    # Character offsets into the article, set when the mention came from a numbered unit.
    start_char: int | None = Field(default=None, exclude_if=lambda value: value is None)
    end_char: int | None = Field(default=None, exclude_if=lambda value: value is None)


class ExtractedOrganization(BaseModel):
    """One organization row in consolidated ``organizations`` (flat ``name`` for worker ingest)."""

    name: str
    # Other names the article itself gives for this organization (acronym, full or former name).
    also_known_as: list[str] = Field(default_factory=list)
    type: str | None = None
    organization_boundary: str | None = None
    role_in_story: str | None = None
    nature: str | None = None
    nature_secondary_tags: list[str] = Field(default_factory=list)
    mentions: list[OrganizationMention] = Field(default_factory=list)
