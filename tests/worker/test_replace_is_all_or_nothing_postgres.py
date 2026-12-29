"""A replace that fails, or stops, leaves the article as it was. Also when it asks a model.

The tests go through the real persist on Postgres. Only the call to the model is replaced.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterator
from typing import Any
from uuid import uuid4

import pytest
from agate_runtime.run_execution import run_execution_context
from backfield_db import (
    AgateGraph,
    AgateRun,
    BackfieldOrganization,
    BackfieldProject,
    StylebookLocationCanonical,
    StylebookOrganizationCanonical,
    StylebookPersonCanonical,
)
from backfield_db.model_types import new_uuid, repeat_uuids
from backfield_entities.catalog.bootstrap import ensure_default_stylebook_for_organization
from backfield_entities.entities.organization.persist import (
    upsert_alias_for_canonical_text as organization_alias,
)
from backfield_entities.entities.person.persist import (
    upsert_alias_for_canonical_text as person_alias,
)
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, create_engine
from worker.nodes import db_output
from worker.substrate import persist_from_consolidated
from worker.substrate.canonical import model_answers

from tests.project_helpers import project_ownership_fields

_DATABASE_URL = os.getenv("BACKFIELD_DATABASE_URL_DIRECT", "")

pytestmark = pytest.mark.skipif(
    not _DATABASE_URL.startswith("postgresql"),
    reason="requires BACKFIELD_DATABASE_URL_DIRECT for PostgreSQL",
)

KINDS = ("location", "person", "organization", "organization_variants")
NOT_SURE = {
    "decision": "uncertain",
    "canonical_id": None,
    "confidence": 0.1,
    "same_identity": False,
    "conflicting_identity_evidence": False,
}


class _Stopped(BaseException):
    """The process ends. Nothing in the persist can catch it."""


def _place(name: str, point: tuple[float, float] | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": name,
        "location": name,
        "original_text": name,
        "type": "city",
        "role_in_story": "Setting",
        "nature": "primary",
    }
    if point is not None:
        entry["geocode"] = {
            "geocode_type": "pelias",
            "result": {
                "id": f"pelias:{name}",
                "formatted_address": name,
                "geometry": {"type": "Point", "coordinates": list(point)},
            },
        }
    return entry


def _named(name: str, **fields: Any) -> dict[str, Any]:
    return {
        "name": name,
        "role_in_story": "Quoted",
        "nature": "source",
        "mentions": [{"text": f"{name} spoke.", "quote": False}],
        **fields,
    }


class _Story:
    """Committed stories in a project of their own."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        mark = uuid4().hex[:12]
        self.run_id = f"replace-{mark}"
        self.url = f"https://example.com/{mark}"
        with Session(engine) as session:
            organization = BackfieldOrganization(name=mark, slug=f"replace-{mark}")
            session.add(organization)
            session.commit()
            organization_id = int(organization.id)  # type: ignore[arg-type]
            stylebook = ensure_default_stylebook_for_organization(session, organization_id)
            self.stylebook_id = int(stylebook.id)  # type: ignore[arg-type]
            project = BackfieldProject(
                **project_ownership_fields(session, organization_id),
                organization_id=organization_id,
                name=mark,
                slug=f"replace-{mark}",
            )
            session.add(project)
            session.commit()
            self.project_id = int(project.id)  # type: ignore[arg-type]
            session.add(
                AgateGraph(id=self.run_id, name=mark, spec_json="{}", project_id=self.project_id)
            )
            session.commit()
            session.add(AgateRun(id=self.run_id, graph_id=self.run_id, status="running"))
            session.commit()

    def persist(
        self,
        session: Session,
        *,
        policy: str = "replace",
        url: str | None = None,
        **entities: Any,
    ) -> Any:
        url = url or self.url
        if "places" in entities:
            entities["places"] = {"areas": {"cities": entities["places"]}}
        return persist_from_consolidated(
            session,
            project_id=self.project_id,
            graph_id=self.run_id,
            run_id=self.run_id,
            # Two articles with one text would be one article.
            consolidated={"text": f"The story at {url}.", "url": url, **entities},
            db_output_params={
                "reconciliation_policy": policy,
                "canonicalization_mode": "ai_assisted" if policy == "replace" else "rules",
                "auto_apply_canonicalization": policy == "replace",
                "adjudication_model": "test-model",
            },
        )

    def save(self, **kwargs: Any) -> Any:
        with Session(self.engine) as session:
            result = self.persist(session, **kwargs)
            session.commit()
            return result

    def seed_two_namesakes(self) -> None:
        """Two records with one name for each kind of entity, so that a model must choose."""
        with Session(self.engine) as session:
            for number in (1, 2):
                session.add(
                    StylebookLocationCanonical(
                        stylebook_id=self.stylebook_id,
                        label="Twinville",
                        slug=f"twinville-{number}",
                        location_type="city",
                    )
                )
                for model, alias, name in (
                    (StylebookPersonCanonical, person_alias, "Pat Twin"),
                    (StylebookOrganizationCanonical, organization_alias, "Twin Works"),
                ):
                    record = model(
                        stylebook_id=self.stylebook_id, label=name, slug=f"{name}-{number}"
                    )
                    session.add(record)
                    session.flush()
                    alias(
                        session,
                        canon_id=str(record.id),
                        alias_text=name,
                        normalized_alias=name.lower(),
                        provenance="seed",
                    )
            session.commit()

    def rows(self) -> dict[str, list[str]]:
        """Every row that a persist of this project can write, with all its columns."""
        found: dict[str, list[str]] = {}
        with self.engine.connect() as connection:
            for entity in ("location", "person", "organization"):
                for table, scope in (
                    (f"substrate_{entity}", "t.project_id = :project"),
                    (f"stylebook_{entity}_canonical", "t.stylebook_id = :stylebook"),
                    (
                        f"stylebook_{entity}_alias",
                        f"t.{entity}_canonical_id IN (SELECT id FROM "
                        f"stylebook_{entity}_canonical WHERE stylebook_id = :stylebook)",
                    ),
                    (
                        f"substrate_{entity}_mention",
                        "t.article_id IN (SELECT id FROM substrate_article "
                        "WHERE project_id = :project)",
                    ),
                    (
                        f"substrate_{entity}_mention_occurrence",
                        f"t.{entity}_mention_id IN (SELECT m.id FROM substrate_{entity}_mention m "
                        "JOIN substrate_article a ON a.id = m.article_id "
                        "WHERE a.project_id = :project)",
                    ),
                ):
                    found[table] = list(
                        connection.execute(
                            text(
                                f"SELECT to_jsonb(t)::text FROM {table} t WHERE {scope} ORDER BY 1"
                            ),
                            {"project": self.project_id, "stylebook": self.stylebook_id},
                        ).scalars()
                    )
            found["substrate_article"] = list(
                connection.execute(
                    text(
                        "SELECT to_jsonb(t)::text FROM substrate_article t "
                        "WHERE project_id = :p ORDER BY 1"
                    ),
                    {"p": self.project_id},
                ).scalars()
            )
        return found

    def live(self, entity: str = "location", *, url: str | None = None) -> list[str]:
        """The names that the article mentions."""
        with self.engine.connect() as connection:
            return list(
                connection.execute(
                    text(
                        f"SELECT t.name FROM substrate_{entity} t "
                        f"JOIN substrate_{entity}_mention m ON m.{entity}_id = t.id "
                        "JOIN substrate_article a ON a.id = m.article_id "
                        "WHERE a.project_id = :project AND a.url = :url AND NOT m.deleted "
                        "ORDER BY 1"
                    ),
                    {"project": self.project_id, "url": url or self.url},
                ).scalars()
            )


