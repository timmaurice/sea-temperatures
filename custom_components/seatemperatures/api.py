from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    API_URL_MAP_LOCATIONS,
    BASE_URL,
    DEFAULT_USER_AGENT,
    DOMAIN,
    MIN_SCAN_INTERVAL_HOURS,
)
from .parser import parse_location_page, validate_location_path

_LOGGER = logging.getLogger(__name__)
_MAP_LOCATIONS_CACHE = "map_locations_cache"

# A host that accepts the connection but never answers would otherwise hold a
# refresh for the aiohttp default (no total timeout at all), and the coordinator
# would sit on that one request instead of failing and retrying two hours later.
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10)

# The parsed map-locations list is ~19k rows, too big to keep for a few clicks.
# An hour still lets someone add several places from one download.
MAP_LOCATIONS_TTL = 3600.0

# How long a failed setup waits when the site itself answered with an error or a
# page without a reading: asking again within minutes only adds to its load. An
# hour is the shortest poll interval the options flow offers, so a failing setup
# never asks more often than a working one may. Core reads it from 2026.11 on;
# older cores ignore it and keep retrying every 10 minutes at most.
SITE_ERROR_RETRY_AFTER = MIN_SCAN_INTERVAL_HOURS * 3600.0


class SeaTemperatureError(Exception):
    """Raised when a location could not be fetched.

    The message is meant to be handed to UpdateFailed: the coordinator already
    logs a failed refresh, so logging it here as well printed every outage
    twice.

    ``retry_after`` is None when the site was never reached. Home Assistant's
    own setup retry (seconds at first, 10 minutes at most) then stays in charge,
    so the sensor is back soon after the user's network is.
    """

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        """Keep the wait the setup retry should honour."""
        super().__init__(message)
        self.retry_after = retry_after


def _retry_after(err: Exception) -> float | None:
    """Return how long to leave the site alone after a failed request."""
    if isinstance(err, aiohttp.ClientConnectionError):
        return None

    headers = getattr(err, "headers", None) or {}
    try:
        return max(SITE_ERROR_RETRY_AFTER, float(headers.get("Retry-After", 0)))
    except ValueError:
        # shortcut: the HTTP-date form of the header is not read, the hour applies.
        return SITE_ERROR_RETRY_AFTER


def parse_map_locations(data: Any) -> dict[str, dict[str, str]]:
    """Parse map-locations payload into a place_id -> location mapping."""
    if isinstance(data, dict):
        raw_locations = data.get("locations", [])
    else:
        raw_locations = data

    if not isinstance(raw_locations, list):
        return {}

    mapping: dict[str, dict[str, str]] = {}
    for item in raw_locations:
        if not isinstance(item, list) or len(item) < 5:
            continue

        place_id, name, country, area, path = item[:5]
        if not isinstance(place_id, str) or not isinstance(name, str):
            continue
        if not isinstance(path, str):
            continue

        try:
            normalized_path = validate_location_path(path)
        except ValueError:
            _LOGGER.debug("Ignoring map location with invalid path: %s", path)
            continue

        mapping[place_id] = {
            "name": name,
            "country": country if isinstance(country, str) else "",
            "area": area if isinstance(area, str) else "",
            "path": normalized_path,
        }

    return mapping


class SeaTemperatureAPI:
    """API to fetch sea temperature data."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the API."""
        self.hass = hass
        self._headers = {"User-Agent": DEFAULT_USER_AGENT}

    async def get_location_by_place_id(self, place_id: str) -> dict[str, str] | None:
        """Resolve a legacy place ID to a current path-based location."""
        if not place_id:
            return None

        cache = await self.get_map_locations()
        if cache is None:
            return None

        location = cache.get(place_id)
        if location is None and not place_id.startswith("sea-"):
            location = cache.get(f"sea-{place_id}")
        return location

    async def get_temperatures(self, location_path: str) -> dict[str, Any]:
        """Fetch temperature data for a specific location path.

        Raises SeaTemperatureError so the coordinator owns the one log line.
        """
        try:
            normalized_path = validate_location_path(location_path)
        except ValueError as err:
            raise SeaTemperatureError(
                f"Invalid SeaTemperatures path {location_path}: {err}"
            ) from err

        url = f"{BASE_URL}{normalized_path}"
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                url, headers=self._headers, timeout=REQUEST_TIMEOUT
            ) as response:
                response.raise_for_status()
                html = await response.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SeaTemperatureError(
                f"Error fetching temperature data for path {normalized_path}: {err}",
                _retry_after(err),
            ) from err

        return parse_location_page(html).as_legacy_payload()

    async def get_map_locations(self) -> dict[str, dict[str, str]] | None:
        """Fetch the map-locations payload, cached for MAP_LOCATIONS_TTL seconds.

        The config flow and the legacy place_id migration both read this list,
        and both run several times in a row. A timer drops it afterwards, which
        frees the memory and lets a newly published location show up.
        """
        domain_data = self.hass.data.setdefault(DOMAIN, {})
        cached = domain_data.get(_MAP_LOCATIONS_CACHE)
        if cached is not None:
            return cached

        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                API_URL_MAP_LOCATIONS, headers=self._headers, timeout=REQUEST_TIMEOUT
            ) as response:
                response.raise_for_status()
                raw = await response.read()
            # 2 MB of JSON: parsing it in the event loop stalls Home Assistant.
            mapping = await self.hass.async_add_executor_job(
                lambda: parse_map_locations(json.loads(raw))
            )
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            # Debug only: the config flow and the migration both report this.
            _LOGGER.debug("Error fetching SeaTemperatures map locations: %s", err)
            return None

        domain_data[_MAP_LOCATIONS_CACHE] = mapping
        self.hass.loop.call_later(
            MAP_LOCATIONS_TTL, domain_data.pop, _MAP_LOCATIONS_CACHE, None
        )
        return mapping
