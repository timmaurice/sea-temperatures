from __future__ import annotations

import json
import logging
import math
import re
from datetime import date, timedelta
from typing import Any, NamedTuple
from urllib.parse import urlencode

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DATASET_HISTORY,
    DATASET_RECENT,
    DEFAULT_USER_AGENT,
    ERDDAP_URL,
    LEGACY_BASE_URL,
    MIN_SCAN_INTERVAL_HOURS,
    SEARCH_URL,
)
from .parser import validate_location_path

_LOGGER = logging.getLogger(__name__)

_COORDINATES_RE = re.compile(
    r'"latitude":\s*(-?\d+(?:\.\d+)?),\s*"longitude":\s*(-?\d+(?:\.\d+)?)'
)

# How far from the chosen point a sea reading may be, in degrees. The grid has no
# value for cells on land, and harbours and fjords are often in one.
SEARCH_RADIUS = 1.0
# The outermost cell centres; the server rejects a request beyond them.
MAX_LATITUDE = 89.875
MAX_LONGITUDE = 179.875

CHART_DAYS = 30
AVERAGE_YEARS = 10
# How many days a reading may be off the calendar day it stands for.
AVERAGE_TOLERANCE_DAYS = 5

# A host that accepts the connection but never answers would otherwise hold a
# refresh for the aiohttp default (no total timeout at all), and the coordinator
# would sit on that one request instead of failing and retrying two hours later.
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10)

# How long a failed setup waits when the site itself answered with an error or
# without a reading: asking again within minutes only adds to its load. An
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


class Reading(NamedTuple):
    """One day's sea temperature in one grid cell."""

    day: date
    latitude: float
    longitude: float
    celsius: float


class Place(NamedTuple):
    """One result of the place search."""

    name: str
    area: str
    country: str
    latitude: float
    longitude: float

    @property
    def display_name(self) -> str:
        """Return the name with area and country: "Corfu (Ionian Islands, Greece)"."""
        qualifier = ", ".join(part for part in (self.area, self.country) if part)
        return f"{self.name} ({qualifier})" if qualifier else self.name