class _Model:
    """Stands in for the model. Checks at each call that no transaction is open."""

    def __init__(self, engine: Engine) -> None:
        self.persist_name = engine.url.query["application_name"]
        # Calls can run at the same time, so a check must not count another check.
        self.checks = create_engine(_DATABASE_URL)
        self.prompts: list[str] = []
        self.on_call: Callable[[], None] = lambda: None
        self.variants: list[str] = []

    def __call__(self, prompt: str, **_kwargs: Any) -> str:
        self.prompts.append(prompt)
        try:
            with self.checks.connect() as connection:
                open_transactions = connection.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND application_name = :name AND state <> 'idle'"
                    ),
                    {"name": self.persist_name},
                ).scalar_one()
        except Exception as exc:
            raise _Stopped("the check for an open transaction failed") from exc
        # Not an ``assert``: the callers of a model take an Exception for a failed call.
        if open_transactions:
            raise _Stopped("a transaction is open while the model works")
        self.on_call()
        if "variant_names" in prompt:
            return json.dumps({"variant_names": self.variants})
        return json.dumps({**NOT_SURE, "rationale": f"answer {len(self.prompts)}"})


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine(f"{_DATABASE_URL}?application_name=replace-{uuid4().hex[:8]}")
    yield engine
    engine.dispose()


@pytest.fixture
def model(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Model]:
    model = _Model(engine)
    for module in ("canonical", "entities.person", "entities.organization"):
        monkeypatch.setattr(f"worker.substrate.{module}.adjudication.call_llm", model)
    yield model
    model.checks.dispose()


