"""The CI test shards must split every test into exactly one shard."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_ROOT_CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"


def _load_root_conftest() -> ModuleType:
    # Loaded by path because ``import conftest`` would resolve to tests/conftest.py.
    spec = importlib.util.spec_from_file_location("backfield_root_conftest", _ROOT_CONFTEST)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


root_conftest = _load_root_conftest()


def test_every_test_lands_in_exactly_one_shard_in_range() -> None:
    node_ids = [f"tests/example/test_file_{n}.py::test_case[{n}]" for n in range(300)]
    for node_id in node_ids:
        assert 1 <= root_conftest.shard_for_test(node_id, 3) <= 3

    shard_sizes = [
        sum(1 for node_id in node_ids if root_conftest.shard_for_test(node_id, 3) == shard)
        for shard in (1, 2, 3)
    ]
    assert sum(shard_sizes) == len(node_ids)
    assert min(shard_sizes) > 60


def test_shard_assignment_does_not_change_between_processes() -> None:
    # Pinned values: a per-process hash would make CI machines and xdist workers disagree.
    core_api_test = "tests/core_api/test_core_api.py::test_change_password"
    package_test = "packages/backfield-db/tests/test_seed.py::test_b"
    assert root_conftest.shard_for_test(core_api_test, 3) == 3
    assert root_conftest.shard_for_test(package_test, 3) == 1
    assert root_conftest.shard_for_test(core_api_test, 1) == 1


@pytest.mark.parametrize("value", ["", "3", "0/3", "4/3", "a/3", "1/0", "1/3/5"])
def test_invalid_shard_values_are_rejected(value: str) -> None:
    with pytest.raises(pytest.UsageError):
        root_conftest.parse_shard(value)


def test_valid_shard_value_is_parsed() -> None:
    assert root_conftest.parse_shard("2/3") == (2, 3)
