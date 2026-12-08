"""The model a Stylebook review run uses, its credentials check, and its token pricing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlmodel import Session

from backfield_ai.catalog_runtime import resolve_llm_auth_for_organization_model_config
from backfield_ai.cost_estimate import litellm_estimated_cost_from_tokens
from backfield_ai.credentials import organization_llm_api_keys
from backfield_ai.embeddings import EmbeddingConfigurationError
from backfield_ai.litellm_model import effective_litellm_model_row
from backfield_ai.model_resolve import resolve_organization_generative_default


class ReviewModelUnavailableError(ValueError):
    """The organization has no usable model or credentials for a review run."""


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


def resolve_review_model(session: Session, organization_id: int) -> ReviewModel:
    """Organization generative default with credentials, or a plain-language refusal."""
    try:
        cfg = resolve_organization_generative_default(session, organization_id)
    except EmbeddingConfigurationError as exc:
        raise ReviewModelUnavailableError(str(exc)) from exc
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