@pytest.fixture
def story(engine: Engine) -> _Story:
    """A story with one of each, and a second story that shares its places."""
    story = _Story(engine)
    story.seed_two_namesakes()
    old = {
        "places": [_place("Oldtown", (-76.5, 39.2)), _place("Sharedtown", (-76.6, 39.3))],
        "people": [_named("Olive Old")],
        "organizations": [_named("Old Guild", type="nonprofit")],
    }
    story.save(policy="smart_merge", **old)
    story.save(policy="smart_merge", url=f"{story.url}/other", places=old["places"][1:])
    assert story.live() == ["Oldtown", "Sharedtown"]
    return story


def _new(kind: str | None, *, shapes: bool = True) -> dict[str, Any]:
    """The entities of the new run. ``kind`` says which question the model gets."""
    name = "Twinville" if kind == "location" else "Newtown"
    new: dict[str, Any] = {
        "places": [
            _place(name, (-76.7, 39.4) if shapes else None),
            _place("Sharedtown", (-76.6, 39.3) if shapes else None),
        ],
        "people": [_named("Pat Twin" if kind == "person" else "Nora New")],
        "organizations": [],
    }
    if kind == "organization":
        new["organizations"] = [_named("Twin Works", type="business")]
    if kind == "organization_variants":
        new["organizations"] = [_named("New Guild", type="nonprofit")]
    return new


@pytest.mark.parametrize(
    ("kind", "stop"),
    [
        (kind, stop)
        for kind in (None, *KINDS)
        for stop in ("geocoder", "during the call", "after the call")
        if not (kind is None and stop == "during the call")
    ],
)
def test_a_replace_that_fails_changes_nothing(
    story: _Story, model: _Model, monkeypatch: pytest.MonkeyPatch, kind: str | None, stop: str
) -> None:
    def end(*_args: Any, **_kwargs: Any) -> None:
        raise _Stopped(stop)

    if stop == "during the call":
        model.on_call = end
    if stop == "after the call":
        monkeypatch.setattr("worker.substrate.orchestration.assert_geography_retained", end)
    before = story.rows()
    with pytest.raises((_Stopped, RuntimeError)) as raised:
        story.save(**_new(kind, shapes=stop != "geocoder"))
    assert str(raised.value).startswith(
        "Refusing to commit a replace-persist" if stop == "geocoder" else stop
    )
    assert len(model.prompts) == (0 if kind is None else 1)
    assert story.rows() == before


@pytest.mark.parametrize("kind", [None, *KINDS])
def test_a_good_replace_replaces(story: _Story, model: _Model, kind: str | None) -> None:
    story.save(**_new(kind))
    # Nothing is asked again when the persist starts again.
    assert len(model.prompts) == (0 if kind is None else 1)
    place = "Twinville" if kind == "location" else "Newtown"
    assert story.live() == sorted([place, "Sharedtown"])
    assert story.live("person") == ["Pat Twin" if kind == "person" else "Nora New"]
    assert story.live("organization") == {
        "organization": ["Twin Works"],
        "organization_variants": ["New Guild"],
    }.get(str(kind), [])
    assert story.live(url=f"{story.url}/other") == ["Sharedtown"]
    names = "".join(story.rows()["substrate_location"])
    assert "Oldtown" not in names and "Sharedtown" in names


def test_a_replace_with_every_kind_of_question(story: _Story, model: _Model) -> None:
    new = {
        **_new("location"),
        "people": _new("person")["people"],
        "organizations": [
            *_new("organization")["organizations"],
            *_new("organization_variants")["organizations"],
        ],
    }
    story.save(**new)
    asked = {
        (name, "variant_names" in prompt)
        for prompt in model.prompts
        for name in ("Twinville", "Pat Twin", "Twin Works", "New Guild")
        if f"Substrate name: {name!r}" in prompt
    }
    assert asked == {
        ("Twinville", False),
        ("Pat Twin", False),
        ("Twin Works", False),
        ("New Guild", True),
    }
    assert len(model.prompts) == len(KINDS)
    assert story.live("organization") == ["New Guild", "Twin Works"]


def test_a_question_about_a_record_of_the_same_run_is_asked_once(
    story: _Story, model: _Model
) -> None:
    """The first organization becomes a record, and the question about the second one names it."""
    model.variants = ["Acme Widgets"]
    story.save(
        organizations=[
            _named("Acme Widgets", type="business"),
            _named("Acme Widgets", type="government"),
        ]
    )
    [question] = [p for p in model.prompts if "Candidates" in p]
    [record_id] = re.findall(r"- id=(\S+)", question)
    records = story.rows()["stylebook_organization_canonical"]
    assert record_id in {json.loads(row)["id"] for row in records}


