"""Idempotent local dev seed: default workspace and General project linkage.

Invoked from entrypoint when BACKFIELD_LOCAL_BOOTSTRAP=1 (not FastAPI lifespan).
Does not create Agate graphs; flows are created in the UI or by smoke harnesses.
Does not sync provider API keys: configure AI models and integrations in Settings
(or inject keys into the worker process env for unattended CI).
"""

from __future__ import annotations

import logging

from backfield_db import (
    BackfieldOrganization,
    BackfieldProject,
    BackfieldWorkspace,
)
from backfield_db.session import get_engine
from backfield_entities.catalog.bootstrap import ensure_default_stylebook_for_organization
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

GENERAL_SLUG = "general"
DEFAULT_ORG_SLUG = "default"
DEFAULT_WORKSPACE_SLUG = "default"
DEFAULT_WORKSPACE_DISPLAY_NAME = "Default Workspace"


def _ensure_default_workspace_and_general(session: Session) -> None:
    """Idempotent: default workspace under default org; General project uses that workspace."""
    org = session.exec(
        select(BackfieldOrganization).where(BackfieldOrganization.slug == DEFAULT_ORG_SLUG)
    ).first()
    if org is None or org.id is None:
        return
    oid = int(org.id)
    default_sb = ensure_default_stylebook_for_organization(session, oid)
    sb_id = int(default_sb.id)  # type: ignore[arg-type]
    ws = session.exec(
        select(BackfieldWorkspace).where(
            BackfieldWorkspace.organization_id == oid,
            BackfieldWorkspace.slug == DEFAULT_WORKSPACE_SLUG,
        )
    ).first()
    if ws is None:
        ws = BackfieldWorkspace(
            organization_id=oid,
            stylebook_id=sb_id,
            name=DEFAULT_WORKSPACE_DISPLAY_NAME,
            slug=DEFAULT_WORKSPACE_SLUG,
        )
        session.add(ws)
        session.flush()
    else:
        if int(ws.stylebook_id) != sb_id:
            ws.stylebook_id = sb_id
            session.add(ws)

    project = session.exec(
        select(BackfieldProject).where(
            BackfieldProject.organization_id == oid,
            BackfieldProject.slug == GENERAL_SLUG,
        )
    ).first()
    if project is None or project.id is None or ws.id is None:
        return
    if project.workspace_id is None:
        project.workspace_id = int(ws.id)
        session.add(project)


def run_local_bootstrap() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    engine = get_engine()
    with Session(engine) as session:
        _ensure_default_workspace_and_general(session)
        org = session.exec(
            select(BackfieldOrganization).where(
                BackfieldOrganization.slug == DEFAULT_ORG_SLUG
            )
        ).first()
        if org is None or org.id is None:
            logger.warning("local_bootstrap: default organization is missing; skipping")
            return 0
        oid = int(org.id)
        project = session.exec(
            select(BackfieldProject).where(
                BackfieldProject.organization_id == oid,
                BackfieldProject.slug == GENERAL_SLUG,
            )
        ).first()
        if project is None or project.id is None:
            logger.warning(
                "local_bootstrap: no project with slug %r (run migrations); skipping",
                GENERAL_SLUG,
            )
            return 0
        session.commit()
        logger.info(
            "local_bootstrap: ensured default workspace and General project (id=%s)",
            int(project.id),
        )
    return 0


def main() -> int:
    return run_local_bootstrap()


if __name__ == "__main__":
    raise SystemExit(main())
