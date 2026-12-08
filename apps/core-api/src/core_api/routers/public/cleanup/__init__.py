"""Preview cleanup API (`/public/v1/projects/{project_slug}/stylebooks/{stylebook_slug}/cleanup`).

Routes here carry the `cleanup-preview` tag, so they stay out of the published consumer contract
(see `routers/public/openapi.py`). See `docs/plan/stylebook-cleanup-api.md`.
"""

from __future__ import annotations

from backfield_entities.cleanup.alias_items import AliasResponse
from backfield_entities.cleanup.candidates import (
    CandidateCounts,
    CandidateEvidence,
    CandidatePage,
    CandidateTypes,
)
from backfield_entities.cleanup.check_reads import CheckListOut, CheckResultsPage
from backfield_entities.cleanup.decision_items import DecisionResponse
from backfield_entities.cleanup.dismissal_items import DismissalResponse
from backfield_entities.cleanup.dismissals_read import DismissalPage
from backfield_entities.cleanup.edit_items import EditResponse
from backfield_entities.cleanup.evidence import BatchEvidence, CanonicalEvidence, PairComparison
from backfield_entities.cleanup.export import CleanupExportPage
from backfield_entities.cleanup.integrity import IntegrityReport
from backfield_entities.cleanup.merge_items import MergeResponse
from backfield_entities.cleanup.redirects import CanonicalResolution
from backfield_entities.cleanup.removal_items import RemovalResponse
from backfield_entities.cleanup.runs import ActionOut, ActionPage, RunOut, RunPage
from backfield_entities.review.estimate import ReviewEstimate
from backfield_entities.review.runs import ReviewRunOut
from backfield_entities.review.write_back import RecommendationWriteResponse
from fastapi import APIRouter

from core_api.routers.public.cleanup.aliases import post_cleanup_aliases
from core_api.routers.public.cleanup.candidates import (
    get_cleanup_candidate_count,
    get_cleanup_candidate_evidence,
    get_cleanup_candidate_types,
    get_cleanup_candidates,
)
from core_api.routers.public.cleanup.capabilities import (
    CleanupCapabilitiesOut,
    get_cleanup_capabilities,
)
from core_api.routers.public.cleanup.checks import (
    check_runs_gone,
    get_cleanup_check_results,
    get_cleanup_checks,
)
from core_api.routers.public.cleanup.contract import get_cleanup_openapi
from core_api.routers.public.cleanup.decisions import post_cleanup_decisions
from core_api.routers.public.cleanup.deletions import post_cleanup_deletions
from core_api.routers.public.cleanup.dismissals import (
    get_cleanup_dismissals,
    get_cleanup_integrity,
    post_cleanup_dismissals,
)
from core_api.routers.public.cleanup.edits import post_cleanup_edits
from core_api.routers.public.cleanup.evidence import (
    get_cleanup_compare,
    get_cleanup_evidence,
    post_cleanup_evidence,
)
from core_api.routers.public.cleanup.export import get_cleanup_export
from core_api.routers.public.cleanup.merges import post_cleanup_merges
from core_api.routers.public.cleanup.resolution import get_cleanup_resolution
from core_api.routers.public.cleanup.retirements import post_cleanup_retirements
from core_api.routers.public.cleanup.review import (
    get_cleanup_latest_review_run,
    get_cleanup_review_estimate,
    post_cleanup_recommendations,
    post_cleanup_review_run,
)
from core_api.routers.public.cleanup.runs import (
    get_cleanup_action,
    get_cleanup_run,
    get_cleanup_run_actions,
    get_cleanup_runs,
    post_cleanup_run,
    post_cleanup_run_close,
)
from core_api.routers.public.openapi import CLEANUP_PREVIEW_TAG

router = APIRouter(
    prefix="/projects/{project_slug}/stylebooks/{stylebook_slug}/cleanup",
    tags=[CLEANUP_PREVIEW_TAG],
)

router.get("/capabilities", response_model=CleanupCapabilitiesOut)(get_cleanup_capabilities)
router.get("/openapi.json", include_in_schema=False)(get_cleanup_openapi)

# Fixed-prefix routes come before the `/{entity}/...` routes so they are never read as an entity.
router.get("/checks", response_model=CheckListOut)(get_cleanup_checks)
router.get("/checks/{check_id}/results", response_model=CheckResultsPage)(get_cleanup_check_results)
router.post("/checks/{check_id}/runs", include_in_schema=False, status_code=410)(check_runs_gone)
router.get("/checks/{check_id}/runs/latest", include_in_schema=False, status_code=410)(
    check_runs_gone
)
router.get("/review-runs/estimate", response_model=ReviewEstimate)(get_cleanup_review_estimate)
router.get("/review-runs/latest", response_model=ReviewRunOut)(get_cleanup_latest_review_run)
router.post("/review-runs", response_model=ReviewRunOut)(post_cleanup_review_run)
router.post("/recommendations", response_model=RecommendationWriteResponse)(
    post_cleanup_recommendations
)
router.get("/candidates/{entity}", response_model=CandidatePage)(get_cleanup_candidates)
router.get("/candidates/{entity}/count", response_model=CandidateCounts)(
    get_cleanup_candidate_count
)
router.get("/candidates/{entity}/types", response_model=CandidateTypes)(get_cleanup_candidate_types)
router.get("/candidates/{entity}/{candidate_id}/evidence", response_model=CandidateEvidence)(
    get_cleanup_candidate_evidence
)

router.get("/dismissals", response_model=DismissalPage)(get_cleanup_dismissals)
router.post("/dismissals", response_model=DismissalResponse)(post_cleanup_dismissals)

router.post("/runs", response_model=RunOut)(post_cleanup_run)
router.get("/runs", response_model=RunPage)(get_cleanup_runs)
router.get("/runs/{run_id}", response_model=RunOut)(get_cleanup_run)
router.post("/runs/{run_id}/close", response_model=RunOut)(post_cleanup_run_close)
router.get("/runs/{run_id}/actions", response_model=ActionPage)(get_cleanup_run_actions)
router.get("/actions/{action_id}", response_model=ActionOut)(get_cleanup_action)

router.get("/{entity}/export", response_model=CleanupExportPage)(get_cleanup_export)
router.get("/{entity}/integrity", response_model=IntegrityReport)(get_cleanup_integrity)
router.get("/{entity}/{canonical_id}/evidence", response_model=CanonicalEvidence)(
    get_cleanup_evidence
)
router.post("/{entity}/evidence", response_model=BatchEvidence)(post_cleanup_evidence)
router.get("/{entity}/{canonical_id}/compare/{other_id}", response_model=PairComparison)(
    get_cleanup_compare
)
router.get("/{entity}/{canonical_id}/resolution", response_model=CanonicalResolution)(
    get_cleanup_resolution
)
router.post("/{entity}/merges", response_model=MergeResponse)(post_cleanup_merges)
router.post("/{entity}/aliases", response_model=AliasResponse)(post_cleanup_aliases)
router.post("/{entity}/edits", response_model=EditResponse)(post_cleanup_edits)
router.post("/{entity}/retirements", response_model=RemovalResponse)(post_cleanup_retirements)
router.post("/{entity}/deletions", response_model=RemovalResponse)(post_cleanup_deletions)
router.post("/candidates/{entity}/decisions", response_model=DecisionResponse)(
    post_cleanup_decisions
)
