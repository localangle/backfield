"""Cleanup check reads: the check list and cached results from the latest review."""

from __future__ import annotations

from datetime import date

from backfield_entities.cleanup.check_reads import (
    RESULTS_DEFAULT_LIMIT,
    RESULTS_MAX_LIMIT,
    CheckListOut,
    CheckResultsPage,
    QueueScope,
    UnknownCheckError,
    build_run_scope,
    get_check_results,
    list_checks,
    require_check,
)
from backfield_entities.cleanup.cursor import InvalidCursorError
from backfield_entities.cleanup.export import ExportFilters
from backfield_entities.quality.checks import CleanupCheckDef
from fastapi import Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlmodel import Session

from core_api.deps import get_session
from core_api.routers.public.cleanup.deps import (
    CleanupContext,
    get_cleanup_context,
    require_cleanup_read,
    require_queue_scope_allowed,
)
from core_api.routers.public.errors import public_error_response

CHECK_RUNS_GONE = (
    "Checks no longer run one at a time. Start a review with POST .../cleanup/review-runs; "
    "it runs every check for the whole Stylebook."
)


class CheckScopeParams:
    """Which results a request sees: one project's (the default) or the whole Stylebook's."""

    def __init__(
        self,
        scope: QueueScope = Query(
            default="project",
            description=(
                "`project` shows results with a record linked from the key's project. "
                "`stylebook` shows every result and needs a service key."
            ),
        ),
    ) -> None:
        self.scope = scope


def _project_filter(context: CleanupContext, params: CheckScopeParams) -> int | None:
    return int(context.project.id) if params.scope == "project" else None


def _check_or_404(check_id: str) -> CleanupCheckDef:
    try:
        return require_check(check_id)
    except UnknownCheckError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


def get_cleanup_checks(
    auth: dict = Depends(require_cleanup_read),
    context: CleanupContext = Depends(get_cleanup_context),
    session: Session = Depends(get_session),
    params: CheckScopeParams = Depends(),
) -> CheckListOut:
    """Every check with its algorithm version, latest status and open count."""
    require_queue_scope_allowed(auth, params.scope)
    return list_checks(
        session,
        stylebook_id=context.stylebook_id,
        organization_id=int(context.project.organization_id),
        queue_scope=params.scope,
        project_id=_project_filter(context, params),
    )


def get_cleanup_check_results(
    check_id: str,
    auth: dict = Depends(require_cleanup_read),
    context: CleanupContext = Depends(get_cleanup_context),
    session: Session = Depends(get_session),
    params: CheckScopeParams = Depends(),
    cursor: str | None = Query(default=None, description="`next_cursor` from the previous page."),
    limit: int = Query(default=RESULTS_DEFAULT_LIMIT, ge=1, le=RESULTS_MAX_LIMIT),
    q: str | None = Query(default=None, description="Filter results by label text."),
    mentioned_from: date | None = Query(default=None),
    mentioned_to: date | None = Query(default=None),
) -> CheckResultsPage:
    """Open results from the latest review, each with its recommendation and staleness flag."""
    require_queue_scope_allowed(auth, params.scope)
    check = _check_or_404(check_id)
    try:
        return get_check_results(
            session,
            check,
            scope=build_run_scope(
                check_id=check.id,
                stylebook_id=context.stylebook_id,
                organization_id=int(context.project.organization_id),
            ),
            queue_scope=params.scope,
            project_id=_project_filter(context, params),
            filters=ExportFilters(mentioned_from=mentioned_from, mentioned_to=mentioned_to),
            query=q,
            cursor=cursor,
            limit=limit,
        )
    except InvalidCursorError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


def check_runs_gone(check_id: str, request: Request) -> JSONResponse:
    """Per-check runs were replaced by review runs."""
    return public_error_response(
        request,
        status_code=status.HTTP_410_GONE,
        code="check_runs_replaced",
        message=CHECK_RUNS_GONE,
    )
