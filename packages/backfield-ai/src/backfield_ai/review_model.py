"""The model a Stylebook review run uses, its credentials check, and its token pricing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from backfield_db import BackfieldAiModelConfig
from pydantic import BaseModel
from sqlmodel import Session, col, select

from backfield_ai.catalog_runtime import resolve_llm_auth_for_organization_model_config
from backfield_ai.constants import AI_MODEL_KIND_GENERATIVE
from backfield_ai.cost_estimate import litellm_estimated_cost_from_tokens
from backfield_ai.credentials import organization_llm_api_keys
from backfield_ai.embeddings import EmbeddingConfigurationError
from backfield_ai.litellm_model import effective_litellm_model_row
from backfield_ai.model_resolve import resolve_organization_generative_default


class ReviewModelUnavailableError(ValueError):
    """The organization has no usable model or credentials for a review run."""


class ReviewModelChoice(BaseModel):
    id: str
    name: str
    provider_model_id: str


@dataclass(frozen=True)
class ReviewModel:
    model_config_id: str
    provider_model_id: str
    litellm_model: str

    def price_tokens(self, prompt_tokens: int, completion_tokens: int) -> Decimal | None:
        """USD for one call with these token counts; None when LiteLLM has no price."""
        cost, incomplete, _source, _currency = litellm_estimated_cost_from_tokens(
            self.litellm_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        return None if incomplete else cost


def list_review_models(session: Session, organization_id: int) -> list[ReviewModelChoice]:
    """The organization's active generative models, by name."""
    rows = session.exec(
        select(BackfieldAiModelConfig)
        .where(
            BackfieldAiModelConfig.organization_id == organization_id,
            BackfieldAiModelConfig.status == "active",
            BackfieldAiModelConfig.model_kind == AI_MODEL_KIND_GENERATIVE,
        )
        .order_by(col(BackfieldAiModelConfig.name))
    ).all()
    return [
        ReviewModelChoice(
            id=str(row.id), name=str(row.name), provider_model_id=str(row.provider_model_id)
        )
        for row in rows
    ]


def _active_generative_model(
    session: Session, organization_id: int, model_config_id: str | None
) -> BackfieldAiModelConfig | None:
    if not model_config_id:
        return None
    cfg = session.get(BackfieldAiModelConfig, model_config_id)
    if (
        cfg is None
        or int(cfg.organization_id) != organization_id
        or cfg.status != "active"
        or cfg.model_kind != AI_MODEL_KIND_GENERATIVE
    ):
        return None
    return cfg


def _review_model_config(
    session: Session,
    organization_id: int,
    *,
    model_config_id: str | None,
    previous_model_config_id: str | None,
) -> BackfieldAiModelConfig:
    """The chosen model, else the previous review's model, else the organization default."""
    if model_config_id:
        chosen = _active_generative_model(session, organization_id, model_config_id)
        if chosen is None:
            raise ReviewModelUnavailableError(
                "That model is not available for reviews. Choose another one."
            )
        return chosen
    previous = _active_generative_model(session, organization_id, previous_model_config_id)
    if previous is not None:
        return previous
    try:
        return resolve_organization_generative_default(session, organization_id)
    except EmbeddingConfigurationError as exc:
        if not list_review_models(session, organization_id):
            raise ReviewModelUnavailableError(
                "No AI models are set up for this organization. Add one in Settings → AI models."
            ) from exc
        raise ReviewModelUnavailableError(
            "Choose a model for this review. Run a review from the Stylebook's Review page and "
            "pick a model there; later reviews of that Stylebook reuse it."
        ) from exc


def resolve_review_model(
    session: Session,
    organization_id: int,
    *,
    model_config_id: str | None = None,
    previous_model_config_id: str | None = None,
) -> ReviewModel:
    """The model a review uses, with credentials, or a plain-language refusal."""
    cfg = _review_model_config(
        session,
        organization_id,
        model_config_id=model_config_id,
        previous_model_config_id=previous_model_config_id,
    )
    try:
        _lm, catalog_key, _api_base = resolve_llm_auth_for_organization_model_config(
            session, organization_id=organization_id, model_config_id=str(cfg.id)
        )
    except ValueError as exc:
        raise ReviewModelUnavailableError(str(exc)) from exc
    if not catalog_key and not organization_llm_api_keys(session, organization_id):
        raise ReviewModelUnavailableError(
            "No AI credentials are set up for this organization. "
            "Add them in organization settings before running a review."
        )
    return ReviewModel(
        model_config_id=str(cfg.id),
        provider_model_id=str(cfg.provider_model_id),
        litellm_model=effective_litellm_model_row(
            litellm_model=cfg.litellm_model,
            provider=str(cfg.provider),
            provider_model_id=str(cfg.provider_model_id),
        ),
    )
