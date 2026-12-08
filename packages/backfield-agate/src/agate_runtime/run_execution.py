"""Typed run-execution context for worker tasks (replaces BACKFIELD_* env injection)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class RunExecutionContext:
    """Identity and flags for the currently executing Agate run / processed item."""

    project_id: int
    organization_id: int
    graph_id: str
    run_id: str
    replace_article_geography: bool = False
    processed_item_id: int | None = None
    project_system_prompt: str | None = None


_current: ContextVar[RunExecutionContext | None] = ContextVar(
    "backfield_run_execution", default=None
)


@contextmanager
def run_execution_context(
    *,
    project_id: int,
    organization_id: int,
    graph_id: str,
    run_id: str,
    replace_article_geography: bool = False,
    processed_item_id: int | None = None,
    project_system_prompt: str | None = None,
) -> Iterator[RunExecutionContext]:
    """Bind run identity for the current task (and nested async work in this context)."""
    ctx = RunExecutionContext(
        project_id=int(project_id),
        organization_id=int(organization_id),
        graph_id=str(graph_id),
        run_id=str(run_id),
        replace_article_geography=bool(replace_article_geography),
        processed_item_id=int(processed_item_id) if processed_item_id is not None else None,
        project_system_prompt=(project_system_prompt or None),
    )
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)


def current_run_execution() -> RunExecutionContext | None:
    return _current.get()


def current_project_id() -> int | None:
    ctx = current_run_execution()
    if ctx is not None:
        return ctx.project_id
    raw = os.getenv("BACKFIELD_PROJECT_ID", "").strip()
    if raw.isdigit():
        return int(raw)
    return None


def current_organization_id() -> int | None:
    ctx = current_run_execution()
    if ctx is not None:
        return ctx.organization_id
    raw = os.getenv("BACKFIELD_ORGANIZATION_ID", "").strip()
    if raw.isdigit():
        return int(raw)
    return None


def current_graph_id() -> str | None:
    ctx = current_run_execution()
    if ctx is not None:
        return ctx.graph_id
    raw = os.getenv("BACKFIELD_GRAPH_ID", "").strip()
    return raw or None


def current_run_id() -> str | None:
    ctx = current_run_execution()
    if ctx is not None:
        return ctx.run_id
    raw = os.getenv("BACKFIELD_RUN_ID", "").strip()
    return raw or None


def current_processed_item_id() -> int | None:
    ctx = current_run_execution()
    if ctx is not None:
        return ctx.processed_item_id
    raw = os.getenv("BACKFIELD_PROCESSED_ITEM_ID", "").strip()
    if raw.isdigit():
        return int(raw)
    return None


def current_replace_article_geography() -> bool:
    ctx = current_run_execution()
    if ctx is not None:
        return ctx.replace_article_geography
    return os.getenv("BACKFIELD_REPLACE_ARTICLE_GEOGRAPHY", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def current_project_system_prompt() -> str | None:
    ctx = current_run_execution()
    if ctx is not None and ctx.project_system_prompt:
        return ctx.project_system_prompt
    raw = os.getenv("BACKFIELD_PROJECT_SYSTEM_PROMPT", "").strip()
    return raw or None
