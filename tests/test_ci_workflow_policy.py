"""Guardrails so forks get useful CI without private credentials or publishing."""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CI = (_REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
_RELEASE = (_REPO_ROOT / ".github" / "workflows" / "release-artifacts.yml").read_text(
    encoding="utf-8"
)


def test_ci_runs_credential_free_smoke_for_all_events() -> None:
    assert "smoke-fast:" in _CI
    assert "make smoke-fast" in _CI


def test_ci_checks_models_against_migrated_schema() -> None:
    assert "make migrate-check" in _CI


def test_provider_smoke_is_gated_to_canonical_trusted_events() -> None:
    assert "smoke-handoff:" in _CI
    assert "github.repository == 'localangle/backfield'" in _CI
    assert "OPENAI_API_KEY" in _CI
    assert "ANTHROPIC_API_KEY" in _CI


def test_publish_jobs_require_canonical_repo_and_configuration() -> None:
    assert "github.repository == 'localangle/backfield'" in _CI
    assert "vars.AWS_ARTIFACT_PUBLISHER_ROLE_ARN != ''" in _CI
    assert "vars.BACKFIELD_ARTIFACT_BUCKET != ''" in _CI
    assert "github.repository == 'localangle/backfield'" in _RELEASE


def test_publish_waits_for_every_check() -> None:
    jobs_section = _CI.split("\njobs:\n", 1)[1]
    job_names = set(re.findall(r"^  ([\w-]+):$", jobs_section, flags=re.MULTILINE))
    publish = jobs_section.split("\n  publish-artifacts:\n", 1)[1]
    needs_block = publish.split("    needs:\n", 1)[1].split("\n    runs-on:", 1)[0]
    needs = set(re.findall(r"^      - ([\w-]+)$", needs_block, flags=re.MULTILINE))
    assert needs == job_names - {"publish-artifacts"}


def test_test_job_runs_every_shard() -> None:
    test_job = _CI.split("\n  test:\n", 1)[1].split("\n    steps:", 1)[0]
    shards = re.search(r"shard: \[([\d, ]+)\]", test_job)
    assert shards is not None
    shard_numbers = [int(number) for number in shards.group(1).split(",")]
    shard_count = len(shard_numbers)
    assert shard_numbers == list(range(1, shard_count + 1))
    assert f"BACKFIELD_TEST_SHARD: ${{{{ matrix.shard }}}}/{shard_count}" in test_job
    assert "fail-fast: false" in test_job


def test_ci_cancels_superseded_pull_request_runs_only() -> None:
    assert "cancel-in-progress: true" in _CI
    assert "github.event.pull_request.number || github.run_id" in _CI


def test_ci_sets_default_read_permissions() -> None:
    assert "permissions:" in _CI
    assert "contents: read" in _CI


def test_ci_pins_third_party_actions_to_shas() -> None:
    for line in _CI.splitlines():
        stripped = line.strip()
        if not stripped.startswith("- uses:"):
            continue
        action = stripped.removeprefix("- uses:").strip()
        if action.startswith("./"):
            continue
        assert "@" in action, action
        pin = action.rsplit("@", 1)[1].split()[0]
        assert not pin.startswith("v"), f"mutable tag not allowed: {action}"
        assert len(pin) >= 40, f"expected commit SHA pin: {action}"


def test_litellm_upgrade_workflow_is_gated_and_pins_actions() -> None:
    workflow = (
        _REPO_ROOT / ".github" / "workflows" / "upgrade-litellm.yml"
    ).read_text(encoding="utf-8")
    assert "github.repository == 'localangle/backfield'" in workflow
    assert "make upgrade-litellm" in workflow
    assert "uv.lock" in workflow
    for line in workflow.splitlines():
        stripped = line.strip()
        if not stripped.startswith("- uses:"):
            continue
        action = stripped.removeprefix("- uses:").strip()
        pin = action.rsplit("@", 1)[1].split()[0]
        assert not pin.startswith("v"), f"mutable tag not allowed: {action}"
        assert len(pin) >= 40, f"expected commit SHA pin: {action}"


def test_publish_packages_all_three_ui_archives() -> None:
    assert "apps/api-playground/dist" in _CI
    assert "dist-artifacts/api-playground.tar.gz" in _CI
    assert "--api-playground dist-artifacts/api-playground.tar.gz" in _CI
    assert "--agate-ui dist-artifacts/agate-ui.tar.gz" in _CI
    assert "--stylebook-ui dist-artifacts/stylebook-ui.tar.gz" in _CI
