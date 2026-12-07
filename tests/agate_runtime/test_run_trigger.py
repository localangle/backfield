"""Tests for shared run trigger helpers."""

from __future__ import annotations

import json

import pytest
from agate_runtime.run_graph_spec import parse_run_result_payload
from agate_runtime.run_trigger import (
    PUBLIC_ALIAS_PARAM,
    apply_inputs_to_spec,
    find_public_ingress_node,
    trigger_agate_run,
)
from agate_runtime.types import GraphSpec, NodeConfig
from backfield_db import AgateGraph, AgateRun
from sqlmodel import Session, SQLModel, create_engine, select


def _text_spec(*, alias: str = "article", text: str = "Hello") -> GraphSpec:
    return GraphSpec(
        name="flow",
        nodes=[
            NodeConfig(
                id="n1",
                type="TextInput",
                params={"text": text, PUBLIC_ALIAS_PARAM: alias},
            ),
            NodeConfig(id="n2", type="Output", params={}),
        ],
        edges=[],
    )


def _s3_spec(*, alias: str = "batch") -> GraphSpec:
    return GraphSpec(
        name="batch",
        nodes=[
            NodeConfig(
                id="s1",
                type="S3Input",
                params={
                    "bucket": "saved-bucket",
                    "folder_path": "saved/prefix/",
                    "max_files": 500,
                    PUBLIC_ALIAS_PARAM: alias,
                },
            ),
            NodeConfig(id="n2", type="Output", params={}),
        ],
        edges=[],
    )


def test_find_public_ingress_node_single() -> None:
    node = find_public_ingress_node(_text_spec())
    assert node.type == "TextInput"


def test_find_public_ingress_node_rejects_none() -> None:
    spec = GraphSpec(name="x", nodes=[NodeConfig(id="o", type="Output", params={})], edges=[])
    with pytest.raises(ValueError, match="exactly one"):
        find_public_ingress_node(spec)


def test_apply_inputs_to_spec_text_override() -> None:
    effective = apply_inputs_to_spec(
        _text_spec(),
        {"article": {"text": "Override body"}},
    )
    ingress = find_public_ingress_node(effective)
    assert ingress.params["text"] == "Override body"


def test_apply_inputs_to_spec_no_inputs_returns_copy() -> None:
    original = _text_spec(text="Saved")
    effective = apply_inputs_to_spec(original, None)
    assert effective.nodes[0].params["text"] == "Saved"


def test_apply_inputs_to_spec_bad_alias() -> None:
    with pytest.raises(ValueError, match="Unknown input alias"):
        apply_inputs_to_spec(_text_spec(), {"wrong": {"text": "x"}})


def test_apply_inputs_to_spec_s3_merge_and_cap() -> None:
    effective = apply_inputs_to_spec(
        _s3_spec(),
        {"batch": {"bucket": "run-bucket", "prefix": "run/prefix/", "max_files": 999_999}},
    )
    ingress = find_public_ingress_node(effective)
    assert ingress.params["bucket"] == "run-bucket"
    assert ingress.params["folder_path"] == "run/prefix/"
    assert ingress.params["max_files"] == 25_000


def test_trigger_agate_run_pins_effective_spec_and_enqueues() -> None:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    enqueued: list[tuple[str, list[object]]] = []

    def enqueue(name: str, args: list[object]) -> None:
        enqueued.append((name, args))

    with Session(engine) as session:
        graph = AgateGraph(
            id="g1",
            name="Flow",
            spec_json=_text_spec().model_dump_json(),
            project_id=1,
            public_run_enabled=True,
        )
        session.add(graph)
        session.commit()

        result = trigger_agate_run(
            session,
            graph=graph,
            inputs={"article": {"text": "From API"}},
            enqueue=enqueue,
        )
        assert result.processed_item is not None
        assert result.run.status == "running"
        item_id = int(result.processed_item.id)
        assert enqueued == [("worker.tasks.execute_processed_item", [item_id])]

        run = session.get(AgateRun, result.run.id)
        assert run is not None
        snap = json.loads(str(parse_run_result_payload(run.result_json)["graph_spec_json"]))
        text_node = next(n for n in snap["nodes"] if n["type"] == "TextInput")
        assert text_node["params"]["text"] == "From API"

        item = result.processed_item
        assert item.input_json is not None
        assert "From API" in item.input_json