def _years_before(day: date, years: int) -> date:
    """Return the same calendar day in an earlier year."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # 29 February
        return day.replace(year=day.year - years, day=28)


class SeaTemperatureAPI:
    """API to fetch sea temperature data."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the API."""
        self.hass = hass
        self._headers = {"User-Agent": DEFAULT_USER_AGENT}
        self._averages: tuple[date, dict[str, float]] | None = None

    async def _get(self, url: str) -> str:
        """Fetch a URL. Raises SeaTemperatureError so the caller owns the log line."""
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                url, headers=self._headers, timeout=REQUEST_TIMEOUT
            ) as response:
                response.raise_for_status()
                return await response.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SeaTemperatureError(
                f"Error fetching {url}: {err or type(err).__name__}", _retry_after(err)
            ) from err

    async def _query(
        self, dataset: str, days: str, latitude: str, longitude: str
    ) -> list[Reading]:
        """Return the readings of a grid section, leaving out cells without one."""
        text = await self._get(
            f"{ERDDAP_URL}/{dataset}.json?sst[{days}][0][{latitude}][{longitude}]"
        )
        try:
            return [
                Reading(date.fromisoformat(time[:10]), lat, lon, float(sst))
                for time, _depth, lat, lon, sst in json.loads(text)["table"]["rows"]
                if sst is not None
            ]
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from NOAA: {err}", SITE_ERROR_RETRY_AFTER
            ) from err

    async def search_places(self, query: str) -> list[Place]:
        """Search OpenStreetMap for a place by name."""
        params = {
            "q": query,
            "format": "jsonv2",
            "addressdetails": 1,
            "limit": 10,
            # Leaves out shops and restaurants named after a beach.
            "layer": "address,natural",
            "accept-language": self.hass.config.language,
        }
        text = await self._get(f"{SEARCH_URL}?{urlencode(params)}")
        places: list[Place] = []
        try:
            for item in json.loads(text):
                address = item.get("address", {})
                place = Place(
                    item["name"],
                    address.get("state") or address.get("county") or "",
                    address.get("country") or "",
                    float(item["lat"]),
                    float(item["lon"]),
                )
                # A town is often listed twice, as a place and as a municipality.
                if place.name and not any(
                    place[:3] == other[:3]
                    and abs(place.latitude - other.latitude) < 0.25
                    and abs(place.longitude - other.longitude) < 0.25
                    for other in places
                ):
                    places.append(place)
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from the place search: {err}"
            ) from err
        return places

    async def get_legacy_coordinates(self, path: str) -> tuple[float, float] | None:
        """Look up where a location of the former data source is."""
        try:
            normalized_path = validate_location_path(path)
        except ValueError:
            return None

        # An unknown location is redirected to an overview without coordinates.
        match = _COORDINATES_RE.search(
            await self._get(LEGACY_BASE_URL + normalized_path)
        )
        return (float(match[1]), float(match[2])) if match else None

    async def find_sea_cell(
        self, latitude: float, longitude: float
    ) -> tuple[float, float] | None:
        """Return the centre of the nearest grid cell that has a sea temperature."""

        def around(value: float, limit: float) -> str:
            low = max(-limit, min(limit, value - SEARCH_RADIUS))
            high = max(-limit, min(limit, value + SEARCH_RADIUS))
            return f"({low}):({high})"

        def distance(reading: Reading) -> float:
            return math.hypot(
                reading.latitude - latitude,
                (reading.longitude - longitude) * math.cos(math.radians(latitude)),
            )

        # shortcut: does not look across the 180th meridian, matters only for a
        # point whose own side has no sea within the radius.
        readings = await self._query(
            DATASET_RECENT,
            "last",
            around(latitude, MAX_LATITUDE),
            around(longitude, MAX_LONGITUDE),
        )
        if not readings:
            return None
        nearest = min(readings, key=distance)
        return nearest.latitude, nearest.longitude

    async def get_temperatures(
        self, latitude: float, longitude: float
    ) -> dict[str, Any]:
        """Fetch the readings of one grid cell."""
        readings = await self._query(
            DATASET_RECENT,
            f"last-{CHART_DAYS - 1}:last",
            f"({latitude})",
            f"({longitude})",
        )
        if not readings:
            return {}

        by_day = {reading.day: reading.celsius for reading in readings}
        latest = readings[-1].day
        sst: dict[str, Any] = {"today": by_day[latest]}
        for key, days in (("yesterday", 1), ("last_week", 7)):
            value = by_day.get(latest - timedelta(days=days))
            if value is not None:
                sst[key] = value

        if self._averages is None or self._averages[0] != latest:
            try:
                average = await self._get_averages(latest, latitude, longitude)
            except SeaTemperatureError as err:
                # The reading itself is fine; the next refresh asks again.
                _LOGGER.debug("No 10-year average: %s", err)
                self._averages = None
            else:
                self._averages = (latest, average)
        if self._averages and self._averages[1]:
            sst["average"] = self._averages[1]

        return {
            "date": latest.isoformat(),
            "sst": sst,
            "charts": {
                "last_thirty": {
                    "labels": [day.isoformat() for day in by_day],
                    "series": list(by_day.values()),
                }
            },
        }

    async def _get_averages(
        self, day: date, latitude: float, longitude: float
    ) -> dict[str, float]:
        """Return low, high and mean of this calendar day over the last 10 years.

        Every 365th entry is read, as the whole series takes the server minutes.
        The dataset has missing days, which shift all entries after them, so the
        query starts over at the first year that came out too far off.
        """
        targets = [_years_before(day, years) for years in range(AVERAGE_YEARS, 0, -1)]
        values: list[float] = []
        while targets:
            readings = await self._query(
                DATASET_HISTORY,
                f"({targets[0]}T12:00:00Z):365:({targets[-1]}T12:00:00Z)",
                f"({latitude})",
                f"({longitude})",
            )
            matched = 0
            for target, reading in zip(targets, readings, strict=False):
                if abs((reading.day - target).days) > AVERAGE_TOLERANCE_DAYS:
                    break
                values.append(reading.celsius)
                matched += 1
            # A year without a usable reading is skipped.
            targets = targets[matched or 1 :]

        if not values:
            return {}
        return {
            "min": min(values),
            "max": max(values),
            "avg": sum(values) / len(values),
        }
