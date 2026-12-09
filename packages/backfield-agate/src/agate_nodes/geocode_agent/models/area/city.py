import logging
from typing import Any

from pydantic import Field

from .area import Area

logger = logging.getLogger(__name__)

########## CITY MODEL ##########

class City(Area):
    """Model for city-level locations."""

    state: str = Field(description="Full state name")
    county: str = Field(default="", description="County name if known")

    ########## PRIVATE/HELPER METHODS ##########

    def _prep(self) -> dict[str, Any]:
        """Prepare city data for geocoding."""
        boundary_country = (
            self.country if isinstance(self.country, str) and self.country.strip() else None
        )
        return {
            "pelias_structured": {
                "locality": self.name,
                "region": self.state,
                "country": self.country,
                "size": 5,
                "layers": "locality",
                **({"boundary.country": boundary_country} if boundary_country else {}),
            },
            "pelias_search": {
                "text": f"{self.name}, {self.state}, {self.country}",
                "size": 5,
                "layers": "locality",
                **({"boundary.country": boundary_country} if boundary_country else {}),
            },
            "geocodio": {
                "query": f"{self.name}, {self.state}, {self.country}",
            },
            "nominatim": {
                "query": f"{self.name}, {self.state}, {self.country}",
            },
        }
