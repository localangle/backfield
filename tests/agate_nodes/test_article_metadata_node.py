"""Tests for Article Metadata node runtime."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from agate_runtime.context import AgateEnvContext
from agate_runtime.runners import run_article_metadata_runtime


def test_run_emits_article_metadata_with_passthrough_fields() -> None:
    llm_payload = {
        "category": "update_me",
        "rationale": "Timely reporting on a council vote.",
        "confidence": 0.77,
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        return_value=json.dumps(llm_payload),
    ):
        out = run_article_metadata_runtime(
            {"prompt_preset": "user_need"},
            {"text": "Story body.", "headline": "Council vote", "url": "https://example.com"},
            AgateEnvContext(run_id="run-test"),
        )

    assert out["text"] == "Story body."
    assert out["headline"] == "Council vote"
    assert out["url"] == "https://example.com"
    assert out["article_metadata"] == {
        "meta_type": "user_need",
        "category": "update_me",
        "rationale": "Timely reporting on a council vote.",
        "confidence": 0.77,
        "prompt_preset": "user_need",
    }


def test_run_emits_timeframe_category_for_temporal_orientation_preset() -> None:
    llm_payload = {
        "category": "future",
        "rationale": "The story is oriented toward an upcoming vote.",
        "confidence": 0.91,
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        return_value=json.dumps(llm_payload),
    ):
        out = run_article_metadata_runtime(
            {"prompt_preset": "temporal_orientation"},
            {"text": "Council will vote next week on the zoning plan."},
            AgateEnvContext(run_id="run-test"),
        )

    assert out["article_metadata"] == {
        "meta_type": "temporal_orientation",
        "category": "future",
        "rationale": "The story is oriented toward an upcoming vote.",
        "confidence": 0.91,
        "prompt_preset": "temporal_orientation",
    }


def test_run_emits_user_need_for_user_need_preset() -> None:
    llm_payload = {
        "category": "update_me",
        "rationale": "Timely information about a local government decision.",
        "confidence": 0.95,
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        return_value=json.dumps(llm_payload),
    ):
        out = run_article_metadata_runtime(
            {"prompt_preset": "user_need"},
            {"text": "City council approves budget after 5-2 vote."},
            AgateEnvContext(run_id="run-test"),
        )

    assert out["article_metadata"] == {
        "meta_type": "user_need",
        "category": "update_me",
        "rationale": "Timely information about a local government decision.",
        "confidence": 0.95,
        "prompt_preset": "user_need",
    }


def test_run_emits_needs_for_information_needs_preset() -> None:
    llm_payload = [
        {
            "category": "education",
            "rationale": "School access is central.",
            "confidence": 0.94,
        },
        {
            "category": "political_information",
            "rationale": "Board vote with policy implications.",
            "confidence": 0.82,
        },
    ]

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        return_value=json.dumps(llm_payload),
    ):
        out = run_article_metadata_runtime(
            {"prompt_preset": "information_needs"},
            {"text": "School board votes to close two elementary schools next year."},
            AgateEnvContext(run_id="run-test"),
        )

    meta = out["article_metadata"]
    assert meta["meta_type"] == "information_needs"
    assert meta["category"] == "education"
    assert len(meta["needs"]) == 2
    assert meta["needs"][0]["category"] == "education"


def test_run_emits_scope_for_geographic_scope_preset() -> None:
    llm_payload = {
        "category": "city_municipality",
        "rationale": "The proposed budget affects residents across the entire city.",
        "confidence": 0.93,
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        return_value=json.dumps(llm_payload),
    ):
        out = run_article_metadata_runtime(
            {"prompt_preset": "geographic_scope"},
            {"text": "Mayor proposes budget with expanded youth programs."},
            AgateEnvContext(run_id="run-test"),
        )

    assert out["article_metadata"] == {
        "meta_type": "geographic_scope",
        "category": "city_municipality",
        "rationale": "The proposed budget affects residents across the entire city.",
        "confidence": 0.93,
        "prompt_preset": "geographic_scope",
    }


def test_run_emits_topics_for_topic_preset() -> None:
    llm_payload = [
        {
            "category": "local_government_politics",
            "rationale": "Council vote is central.",
            "confidence": 0.92,
        },
        {
            "category": "housing_affordability_homelessness",
            "rationale": "Affordable housing is a major theme.",
            "confidence": 0.86,
        },
    ]

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        return_value=json.dumps(llm_payload),
    ):
        out = run_article_metadata_runtime(
            {"prompt_preset": "topic"},
            {"text": "Council vote on zoning sparks affordable housing debate."},
            AgateEnvContext(run_id="run-test"),
        )

    meta = out["article_metadata"]
    assert meta["meta_type"] == "topic"
    assert meta["category"] == "local_government_politics"
    assert len(meta["topics"]) == 2
    assert meta["topics"][0]["category"] == "local_government_politics"


def test_run_emits_topics_for_topic_preset_wrapped_object() -> None:
    llm_payload = {
        "topics": [
            {
                "category": "local_government_politics",
                "rationale": "Council vote is central.",
                "confidence": 0.92,
            }
        ]
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        return_value=json.dumps(llm_payload),
    ):
        out = run_article_metadata_runtime(
            {"prompt_preset": "topic"},
            {"text": "Council vote on zoning sparks affordable housing debate."},
            AgateEnvContext(run_id="run-test"),
        )

    meta = out["article_metadata"]
    assert meta["category"] == "local_government_politics"
    assert len(meta["topics"]) == 1


def test_run_emits_subject_for_subject_preset() -> None:
    llm_payload = {
        "subject": "development_project",
        "rationale": "The story centers on a housing development approval.",
        "confidence": 0.88,
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        return_value=json.dumps(llm_payload),
    ):
        out = run_article_metadata_runtime(
            {"prompt_preset": "subject"},
            {"text": "City council approves a 200-unit apartment project."},
            AgateEnvContext(run_id="run-test"),
        )

    assert out["article_metadata"] == {
        "meta_type": "subject",
        "subject": "development_project",
        "category": "development_project",
        "rationale": "The story centers on a housing development approval.",
        "confidence": 0.88,
        "prompt_preset": "subject",
    }


def test_run_emits_format_category_for_format_preset() -> None:
    llm_payload = {
        "category": "news_story",
        "rationale": "Straightforward reporting on a council vote.",
        "confidence": 0.95,
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        return_value=json.dumps(llm_payload),
    ):
        out = run_article_metadata_runtime(
            {"prompt_preset": "format"},
            {"text": "City council approves budget after 5-2 vote."},
            AgateEnvContext(run_id="run-test"),
        )

    assert out["article_metadata"] == {
        "meta_type": "format",
        "category": "news_story",
        "rationale": "Straightforward reporting on a council vote.",
        "confidence": 0.95,
        "prompt_preset": "format",
    }


def test_run_falls_back_to_other_after_invalid_category() -> None:
    llm_payload = {
        "category": "totally_unknown_slug",
        "rationale": "Not in list.",
        "confidence": 0.5,
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        side_effect=[
            json.dumps(llm_payload),
            json.dumps(llm_payload),
        ],
    ) as mock_llm:
        out = run_article_metadata_runtime(
            {"prompt_preset": "format"},
            {"text": "Story body."},
            AgateEnvContext(run_id="run-test"),
        )

    assert mock_llm.call_count == 2
    assert out["article_metadata"]["category"] == "other"


def test_run_retries_once_before_other_fallback() -> None:
    llm_payload = {
        "category": "totally_unknown_slug",
        "rationale": "Not in list.",
        "confidence": 0.5,
    }
    fixed_payload = {
        "category": "news_story",
        "rationale": "Straight news.",
        "confidence": 0.8,
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        side_effect=[
            json.dumps(llm_payload),
            json.dumps(fixed_payload),
        ],
    ) as mock_llm:
        out = run_article_metadata_runtime(
            {"prompt_preset": "format"},
            {"text": "Story body."},
            AgateEnvContext(run_id="run-test"),
        )

    assert mock_llm.call_count == 2
    assert out["article_metadata"]["category"] == "news_story"


def test_run_retries_once_when_the_model_leaves_out_required_fields() -> None:
    incomplete = {"category": "update_me"}
    complete = {
        "category": "update_me",
        "rationale": "Timely reporting on a council vote.",
        "confidence": 0.77,
    }

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        side_effect=[json.dumps(incomplete), json.dumps(complete)],
    ) as call_llm:
        out = run_article_metadata_runtime(
            {"prompt_preset": "user_need"},
            {"text": "Story body."},
            AgateEnvContext(run_id="run-test"),
        )

    assert call_llm.call_count == 2
    retry_prompt = call_llm.call_args_list[1].kwargs["prompt"]
    assert "left out required fields" in retry_prompt
    assert "`rationale`" in retry_prompt and "`confidence`" in retry_prompt
    assert out["article_metadata"]["rationale"] == "Timely reporting on a council vote."
    assert out["article_metadata"]["confidence"] == 0.77


def test_run_fails_when_required_fields_are_still_missing_after_the_retry() -> None:
    incomplete = {"category": "update_me"}

    with patch(
        "agate_nodes.article_metadata.node_port.call_llm",
        side_effect=[json.dumps(incomplete), json.dumps(incomplete)],
    ) as call_llm:
        with pytest.raises(ValueError, match="Invalid article metadata response"):
            run_article_metadata_runtime(
                {"prompt_preset": "user_need"},
                {"text": "Story body."},
                AgateEnvContext(run_id="run-test"),
            )

    assert call_llm.call_count == 2
