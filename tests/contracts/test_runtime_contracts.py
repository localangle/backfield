"""Structural checks for runtime contracts and schema conventions."""

from __future__ import annotations

from api.routers import runs
from backfield_db import (
    AgateGraph,
    AgateProcessedItem,
    AgateRun,
    AgateTemplate,
    BackfieldProject,
    BackfieldProjectSecret,
    SubstrateArticle,
    SubstrateLocation,
)
from worker import celery_app as worker_celery
from worker.jobs import runs as run_jobs
from worker.jobs import s3 as s3_jobs
from worker.jobs import stylebook as stylebook_jobs


def test_agate_tables_use_app_prefix():
    agate_tables = {
        AgateGraph.__tablename__,
        AgateProcessedItem.__tablename__,
        AgateRun.__tablename__,
        AgateTemplate.__tablename__,
    }
    assert all(name.startswith("agate_") for name in agate_tables)


def test_backfield_project_tables_use_prefix():
    assert BackfieldProject.__tablename__ == "backfield_project"
    assert BackfieldProjectSecret.__tablename__ == "backfield_project_secret"


def test_substrate_tables_use_prefix():
    assert SubstrateArticle.__tablename__ == "substrate_article"
    assert SubstrateLocation.__tablename__ == "substrate_location"


def test_expected_indexes_exist():
    project_indexes = {index.name for index in BackfieldProject.__table__.indexes}
    run_indexes = {index.name for index in AgateRun.__table__.indexes}
    secret_indexes = {index.name for index in BackfieldProjectSecret.__table__.indexes}

    assert "ix_backfield_project_slug" in project_indexes
    assert "ix_agate_run_graph_id" in run_indexes
    assert "ix_backfield_project_secret_project_id" in secret_indexes


def test_queue_and_task_contracts_match():
    assert runs.celery_app.main == "agate_worker"
    assert worker_celery.celery_app.main == "agate_worker"
    assert run_jobs.execute_agate_run.name == "worker.tasks.execute_agate_run"
    assert s3_jobs.execute_s3_batch_setup.name == "worker.tasks.execute_s3_batch_setup"
    assert run_jobs.execute_processed_item.name == "worker.tasks.execute_processed_item"
    assert s3_jobs.finalize_s3_parent_run.name == "worker.tasks.finalize_s3_parent_run"
    assert (
        stylebook_jobs.reindex_semantic_documents.name == "worker.tasks.reindex_semantic_documents"
    )
