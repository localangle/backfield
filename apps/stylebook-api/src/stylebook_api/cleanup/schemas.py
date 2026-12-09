"""Request and response models for Stylebook cleanup routes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from backfield_entities.cleanup.check_reads import (
    ResultReview,
)
from backfield_entities.review.recommendation import TierCounts
from pydantic import BaseModel, Field

from stylebook_api.routers.stylebook_canonicals import CanonicalLocationResponse
from stylebook_api.routers.stylebook_organization_canonicals import CanonicalOrganizationResponse
from stylebook_api.routers.stylebook_person_canonicals import CanonicalPersonResponse


class CleanupCheckOut(BaseModel):
    id: str
    title: str
    description: str
    entity_type: str
    kind: Literal["cluster", "list"]
    count: int = 0
    changed_count: int = 0
    tiers: TierCounts = Field(default_factory=TierCounts)
    status: str = "never_run"
    run_id: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    ran_at: datetime | None = None
    error_message: str | None = None


class CleanupChecksResponse(BaseModel):
    checks: list[CleanupCheckOut]
    total_open: int = 0


class DuplicateLocationClusterOut(BaseModel):
    cluster_id: str
    label: str
    canonicals: list[CanonicalLocationResponse]


class DuplicatePersonClusterOut(BaseModel):
    cluster_id: str
    label: str
    canonicals: list[CanonicalPersonResponse]


class DuplicateOrganizationClusterOut(BaseModel):
    cluster_id: str
    label: str
    canonicals: list[CanonicalOrganizationResponse]


class CleanupLocationIssueOut(CanonicalLocationResponse):
    geography_issue: Literal["missing_geometry", "distant_linked_places"]
    distant_linked_count: int = 0


class PaginatedDuplicateClustersResponse(BaseModel):
    clusters: list[
        DuplicateLocationClusterOut | DuplicatePersonClusterOut | DuplicateOrganizationClusterOut
    ]
    total: int
    page: int
    per_page: int
    has_next: bool
    has_prev: bool
    reviews: dict[str, ResultReview] = Field(default_factory=dict)


class PaginatedCleanupLocationsResponse(BaseModel):
    canonicals: list[CleanupLocationIssueOut]
    total: int
    page: int
    per_page: int
    has_next: bool
    has_prev: bool
    reviews: dict[str, ResultReview] = Field(default_factory=dict)


class CleanupPersonMismatchIssueOut(CanonicalPersonResponse):
    mismatched_linked_count: int = 0
    mismatched_examples: list[str] = Field(default_factory=list)


class CleanupOrganizationMismatchIssueOut(CanonicalOrganizationResponse):
    mismatched_linked_count: int = 0
    mismatched_examples: list[str] = Field(default_factory=list)


class CleanupQuestionableOrganizationIssueOut(CanonicalOrganizationResponse):
    prefilter_score: int = 0
    prefilter_signals: list[str] = Field(default_factory=list)
    llm_decision: str = "flag"
    category: str = "other_non_organization"
    confidence: str = "medium"
    explanation: str = ""
    suggested_entity_type: str = "unknown"
    sample_mentions: list[str] = Field(default_factory=list)


class CleanupQuestionablePersonIssueOut(CanonicalPersonResponse):
    prefilter_score: int = 0
    prefilter_signals: list[str] = Field(default_factory=list)
    category: str = "organization_like"
    confidence: str = "medium"
    explanation: str = ""
    suggested_entity_type: str = "unknown"
    matching_organization_type: str | None = None
    sample_mentions: list[str] = Field(default_factory=list)


class CleanupLocationMismatchIssueOut(CanonicalLocationResponse):
    mismatched_linked_count: int = 0
    mismatched_examples: list[str] = Field(default_factory=list)


class PaginatedCleanupPersonMismatchResponse(BaseModel):
    canonicals: list[CleanupPersonMismatchIssueOut]
    total: int
    page: int
    per_page: int
    has_next: bool
    has_prev: bool
    reviews: dict[str, ResultReview] = Field(default_factory=dict)


class PaginatedCleanupOrganizationMismatchResponse(BaseModel):
    canonicals: list[CleanupOrganizationMismatchIssueOut]
    total: int
    page: int
    per_page: int
    has_next: bool
    has_prev: bool
    reviews: dict[str, ResultReview] = Field(default_factory=dict)


class PaginatedCleanupQuestionableOrganizationsResponse(BaseModel):
    canonicals: list[CleanupQuestionableOrganizationIssueOut]
    total: int
    page: int
    per_page: int
    has_next: bool
    has_prev: bool
    reviews: dict[str, ResultReview] = Field(default_factory=dict)


class PaginatedCleanupQuestionablePeopleResponse(BaseModel):
    canonicals: list[CleanupQuestionablePersonIssueOut]
    total: int
    page: int
    per_page: int
    has_next: bool
    has_prev: bool
    reviews: dict[str, ResultReview] = Field(default_factory=dict)


class PaginatedCleanupLocationMismatchResponse(BaseModel):
    canonicals: list[CleanupLocationMismatchIssueOut]
    total: int
    page: int
    per_page: int
    has_next: bool
    has_prev: bool
    reviews: dict[str, ResultReview] = Field(default_factory=dict)


class MergeCleanupCanonicalBody(BaseModel):
    target_canonical_id: str = Field(min_length=1)


class MergeCleanupCanonicalResponse(BaseModel):
    source_id: str
    target_id: str
    relinked_substrate_count: int
    source_deleted: bool


class DeleteCleanupCanonicalResponse(BaseModel):
    id: str
    message: str


class CreateCleanupDismissalBody(BaseModel):
    check_id: str = Field(min_length=1)
    member_ids: list[str] = Field(default_factory=list)
    canonical_id: str | None = None


class CleanupDismissalResponse(BaseModel):
    check_id: str
    dismissed_pair_count: int = 0
    dismissed_canonical_id: str | None = None
    message: str
