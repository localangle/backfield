"""Repository-wide pytest hooks shared by the package and root test suites."""

from __future__ import annotations

import hashlib
import os

import pytest

SHARD_ENV_VAR = "BACKFIELD_TEST_SHARD"


def parse_shard(value: str) -> tuple[int, int]:
    """Parse a 1-based ``"index/count"`` shard such as ``"2/3"``."""
    index_text, separator, count_text = value.partition("/")
    if separator and index_text.isdigit() and count_text.isdigit():
        index, count = int(index_text), int(count_text)
        if 1 <= index <= count:
            return index, count
    raise pytest.UsageError(f"{SHARD_ENV_VAR} must look like '2/3', got {value!r}")


def shard_for_test(nodeid: str, shard_count: int) -> int:
    """Return the 1-based shard for a test.

    Uses a content hash rather than ``hash()`` so every machine and every xdist worker agrees.
    """
    digest = hashlib.sha256(nodeid.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % shard_count + 1


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    shard_value = os.environ.get(SHARD_ENV_VAR, "").strip()
    if not shard_value:
        return
    index, count = parse_shard(shard_value)
    selected = [item for item in items if shard_for_test(item.nodeid, count) == index]
    deselected = [item for item in items if shard_for_test(item.nodeid, count) != index]
    config.hook.pytest_deselected(items=deselected)
    items[:] = selected
