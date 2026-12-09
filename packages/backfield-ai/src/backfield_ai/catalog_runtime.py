"""Runtime auth + LiteLLM route resolution for catalog-backed models (worker execution)."""

from __future__ import annotations

from backfield_db import (
    BackfieldAiModelConfig,
    BackfieldAiProjectModelOverride,
    BackfieldOrganizationIntegrationSecret,
    BackfieldProject,
)
from backfield_db.crypto import decrypt_secret
from sqlmodel import Session, select

from backfield_ai.litellm_model import effective_litellm_model_row


def resolve_llm_auth_for_model_config(
    session: Session,
    *,
    project_id: int,
    model_config_id: str | None,
    fallback_litellm_model: str,
) -> tuple[str, str | None, str | None]:
    """Return ``(litellm_model, api_key_or_none, api_base_or_none)``.

    When ``api_key_or_none`` is set, callers must use it (and optional ``api_base``) instead of
    organization default keys. When unset, keep existing provider-based key selection from env.
    """
    mc = (model_config_id or "").strip() or None
    fb = fallback_litellm_model.strip()
    if not mc:
        return fb, None, None

    proj = session.get(BackfieldProject, project_id)
    if proj is None:
        return fb, None, None

    org_id = int(proj.organization_id)
    cfg = session.get(BackfieldAiModelConfig, mc)
    if cfg is None or int(cfg.organization_id) != org_id:
        return fb, None, None

    sid: int | None = cfg.integration_secret_id
    ovr = session.exec(
        select(BackfieldAiProjectModelOverride).where(
            BackfieldAiProjectModelOverride.project_id == project_id,
            BackfieldAiProjectModelOverride.model_config_id == mc,
        )
    ).first()
    if ovr is not None and ovr.integration_secret_id is not None:
        sid = int(ovr.integration_secret_id)
    return _auth_from_secret(session, cfg=cfg, organization_id=org_id, secret_id=sid)


def resolve_llm_auth_for_organization_model_config(
    session: Session,
    *,
    organization_id: int,
    model_config_id: str,
) -> tuple[str, str | None, str | None]:
    """Organization-level variant for Stylebook work that has no project (no overrides apply)."""
    cfg = session.get(BackfieldAiModelConfig, model_config_id)
    if cfg is None or int(cfg.organization_id) != int(organization_id):
        raise ValueError("Selected AI model is missing or belongs to another organization.")
    return _auth_from_secret(
        session,
        cfg=cfg,
        organization_id=int(organization_id),
        secret_id=cfg.integration_secret_id,
    )


def _auth_from_secret(
    session: Session,
    *,
    cfg: BackfieldAiModelConfig,
    organization_id: int,
    secret_id: int | None,
) -> tuple[str, str | None, str | None]:
    lm = effective_litellm_model_row(
        litellm_model=cfg.litellm_model,
        provider=str(cfg.provider),
        provider_model_id=str(cfg.provider_model_id),
    )
    if secret_id is None:
        return lm, None, None

    cred = session.get(BackfieldOrganizationIntegrationSecret, int(secret_id))
    if cred is None or int(cred.organization_id) != organization_id:
        raise ValueError(
            "API credential for this model is missing or belongs to another organization.",
        )
    try:
        plain = decrypt_secret(cred.value_encrypted)
    except Exception as exc:
        raise ValueError("Could not decrypt stored API credential for this model.") from exc
    if not plain.strip():
        raise ValueError("Stored API credential for this model is empty.")
    api_base = (cred.api_base or "").strip() or None
    return lm, plain.strip(), api_base