def test_a_question_that_changed_is_asked_again(story: _Story, model: _Model) -> None:
    """While the model works, an editor renames a candidate. The old answer is not used."""

    def rename() -> None:
        model.on_call = lambda: None
        with story.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE stylebook_person_canonical SET title = 'Mayor' "
                    "WHERE stylebook_id = :id AND label = 'Pat Twin'"
                ),
                {"id": story.stylebook_id},
            )

    model.on_call = rename
    story.save(**_new("person"))
    assert ["title='Mayor'" in prompt for prompt in model.prompts] == [False, True]
    [person] = [row for row in story.rows()["substrate_person"] if "Pat Twin" in row]
    assert "answer 2" in person and "answer 1" not in person


def test_questions_that_never_stop_changing_do_not_keep_the_run_busy(
    story: _Story, model: _Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rename() -> None:
        with story.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE stylebook_person_canonical SET title = :title "
                    "WHERE stylebook_id = :id AND label = 'Pat Twin'"
                ),
                {"id": story.stylebook_id, "title": uuid4().hex},
            )

    model.on_call = rename
    monkeypatch.setattr(model_answers, "MAX_ROUNDS_OF_QUESTIONS", 3)
    story.save(**_new("person"))
    assert len(model.prompts) == 3
    assert story.live("person") == ["Pat Twin"]
    # The last question has no answer, and no older answer takes its place.
    [person] = [row for row in story.rows()["substrate_person"] if "Pat Twin" in row]
    assert '"rationale"' not in person


def test_a_retry_after_a_deadlock_does_not_ask_again(
    story: _Story, model: _Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the whole output node, with a deadlock after the first persist had its answer."""
    attempts: list[int] = []

    def deadlock_once(*_args: Any, **_kwargs: Any) -> None:
        attempts.append(len(model.prompts))
        if len(attempts) == 1:
            raise OperationalError("INSERT", {}, Exception("deadlock detected"))

    monkeypatch.setenv("DBOUTPUT_MAX_CONCURRENT_PERSISTS", "0")
    monkeypatch.setattr("backfield_db.session.get_engine", lambda: story.engine)
    monkeypatch.setattr(db_output, "_record_run_output_association", deadlock_once)
    monkeypatch.setattr(db_output, "_deadlock_retry_delay_s", lambda _attempt: 0.0)
    new = _new("person")
    with run_execution_context(
        project_id=story.project_id, organization_id=1, graph_id=story.run_id, run_id=story.run_id
    ):
        db_output.run_db_output(
            {
                "reconciliation_policy": "replace",
                "adjudication_model": "test-model",
                "semantic_indexing_enabled": False,
                "auto_connections_enabled": False,
            },
            {
                "data": {
                    "text": f"The story at {story.url}.",
                    "url": story.url,
                    "places": {"areas": {"cities": new["places"]}},
                    "people": new["people"],
                }
            },
        )
    assert attempts == [1, 1]
    assert story.live("person") == ["Pat Twin"]
    assert story.live() == ["Newtown", "Sharedtown"]


def test_work_of_the_caller_is_not_lost(story: _Story, model: _Model) -> None:
    with Session(story.engine) as session:
        project = session.get(BackfieldProject, story.project_id)
        assert project is not None
        project.name = "Renamed"
        story.persist(session, **_new("person"))
        session.commit()
    with Session(story.engine) as session:
        project = session.get(BackfieldProject, story.project_id)
        assert project is not None and project.name == "Renamed"


def test_the_ids_of_new_rows_repeat() -> None:
    issued: list[str] = []
    with repeat_uuids(issued):
        first = [new_uuid(), new_uuid()]
    outside = new_uuid()
    with repeat_uuids(issued):
        assert [new_uuid(), new_uuid()] == first
        third = new_uuid()
    assert issued == [*first, third]
    assert len({*first, third, outside}) == 4


@pytest.mark.parametrize("policy", ["replace", "smart_merge"])
def test_the_default_model_is_read_before_the_transaction_ends(
    story: _Story, model: _Model, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    """With no model on the node, the project default comes from the database."""

    def from_database(session: Session, **_kwargs: Any) -> tuple[str, None]:
        session.execute(text("SELECT 1"))
        return "default-model", None

    monkeypatch.setattr("worker.substrate.adjudication_llm.resolve_adjudication_llm", from_database)
    with Session(story.engine) as session:
        persist_from_consolidated(
            session,
            project_id=story.project_id,
            graph_id=story.run_id,
            run_id=story.run_id,
            consolidated={
                "text": f"The story at {story.url}.",
                "url": story.url,
                "organizations": _new("organization_variants")["organizations"],
            },
            db_output_params={
                "reconciliation_policy": policy,
                "canonicalization_mode": "ai_assisted",
                "auto_apply_canonicalization": True,
            },
        )
        session.commit()
    assert len(model.prompts) == 1
