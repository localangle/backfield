"""Fixtures shared by the worker tests."""

from __future__ import annotations

from typing import Any

import pytest
from backfield_db import (
    AgateGraph,
    BackfieldOrganization,
    BackfieldProject,
    BackfieldWorkspace,
)
from backfield_entities.catalog.bootstrap import ensure_default_stylebook_for_organization
from backfield_entities.ingest.db_output_settings import DbOutputCanonicalSettings
from sqlmodel import Session, SQLModel, create_engine
from worker import celery_app as worker_celery
from worker.jobs import runs as run_jobs
from worker.jobs import s3 as s3_jobs
from worker.jobs import stylebook as stylebook_jobs
from worker.jobs import webhooks as webhook_jobs

from tests.worker.s3_batch_helpers import spec_with_s3

# Production falls back to project generative.default when the DBOutput node leaves
# adjudication unset. Worker unit tests rarely seed that role, so inject a pin.
_TEST_ADJUDICATION_MODEL = "test-adjudication-model"


@pytest.fixture(autouse=True)
def _default_adjudication_model_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    original = DbOutputCanonicalSettings.from_node_params

    def _wrapped(raw: dict[str, Any] | None = None) -> DbOutputCanonicalSettings:
        settings = original(raw)
        if (settings.adjudication_model or "").strip():
            return settings
        if (settings.adjudication_ai_model_config_id or "").strip():
            return settings
        return settings.model_copy(update={"adjudication_model": _TEST_ADJUDICATION_MODEL})

    monkeypatch.setattr(
        DbOutputCanonicalSettings,
        "from_node_params",
        staticmethod(_wrapped),
    )


@pytest.fixture
def batch_engine(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path}/s3batch.db"
    monkeypatch.setenv("BACKFIELD_DATABASE_URL", url)
    import backfield_db.session as db_session

    db_session._engine = None

    engine = create_engine(url, connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    for job_module in (run_jobs, s3_jobs, stylebook_jobs, webhook_jobs):
        monkeypatch.setattr(job_module, "get_engine", lambda: engine)

    worker_celery.celery_app.conf.task_always_eager = True
    worker_celery.celery_app.conf.task_eager_propagates = True

    with Session(engine) as session:
        org = BackfieldOrganization(name="O", slug="o-s3")
        session.add(org)
        session.commit()
        session.refresh(org)
        oid = int(org.id)  # type: ignore[arg-type]
        stylebook = ensure_default_stylebook_for_organization(session, oid)
        workspace = BackfieldWorkspace(
            organization_id=oid,
            stylebook_id=int(stylebook.id),
            name="Workspace",
            slug="s3-worker",
        )
        session.add(workspace)
        session.flush()
        proj = BackfieldProject(
            organization_id=oid,
            workspace_id=int(workspace.id),
            stylebook_id=int(stylebook.id),
            name="P",
            slug="p-s3",
        )
        session.add(proj)
        session.commit()
        session.refresh(proj)
        pid = int(proj.id)  # type: ignore[arg-type]
        graph = AgateGraph(name="G", spec_json=spec_with_s3(), project_id=pid)
        session.add(graph)
        session.commit()
        session.refresh(graph)
        gid = graph.id

    yield engine, gid

    worker_celery.celery_app.conf.task_always_eager = False
    worker_celery.celery_app.conf.task_eager_propagates = False
    db_session._engine = None
