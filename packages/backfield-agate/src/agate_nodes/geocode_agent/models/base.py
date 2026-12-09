from typing import Any

from agate_utils.geocoding.geocoding_types import GeocodingResult
from pydantic import BaseModel, Field


class Location(BaseModel):
    """
    Base model for all location types.
    """
    name: str = Field(description="The name of the location")
    city: str | None = Field(default=None, description="City name if applicable")
    state_abbr: str | None = Field(default=None, description="State abbreviation if applicable")
    country: str = Field(default="US", description="Country code")
    geocoding_result: GeocodingResult | None = Field(
        default=None, description="Stored geocoding result"
    )

    def _prep(self) -> dict[str, Any]:
        """Prepare location data for geocoding."""
        raise NotImplementedError("This method is not implemented for this place type")

    def _get_best_candidate(self, candidates: list[dict[str, Any]]) -> dict[str, Any]:
        """Select the best geocoding candidate from multiple results."""
        raise NotImplementedError("This method is not implemented for this place type")

    async def geocode(self) -> GeocodingResult | None:
        """Geocode this location using appropriate services."""
        raise NotImplementedError("This method is not implemented for this place type")
