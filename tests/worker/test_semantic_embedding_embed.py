"""Worker semantic embedding batch orchestration tests."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import litellm
import pytest
from backfield_ai.embeddings import EmbeddingItemResult, LiteLLMEmbeddingBatchResult
from backfield_db import (
    AgateRun,
    SubstrateLocationSemanticDocument,
    SubstrateOrganizationSemanticDocument,
    SubstratePersonSemanticDocument,
)
from backfield_db.semantic_indexing import SEMANTIC_EMBEDDING_STATUS_FAILED
from backfield_entities.ingest.semantic_indexing.db_output import (
    sync_semantic_documents_after_db_output,
)
from backfield_entities.ingest.semantic_indexing.embedding import (
    collect_pending_semantic_documents,
)
from backfield_entities.ingest.semantic_indexing.embedding_contract import EmbeddingApplySummary
from sqlmodel import Session, SQLModel, create_engine, select
from worker.semantic_indexing.embed import (
    embed_pending_semantic_documents,
    embed_pending_semantic_documents_for_db_output,
)
from worker.substrate import persist_from_consolidated

from tests.worker.test_person_substrate_persistence import _sample_person_entry
from tests.worker.test_substrate_persistence import _bootstrap_project
from tests.worker.test_worker_db_output_semantic_indexing import _seed_project_embedding_model


def _engine():
    engine = create_engine("sqlite://", echo=False)
    SQLModel.metadata.create_all(engine)
    return engine


@patch("worker.semantic_indexing.embed.apply_embedding_batch_outcomes")
@patch("worker.semantic_indexing.embed.embed_texts_for_model_config")
def test_embed_pending_batches_provider_calls(
    mock_embed: MagicMock,
    mock_apply: MagicMock,
) -> None:
    mock_embed.return_value = LiteLLMEmbeddingBatchResult(
        litellm_model="openai/text-embedding-3-small",
        provider="openai",
        provider_model_id="text-embedding-3-small",
        dimensions=3,
        items=[
            EmbeddingItemResult(index=0, vector=[0.1, 0.2, 0.3]),
            EmbeddingItemResult(index=1, vector=[0.4, 0.5, 0.6]),
        ],
        prompt_tokens=10,
        total_tokens=10,
        estimated_cost=None,
        currency="USD",
        cost_estimate_incomplete=True,
        cost_estimate_source="unavailable",
        latency_ms=5,
        batch_error=None,
    )
    mock_apply.return_value = EmbeddingApplySummary(indexed=2)

    engine = _engine()
    body = (
        "Mayor Jane Smith announced a new policy today. "
        '"This will benefit all residents," Smith said.'
    )
    with Session(engine) as session:
        project_id = _bootstrap_project(
            session, org_slug="org-embed-batch", project_slug="proj-embed-batch"
        )
        _seed_project_embedding_model(session, project_id)
        session.add(AgateRun(id="run-embed-batch", graph_id="g", status="pending"))
        session.commit()

        persist_result = persist_from_consolidated(
            session,
            project_id=project_id,
            graph_id="g",
            run_id="run-embed-batch",
            consolidated={
                "text": body,
                "url": "https://example.com/embed-batch",
                "people": [_sample_person_entry()],
            },
            db_output_params={"stylebook_matching_enabled": False},
        )
        sync_semantic_documents_after_db_output(
            session,
            project_id=project_id,
            article_id=persist_result.article_id,
            consolidated_domain_keys=persist_result.consolidated_domain_keys,
        )
        session.commit()

        doc_row = session.exec(select(SubstratePersonSemanticDocument)).first()
        assert doc_row is not None
        article_id_val = int(doc_row.article_id)

        result = embed_pending_semantic_documents_for_db_output(
            session,
            project_id=project_id,
            article_id=article_id_val,
            consolidated_domain_keys=("people",),
        )

    assert result.status == "succeeded"
    assert result.indexed == 2
    assert result.batches == 1
    mock_embed.assert_called_once()
    assert len(mock_embed.call_args.kwargs["texts"]) == 2
    mock_apply.assert_called_once()


_MARKER = "SECRET-MARKER-xyz"
_ENTITY_TYPES = ("person", "location", "organization")
_DOCUMENT_MODELS: tuple[Any, ...] = (
    SubstratePersonSemanticDocument,
    SubstrateLocationSemanticDocument,
    SubstrateOrganizationSemanticDocument,
)


def _seed_one_document_per_entity_type(session: Session, project_id: int) -> None:
    shared: dict[str, Any] = {"project_id": project_id, "article_id": 1, "source_hash": "h"}
    session.add(
        SubstratePersonSemanticDocument(
            **shared,
            person_id=1,
            person_mention_id=1,
            person_mention_occurrence_id=1,
            search_text="Person: Jane Jones",
        )
    )
    session.add(
        SubstrateLocationSemanticDocument(
            **shared,
            location_id=1,
            location_mention_id=1,
            location_mention_occurrence_id=1,
            search_text="Location: City Hall",
        )
    )
    session.add(
        SubstrateOrganizationSemanticDocument(
            **shared,
            organization_id=1,
            organization_mention_id=1,
            organization_mention_occurrence_id=1,
            search_text="Organization: City Council",
        )
    )
    session.commit()


def _provider_error() -> Exception:
    return litellm.RateLimitError(
        message=f"request req-1 refused for account {_MARKER}",
        llm_provider="openai",
        model="text-embedding-3-small",
    )


@pytest.mark.parametrize(
    ("provider_call", "error_class"),
    [
        ({"side_effect": _provider_error()}, "RateLimitError"),
        # A response without vectors fails in the parser, not in the provider call.
        ({"return_value": {"data": []}}, "EmbeddingConfigurationError"),
    ],
)
def test_failed_embedding_stores_the_error_class_and_no_provider_text(
    provider_call: dict[str, Any],
    error_class: str,
) -> None:
    with Session(_engine()) as session:
        project_id = _bootstrap_project(
            session, org_slug="org-embed-error", project_slug="proj-embed-error"
        )
        _seed_project_embedding_model(session, project_id)
        _seed_one_document_per_entity_type(session, project_id)

        with (
            patch("backfield_ai.embeddings.litellm.embedding", **provider_call) as provider,
            patch("backfield_ai.embeddings.persist_llm_attempt"),
            patch(
                "backfield_ai.embeddings.organization_llm_api_keys",
                return_value={"OPENAI_API_KEY": "sk-test"},
            ),
        ):
            summary = embed_pending_semantic_documents(
                session, project_id=project_id, article_id=1, entity_types=_ENTITY_TYPES
            )
        session.commit()

        provider.assert_called_once()
        rows = [session.exec(select(model)).one() for model in _DOCUMENT_MODELS]
        stored = json.dumps([[row.embedding_error for row in rows], summary.as_dict()])
        assert _MARKER not in stored
        assert "req-1" not in stored
        assert [row.embedding_error for row in rows] == [error_class] * 3
        assert {row.embedding_status for row in rows} == {SEMANTIC_EMBEDDING_STATUS_FAILED}
        assert summary.status == "failed"
        assert summary.failed == 3
        assert summary.error == f"The embedding call failed ({error_class})."

        # The next run still picks the failed rows up.
        retry = collect_pending_semantic_documents(
            session, project_id=project_id, article_id=1, entity_types=_ENTITY_TYPES
        )
        assert sorted(doc.entity_type for doc in retry) == sorted(_ENTITY_TYPES)
