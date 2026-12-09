"""Shared types for the geocoding agent."""

from collections.abc import Callable
from typing import Any, TypedDict

from agate_utils.geocoding.geocoding_types import GeocodingResult

# Sync (run in ``asyncio.to_thread``): returns match dict for stylebook/cache converters, or None.
CacheResolveFn = Callable[[str, str, dict[str, Any]], dict[str, Any] | None]


def normalized_geocode_hints(extra_fields: dict | None) -> str | None:
    """Return stripped PlaceExtract ``geocode_hints`` when non-empty."""
    if not isinstance(extra_fields, dict):
        return None
    raw = extra_fields.get("geocode_hints")
    if isinstance(raw, str):
        cleaned = raw.strip()
        return cleaned or None
    return None


class AgentState(TypedDict, total=False):
    """State for the geocoding agent."""
    location_text: str
    location_type: str
    location_components: dict
    original_text: str
    extra_fields: dict  # Additional fields from PlaceExtract (like 'mural', 'description', etc.)
    geocode_hints: str | None  # Extractor-authored hints from PlaceExtract ``geocode_hints``
    geocoding_result: GeocodingResult | None
    geocoding_model: Any | None  # The model instance used for geocoding
    geocoding_failure_reason: (
        str | None
    )  # Reason for geocoding failure (e.g., "not addressable", "non-point geometry")
    country_terminal_identity: dict[str, str | None] | None
    pelias_api_key: str | None
    geocodio_api_key: str | None
    openai_api_key: str | None
    brave_search_api_key: str | None
    use_cache: bool  # Whether to use Stylebook canonical matching and cache
    stylebook_api_url: str | None  # Stylebook API URL for canonical matching
    project_slug: str | None  # Project slug for canonical matching
    organization_id: int | None  # Explicit tenant context for service-token HTTP calls
    service_api_token: str | None  # Service API token for Stylebook API
    # When set with ``use_cache``, DB-backed canonical + substrate_location_cache
    # (Backfield worker).
    cache_resolve: CacheResolveFn | None
    # Worker bundles strict resolve + adjudication recall + materialize via Backfield metadata.
    geocode_cache_bundle: dict[str, Any] | None
    cache_strict_outcome: dict[str, Any] | None
    use_cache_llm_ambiguous_sanity: bool
    use_cache_llm_miss_recall: bool
    cache_adjudication_audit: dict[str, Any] | None
    final_output: dict | None
    # Optional per-run OpenAI model overrides (GeocodeAgent LangGraph).
    evaluation_llm_model: str | None
    router_llm_model: str | None
    geographic_reasoning_llm_model: str | None
    geographic_estimation_llm_model: str | None
    evaluation_ai_model_config_id: str | None
    router_ai_model_config_id: str | None
    geographic_reasoning_ai_model_config_id: str | None
    geographic_estimation_ai_model_config_id: str | None
    # LangGraph pipeline: explicit routing + quieter per-location logs when True.
    advanced_quiet_logs: bool | None
    geocode_strategy: str | None
    allow_web_search: bool | None
    router_audit: dict[str, Any] | None
