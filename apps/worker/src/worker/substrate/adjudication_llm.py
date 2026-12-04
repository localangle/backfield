"""Resolve DBOutput adjudication / connection models (node pin or generative.default)."""

from __future__ import annotations

from backfield_ai.embeddings import EmbeddingConfigurationError
from backfield_ai.model_resolve import resolve_generative_default_provider_model
from backfield_entities.ingest.db_output_settings import (
    DbOutputCanonicalSettings,
    resolved_connections_llm,
)
from sqlmodel import Session


def resolve_adjudication_llm(
    session: Session,
    *,
    project_id: int,
    settings: DbOutputCanonicalSettings,
) -> tuple[str, str | None]:
    """Return ``(provider_model_id, model_config_id)`` for AI-assisted adjudication.

    Prefers the DBOutput node pin; otherwise uses the project generative default.
    """
    model = (settings.adjudication_model or "").strip()
    config_id = (settings.adjudication_ai_model_config_id or "").strip() or None
    if model or config_id:
        return model, config_id
    try:
        return resolve_generative_default_provider_model(session, project_id)
    except EmbeddingConfigurationError as exc:
        raise ValueError(str(exc)) from exc


def resolve_connections_llm_for_project(
    session: Session,
    *,
    project_id: int,
    settings: DbOutputCanonicalSettings,
) -> tuple[str, str | None]:
    """Return connection model via adjudication fields, else generative.default."""
    model, config_id = resolved_connections_llm(settings)
    if (model or "").strip() or config_id:
        return (model or "").strip(), config_id
    return resolve_adjudication_llm(session, project_id=project_id, settings=settings)
