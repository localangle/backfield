import logging
import requests
from typing import Optional, Dict, Any

########## STYLEBOOK API FUNCTIONS ##########

def match_canonical_location(
    name: str,
    base_url: str,
    project_slug: str,
    city: Optional[str] = None,
    state: Optional[str] = None,
    min_similarity: float = 0.7,
    service_token: Optional[str] = None,
    organization_id: Optional[int] = None,
    timeout: float = 5.0
) -> Optional[Dict[str, Any]]:
    """
    Match a location name to a canonical StylebookLocation.
    
    Args:
        name: Location name to match
        base_url: Base URL for Stylebook API
        project_slug: Project slug (required)
        city: Optional city filter
        state: Optional state filter
        min_similarity: Minimum similarity threshold (default 0.7)
        service_token: Service API token for authentication
        timeout: Request timeout in seconds
        
    Returns:
        Dict with canonical location data, or None if no match or multiple matches
    """
    try:
        url = f"{base_url.rstrip('/')}/geo/match"
        params = {
            "project_slug": project_slug,
            "name": name,
            "min_similarity": min_similarity
        }
        
        if city:
            params["city"] = city
        if state:
            params["state"] = state
        
        headers = {}
        if service_token:
            if organization_id is None:
                raise ValueError("organization_id is required with a service token")
            headers["Authorization"] = f"Bearer {service_token}"
            headers["X-Backfield-Organization-ID"] = str(organization_id)
        
        logging.info(f"Stylebook canonical match: name={name}, project_slug={project_slug}")
        response = requests.get(url, params=params, headers=headers, timeout=timeout)
        response.raise_for_status()
        result = response.json()
        
        # Check if there are multiple matches - if so, return None to fall back to normal geocoding
        if result.get("multiple_matches"):
            logging.info(f"Multiple canonical matches found for '{name}', falling back to normal geocoding")
            return None
        
        if result.get("match"):
            logging.info(f"Found canonical match for '{name}': similarity={result.get('similarity', 0)}")
            return result.get("match")
        else:
            logging.debug(f"No canonical match found for '{name}'")
            return None
            
    except requests.Timeout:
        logging.warning(f"Canonical match request timed out for '{name}'")
        return None
    except requests.RequestException as e:
        logging.warning(f"Canonical match request failed for '{name}': {e}")
        return None
    except Exception as e:
        logging.error(f"Error matching canonical location '{name}': {e}")
        return None


def get_location_cache(
    name: str,
    base_url: str,
    project_slug: str,
    service_token: Optional[str] = None,
    organization_id: Optional[int] = None,
    timeout: float = 5.0
) -> Optional[Dict[str, Any]]:
    """
    Get location from LocationCache by exact name match.
    
    Args:
        name: Location name to match
        base_url: Base URL for Stylebook API
        project_slug: Project slug (required)
        service_token: Service API token for authentication
        timeout: Request timeout in seconds
        
    Returns:
        Dict with cached location data, or None if no match
    """
    try:
        url = f"{base_url.rstrip('/')}/geo/cache"
        params = {
            "project_slug": project_slug,
            "name": name
        }
        
        headers = {}
        if service_token:
            if organization_id is None:
                raise ValueError("organization_id is required with a service token")
            headers["Authorization"] = f"Bearer {service_token}"
            headers["X-Backfield-Organization-ID"] = str(organization_id)
        
        logging.info(f"Stylebook cache lookup: name={name}, project_slug={project_slug}")
        response = requests.get(url, params=params, headers=headers, timeout=timeout)
        response.raise_for_status()
        result = response.json()
        
        if result.get("match"):
            logging.info(f"Found cache match for '{name}'")
            return result.get("match")
        else:
            logging.debug(f"No cache match found for '{name}'")
            return None
            
    except requests.Timeout:
        logging.warning(f"Cache lookup request timed out for '{name}'")
        return None
    except requests.RequestException as e:
        logging.warning(f"Cache lookup request failed for '{name}': {e}")
        return None
    except Exception as e:
        logging.error(f"Error looking up cache for '{name}': {e}")
        return None
