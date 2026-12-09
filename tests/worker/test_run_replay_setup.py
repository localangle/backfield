from __future__ import annotations

import json
from typing import Any

import pytest
from backfield_db import (
    AgateGraph,
    AgateProcessedItem,
    AgateRun,
    BackfieldOrganization,
    BackfieldProject,
    BackfieldWorkspace,
)
from backfield_entities.catalog.bootstrap import ensure_default_stylebook_for_organization
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine, select
from worker.jobs import runs as run_jobs


def _create_graph(session: Session) -> str:
    organization = BackfieldOrganization(name="Replay", slug="replay")
    session.add(organization)
    session.flush()
    stylebook = ensure_default_stylebook_for_organization(session, int(organization.id))
    workspace = BackfieldWorkspace(
        organization_id=int(organization.id),
        stylebook_id=int(stylebook.id),
        name="Replay",
        slug="replay",
    )
    session.add(workspace)
    session.flush()
    project = BackfieldProject(
        organization_id=int(organization.id),
        workspace_id=int(workspace.id),
        stylebook_id=int(stylebook.id),
        name="Replay",
        slug="replay",
    )
    session.add(project)
    session.flush()
    graph = AgateGraph(
        project_id=int(project.id),
        name="Replay",
        spec_json=json.dumps({"name": "replay", "nodes": [], "edges": []}),
    )
    session.add(graph)
    session.flush()
    return str(graph.id)


@pytest.fixture
def engine(tmp_path, monkeypatch) -> Engine:
    engine = create_engine(
        f"sqlite:///{tmp_path}/replay.db",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(run_jobs, "get_engine", lambda: engine)
    monkeypatch.setattr(run_jobs, "kick_webhook_dispatch", lambda _session: None)
    return engine


def _create_runs(engine: Engine, *, source_item_inputs: list[str | None]) -> tuple[str, str]:
    with Session(engine) as session:
        graph_id = _create_graph(session)
        source = AgateRun(graph_id=graph_id, status="succeeded")
        replay = AgateRun(graph_id=graph_id, status="pending")
        session.add(source)
        session.add(replay)
        session.flush()
        for index, input_json in enumerate(source_item_inputs):
            session.add(
                AgateProcessedItem(
                    run_id=source.id,
                    source_file=f"doc-{index}.json",
                    input_json=input_json,
                    status="succeeded",
                )
            )
        session.commit()
        return str(source.id), str(replay.id)


def _replay_items(engine: Engine, run_id: str) -> list[AgateProcessedItem]:
    with Session(engine) as session:
        return list(
            session.exec(
                select(AgateProcessedItem).where(AgateProcessedItem.run_id == run_id)
            ).all()
        )


def test_repeated_replay_setup_clones_source_items_once(engine, monkeypatch) -> None:
    source_id, replay_id = _create_runs(
        engine, source_item_inputs=['{"text": "a"}', '{"text": "b"}']
    )
    queued: list[tuple[str, list[int]]] = []
    monkeypatch.setattr(
        run_jobs,
        "queue_execute_processed_item_chord",
        lambda run_id, item_ids: queued.append((run_id, list(item_ids))),
    )

    run_jobs.execute_run_replay_setup(source_id, replay_id)
    run_jobs.execute_run_replay_setup(source_id, replay_id)

    assert len(_replay_items(engine, replay_id)) == 2
    assert len(queued) == 1
    with Session(engine) as session:
        replay = session.get(AgateRun, replay_id)
        assert replay is not None
        assert replay.status == "running"


def test_claim_pending_run_ignores_a_stale_pending_copy(engine) -> None:
    _source_id, replay_id = _create_runs(engine, source_item_inputs=[])
    with Session(engine) as stale_session, Session(engine) as other_worker:
        stale_run = stale_session.get(AgateRun, replay_id)
        assert stale_run is not None and stale_run.status == "pending"

        assert run_jobs.claim_pending_run(other_worker, replay_id) is not None
        assert run_jobs.claim_pending_run(stale_session, replay_id) is None


def test_replay_without_replayable_items_fails_and_emits_terminal_metric(
    engine, monkeypatch
) -> None:
    source_id, replay_id = _create_runs(engine, source_item_inputs=[None])
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(run_jobs, "emit_run_terminal", lambda **kwargs: emitted.append(kwargs))

    run_jobs.execute_run_replay_setup(source_id, replay_id)

    with Session(engine) as session:
        replay = session.get(AgateRun, replay_id)
        assert replay is not None
        assert replay.status == "failed"
        assert replay.error_message == "No replayable items found on the source run."
    assert [event["new_status"] for event in emitted] == ["failed"]
    assert emitted[0]["correlation"] == {"run_id": replay_id}
