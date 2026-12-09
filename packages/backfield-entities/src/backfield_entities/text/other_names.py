"""Other names an article states for the same person or organization (``also_known_as``)."""

from __future__ import annotations

from typing import Any

MAX_OTHER_NAMES = 3
OTHER_NAMES_DETAILS_KEY = "also_known_as"


def clean_other_names(raw: Any, *, primary_name: str) -> list[str]:
    """Distinct, trimmed other names, without the primary name, capped at ``MAX_OTHER_NAMES``."""
    if not isinstance(raw, list):
        return []
    seen = {primary_name.strip().casefold()}
    names: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        name = " ".join(item.split())
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        names.append(name)
        if len(names) == MAX_OTHER_NAMES:
            break
    return names


def merge_other_names(primary_name: str, *name_lists: Any) -> list[str]:
    """Union of several ``also_known_as`` lists, first-seen order."""
    combined: list[Any] = []
    for names in name_lists:
        if isinstance(names, list):
            combined.extend(names)
    return clean_other_names(combined, primary_name=primary_name)


def other_names_from_details(details: Any, *, primary_name: str) -> list[str]:
    """``also_known_as`` stored on a substrate row's ``source_details_json``."""
    if not isinstance(details, dict):
        return []
    return clean_other_names(details.get(OTHER_NAMES_DETAILS_KEY), primary_name=primary_name)