def _json_multi_spec() -> GraphSpec:
    return GraphSpec(
        name="json-batch",
        nodes=[
            NodeConfig(
                id="j1",
                type="JSONInput",
                params={
                    "documents": [
                        {"text": "First body", "source_file": "a.json"},
                        {"text": "Second body", "source_file": "b.json"},
                    ]
                },
            ),
            NodeConfig(id="n2", type="Output", params={}),
        ],
        edges=[],
    )


def test_trigger_agate_run_json_input_batch_enqueues_setup() -> None:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    enqueued: list[tuple[str, list[object]]] = []

    def enqueue(name: str, args: list[object]) -> None:
        enqueued.append((name, args))

    with Session(engine) as session:
        graph = AgateGraph(
            id="g-json-batch",
            name="JSON Batch",
            spec_json=_json_multi_spec().model_dump_json(),
            project_id=1,
        )
        session.add(graph)
        session.commit()

        result = trigger_agate_run(session, graph=graph, enqueue=enqueue)
        assert result.processed_item is None
        assert result.run.status == "pending"
        assert enqueued == [
            ("worker.tasks.execute_json_input_batch_setup", [result.run.id])
        ]
        run = session.get(AgateRun, result.run.id)
        assert run is not None
        assert "graph_spec_json" in parse_run_result_payload(run.result_json)


def test_trigger_agate_run_s3_empty_prefix_raises_without_creating_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agate_runtime import run_trigger as run_trigger_mod

    def _reject(*_a: object, **_k: object) -> None:
        raise ValueError("No JSON objects found under s3://saved-bucket/saved/prefix/")

    monkeypatch.setattr(run_trigger_mod, "preflight_s3_batch_has_runnable_files", _reject)

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    enqueued: list[tuple[str, list[object]]] = []

    def enqueue(name: str, args: list[object]) -> None:
        enqueued.append((name, args))

    with Session(engine) as session:
        graph = AgateGraph(
            id="g-s3-empty",
            name="S3 Empty",
            spec_json=_s3_spec().model_dump_json(),
            project_id=1,
        )
        session.add(graph)
        session.commit()

        with pytest.raises(ValueError, match="No JSON objects found"):
            trigger_agate_run(session, graph=graph, enqueue=enqueue)

        assert enqueued == []
        existing = session.exec(select(AgateRun).where(AgateRun.graph_id == "g-s3-empty")).first()
        assert existing is None


def test_trigger_agate_run_s3_preflight_passes_and_enqueues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agate_runtime import run_trigger as run_trigger_mod

    monkeypatch.setattr(
        run_trigger_mod,
        "preflight_s3_batch_has_runnable_files",
        lambda *_a, **_k: None,
    )

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    enqueued: list[tuple[str, list[object]]] = []

    def enqueue(name: str, args: list[object]) -> None:
        enqueued.append((name, args))

    with Session(engine) as session:
        graph = AgateGraph(
            id="g-s3-ok",
            name="S3 OK",
            spec_json=_s3_spec().model_dump_json(),
            project_id=1,
        )
        session.add(graph)
        session.commit()

        result = trigger_agate_run(session, graph=graph, enqueue=enqueue)
        assert result.processed_item is None
        assert result.run.status == "pending"
        assert enqueued == [("worker.tasks.execute_s3_batch_setup", [result.run.id])]


def test_preflight_turns_s3_access_errors_into_value_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agate_runtime import run_trigger as run_trigger_mod
    from botocore.exceptions import ClientError

    def _no_such_bucket(*_a: object, **_k: object) -> None:
        raise ClientError({"Error": {"Code": "NoSuchBucket"}}, "ListObjectsV2")

    monkeypatch.setattr(run_trigger_mod, "merge_project_and_org_llm_api_keys", lambda *_a: {})
    monkeypatch.setattr(run_trigger_mod, "s3_client_from_env", lambda **_k: object())
    monkeypatch.setattr(run_trigger_mod, "ensure_s3_prefix_has_new_usable_file", _no_such_bucket)

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        with pytest.raises(ValueError, match="Could not read s3://saved-bucket.*NoSuchBucket"):
            run_trigger_mod.preflight_s3_batch_has_runnable_files(
                session, project_id=1, spec=_s3_spec()
            )
