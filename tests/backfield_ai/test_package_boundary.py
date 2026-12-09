"""backfield-ai sits below Agate: Agate imports it, never the other way around."""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_AGATE_IMPORT = re.compile(r"^\s*(from|import)\s+agate_", re.MULTILINE)


def test_backfield_ai_does_not_import_agate() -> None:
    source_root = _REPO_ROOT / "packages" / "backfield-ai" / "src"
    offenders = [
        str(path.relative_to(_REPO_ROOT))
        for path in source_root.rglob("*.py")
        if _AGATE_IMPORT.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
