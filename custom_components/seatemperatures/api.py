from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from statistics import fmean
from typing import Any, NamedTuple
from urllib.parse import urlencode

import aiohttp
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    ALPLAKES_LAKES_URL,
    ALPLAKES_OUTLINES_URL,
    ALPLAKES_POINT_URL,
    CONF_LAKE,
    CONF_SOURCE,
    DATASET_HISTORY,
    DATASET_RECENT,
    DEFAULT_USER_AGENT,
    DOMAIN,
    ERDDAP_URL,
    LEGACY_BASE_URL,
    MIN_SCAN_INTERVAL_HOURS,
    OPEN_METEO_ELEVATION_URL,
    OPEN_METEO_SEA_URL,
    OPEN_METEO_URL,
    SEARCH_URL,
    SOURCE_ALPLAKES,
    SOURCE_OPEN_METEO,
    SOURCE_OPEN_METEO_SEA,
)
from .parser import validate_location_path

_LOGGER = logging.getLogger(__name__)

_COORDINATES_RE = re.compile(
    r'"latitude":\s*(-?\d+(?:\.\d+)?),\s*"longitude":\s*(-?\d+(?:\.\d+)?)'
)

_LAKE_TYPES = frozenset({"lake", "reservoir", "water"})
# What the place search may return: no shops, streets or houses named after a beach.
_PLACE_CATEGORIES = frozenset({"boundary", "natural", "place", "water"})
# Larger than a place; they come after the city of the same name.
_REGION_TYPES = frozenset(
    {"country", "county", "province", "region", "state", "state_district"}
)

# How far from the chosen point a sea reading may be, in degrees. The grid has no
# value for cells on land, and harbours and fjords are often in one.
SEARCH_RADIUS = 1.0
# Beyond this distance the sea is no longer obviously the water of a place, in km.
FAR_SEA_KM = 25
# NOAA has values for the largest lakes only. In smaller ones it repeats the sea
# beside them, so a lake has to be this long, in degrees.
MIN_NOAA_LAKE_SIZE = 1.0
# Requests to NOAA at the same time: readings, and the history behind them.
NOAA_READINGS_AT_ONCE = 2
NOAA_HISTORY_AT_ONCE = 1
# Open-Meteo refused one of eleven requests at the same time.
OPEN_METEO_AT_ONCE = 3
# Seconds NOAA is left alone after it could not be reached while Open-Meteo could.
# Every place would otherwise wait for its own timeout.
NOAA_PAUSE = 600
# Seconds NOAA or Open-Meteo is skipped after a timeout: for the places already in the queue, as
# Home Assistant's start would otherwise wait for one timeout after the other. Over
# before a failed setup is retried, so that a slow network start is not an outage.
TIMEOUT_PAUSE = 3
# How long NOAA's last readings stand in for new ones, before Open-Meteo does: it
# measures differently, so the sensor should not jump with every short outage. They
# stay for longer where Open-Meteo has nothing, such as in parts of the Great Lakes.
NOAA_KEEP = timedelta(days=1)
# Seconds between two place searches: Nominatim allows one a second.
SEARCH_PAUSE = 1.1
# The outermost cell centres; the server rejects a request beyond them.
MAX_LATITUDE = 89.875
MAX_LONGITUDE = 179.875

# South, north, west and east of the lakes Alplakes knows.
ALPLAKES_AREA = (44.5, 53.0, 5.0, 16.5)
# Seconds between two requests for the history.
ALPLAKES_PAUSE = 3
# Lakes whose model has another name; of a divided lake, its main basin.
ALPLAKES_MODELS = {
    "ageri": "aegeri",
    "alpnachersee": "lucernealpnachersee",
    "constance": "upperconstance",
    "lucerne": "lucernekreuztrichterandvitznauerbecken",
    "lugano": "upperlugano",
    "zurich": "lowerzurich",
}

# How far a town may be from the shore of its Alplakes lake, in km. A lake itself
# has to be inside the outline, but for the drawing's accuracy.
ALPLAKES_SHORE_KM = 3
ALPLAKES_LAKE_KM = 0.5

# Over water, the model repeats the surface temperature at every soil depth. The
# largest difference that is still rounding.
SAME_TEMPERATURE = 0.11
# Above this height, in metres, the model is several degrees off (Titicaca).
MAX_LAKE_ELEVATION = 2000
# The points tried around a town, in degrees. Fine enough for a narrow lake.
OPEN_METEO_STEPS = (-0.1, -0.05, 0, 0.05, 0.1)
# The points tried around a place at the sea; none is further than FAR_SEA_KM.
OPEN_METEO_SEA_STEPS = (-0.15, 0, 0.15)
SEA_SURFACE = "sea_surface_temperature"
# What the sensors for waves and current show, and the attributes with it.
SEA_STATE = {
    "waves": {
        "value": "wave_height",
        "direction": "wave_direction",
        "period": "wave_period",
    },
    "current": {
        "value": "ocean_current_velocity",
        "direction": "ocean_current_direction",
    },
}

# From this share of ice on, a cell counts as covered. The usual limit for maps.
ICE_SHARE = 0.15
# Lakes warmer than this, in °C at 1 m depth, are not asked about ice.
ICE_POSSIBLE = 5.0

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

    def __init__(
        self,
        message: str,
        retry_after: float | None = None,
        status: int | None = None,
    ) -> None:
        """Keep the wait the setup retry should honour and the HTTP status."""
        super().__init__(message)
        self.retry_after = retry_after
        self.status = status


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
    ice: bool = False


class Place(NamedTuple):
    """One result of the place search."""

    name: str
    area: str
    country: str
    latitude: float
    longitude: float
    # South, north, west and east of a lake; None for anything else.
    lake: tuple[float, float, float, float] | None = None

    @property
    def is_lake(self) -> bool:
        """Tell a lake from a town or beach."""
        return self.lake is not None

    @property
    def display_name(self) -> str:
        """Return the name with area and country: "Barcelona (Catalonia, Spain)"."""
        qualifier = ", ".join(part for part in (self.area, self.country) if part)
        return f"{self.name} ({qualifier})" if qualifier else self.name


def _years_before(day: date, years: int) -> date:
    """Return the same calendar day in an earlier year."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # 29 February
        return day.replace(year=day.year - years, day=28)


def _average(values: list[float]) -> dict[str, float]:
    """Return low, high and mean, or nothing without values."""
    if not values:
        return {}
    return {"min": min(values), "max": max(values), "avg": fmean(values)}


def distance_km(
    latitude: float, longitude: float, to_latitude: float, to_longitude: float
) -> float:
    """Return the distance of two points not far from each other."""
    return 111 * math.hypot(
        to_latitude - latitude,
        (to_longitude - longitude) * math.cos(math.radians(latitude)),
    )


def is_far_sea(
    latitude: float,
    longitude: float,
    water: Mapping[str, Any],
    limit_km: float = FAR_SEA_KM,
) -> bool:
    """Tell whether a place would get the sea from further away than one expects."""
    return (
        water.get(CONF_SOURCE) in (None, SOURCE_OPEN_METEO_SEA)
        and distance_km(
            latitude, longitude, water[CONF_LATITUDE], water[CONF_LONGITUDE]
        )
        > limit_km
    )


def _km_to_outline(
    latitude: float, longitude: float, outline: list[list[float]]
) -> float:
    """Return the distance to the shore of a lake, or 0 inside it."""
    scale = 111 * math.cos(math.radians(latitude))
    points = [
        ((lon - longitude) * scale, (lat - latitude) * 111) for lon, lat, *_ in outline
    ]
    nearest = math.inf
    inside = False
    for (x1, y1), (x2, y2) in pairwise(points):
        dx, dy = x2 - x1, y2 - y1
        length = dx * dx + dy * dy
        along = max(0, min(1, -(x1 * dx + y1 * dy) / length)) if length else 0
        nearest = min(nearest, math.hypot(x1 + along * dx, y1 + along * dy))
        if (y1 > 0) != (y2 > 0) and x1 - y1 * dx / dy > 0:
            inside = not inside
    return 0 if inside else nearest


def _nearest_outline(text: str, latitude: float, longitude: float) -> tuple[float, str]:
    """Return the distance and key of the lake with the nearest shore."""
    return min(
        (
            _km_to_outline(latitude, longitude, feature["geometry"]["coordinates"][0]),
            feature["properties"]["key"],
        )
        for feature in json.loads(text)["features"]
    )


def _daily_means(times: list[str], values: list[float | None]) -> dict[date, float]:
    """Return the means of the last 30 times 24 hours of an hourly Open-Meteo series.

    Not of calendar days: the few hours of a day that has just begun are colder or
    warmer than a whole day, which would look like a change since yesterday.
    """
    now = datetime.now(UTC)
    days: dict[date, list[float]] = {}
    for hour, value in zip(times, values, strict=True):
        ago = (now - datetime.fromisoformat(hour).replace(tzinfo=UTC)).days
        if value is not None and 0 <= ago < CHART_DAYS:
            days.setdefault(now.date() - timedelta(days=ago), []).append(value)
    return {day: fmean(hours) for day, hours in days.items()}


def _is_water(hourly: dict[str, list[float | None]]) -> bool:
    """Tell water from land in an Open-Meteo answer."""
    pairs = [
        (surface, deep)
        for surface, deep in zip(
            hourly["surface_temperature"], hourly["soil_temperature_54cm"], strict=True
        )
        if surface is not None and deep is not None
    ]
    return bool(pairs) and all(
        abs(surface - deep) <= SAME_TEMPERATURE for surface, deep in pairs
    )


class SeaTemperatureAPI:
    """API to fetch sea temperature data."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the API."""
        self.hass = hass
        self._headers = {"User-Agent": DEFAULT_USER_AGENT}
        self._noaa_average: tuple[date, dict[str, float]] | None = None
        # NOAA's last readings, as JSON: the coordinator keeps them over a restart.
        self.noaa_days: dict[str, Any] | None = None
        # Whether there is ice on the water; None where the source does not say.
        self._ice: bool | None = None
        # None where Alplakes has no value for a day.
        self._lake_history: dict[date, float | None] = {}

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
                f"Error fetching {url}: {str(err) or type(err).__name__}",
                _retry_after(err),
                getattr(err, "status", None),
            ) from err

    async def _get_open_meteo(self, url: str, params: Mapping[str, Any]) -> str:
        """Fetch from Open-Meteo, a few places at a time."""
        queue = self.hass.data.setdefault(DOMAIN, {}).setdefault(
            "open_meteo_queue", asyncio.Semaphore(OPEN_METEO_AT_ONCE)
        )
        shared = self.hass.data[DOMAIN]
        async with queue:
            if time.monotonic() < shared.get("open_meteo_next", 0):
                raise SeaTemperatureError("Open-Meteo did not answer a moment ago")
            try:
                return await self._get(f"{url}?{urlencode(params)}")
            except SeaTemperatureError as err:
                if isinstance(err.__cause__, TimeoutError):
                    shared["open_meteo_next"] = time.monotonic() + TIMEOUT_PAUSE
                raise

    async def _query(
        self, dataset: str, days: str, latitude: str, longitude: str
    ) -> list[Reading]:
        """Return the readings of a grid section, leaving out cells without one.

        NOAA refuses a client that asks too much at once, which twenty places do
        after a restart. The history has its own queue, so that no reading waits
        behind it.
        """
        history = dataset == DATASET_HISTORY
        queue = self.hass.data.setdefault(DOMAIN, {}).setdefault(
            dataset,
            asyncio.Semaphore(
                NOAA_HISTORY_AT_ONCE if history else NOAA_READINGS_AT_ONCE
            ),
        )
        section = f"[{days}][0][{latitude}][{longitude}]"
        async with queue:
            if time.monotonic() < self.hass.data[DOMAIN].get("noaa_next", 0):
                raise SeaTemperatureError("NOAA could not be reached a moment ago")
            try:
                text = await self._get(
                    f"{ERDDAP_URL}/{dataset}.json?sst{section}"
                    + ("" if history else f",ice{section}")
                )
            except SeaTemperatureError as err:
                # The history is slow by nature, which says nothing about readings.
                if not history and isinstance(err.__cause__, TimeoutError):
                    self.hass.data[DOMAIN]["noaa_next"] = max(
                        self.hass.data[DOMAIN].get("noaa_next", 0),
                        time.monotonic() + TIMEOUT_PAUSE,
                    )
                raise
        try:
            return [
                Reading(
                    date.fromisoformat(day[:10]),
                    lat,
                    lon,
                    float(sst),
                    # Empty where there is none.
                    any(share is not None and share >= ICE_SHARE for share in ice),
                )
                for day, _depth, lat, lon, sst, *ice in json.loads(text)["table"][
                    "rows"
                ]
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
            "extratags": 1,
            "limit": 20,
            "accept-language": self.hass.config.language,
        }
        # Several entries may search at once after an upgrade.
        shared = self.hass.data.setdefault(DOMAIN, {})
        async with shared.setdefault("search_queue", asyncio.Lock()):
            await asyncio.sleep(shared.get("search_next", 0) - time.monotonic())
            try:
                text = await self._get(f"{SEARCH_URL}?{urlencode(params)}")
            finally:
                shared["search_next"] = time.monotonic() + SEARCH_PAUSE
        places: list[Place] = []
        try:
            # No layer in the request: it would leave out islands.
            found = json.loads(text)
            # Lakes that are dry most of the time, such as Lake Eyre. The model has
            # water there, so other places in them have to go as well.
            dry = [
                [float(edge) for edge in item["boundingbox"]]
                for item in found
                if (item.get("extratags") or {}).get("intermittent") == "yes"
            ]
            items = [
                item
                for item in found
                if item.get("category") in _PLACE_CATEGORIES
                and not any(
                    south <= float(item["lat"]) <= north
                    and west <= float(item["lon"]) <= east
                    for south, north, west, east in dry
                )
            ]
            items.sort(key=lambda item: item.get("addresstype") in _REGION_TYPES)
            for item in items:
                address = item.get("address", {})
                # Some have several types, such as "lake, sinkhole".
                types = re.split(r"[^a-z]+", item.get("type", ""))
                place = Place(
                    item["name"],
                    address.get("state") or address.get("county") or "",
                    address.get("country") or "",
                    float(item["lat"]),
                    float(item["lon"]),
                    None
                    if _LAKE_TYPES.isdisjoint(types)
                    else tuple(float(edge) for edge in item["boundingbox"]),
                )
                # A town is often listed twice, as a place and as a municipality.
                if place.name and not any(
                    place[:3] == other[:3]
                    and place.is_lake == other.is_lake
                    and abs(place.latitude - other.latitude) < 0.25
                    and abs(place.longitude - other.longitude) < 0.25
                    for other in places
                ):
                    places.append(place)
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from the place search: {err}"
            ) from err
        return places[:10]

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

    async def find_water(
        self,
        latitude: float,
        longitude: float,
        lake: tuple[float, float, float, float] | None = None,
        coast: bool = True,
    ) -> dict[str, Any] | None:
        """Return the entry data that says where to read the water at a place.

        ``lake`` is the extent of the lake if the place is one. ``coast=False`` is
        for a town that is known not to be at the sea.
        """
        failed: SeaTemperatureError | None = None

        south, north, west, east = ALPLAKES_AREA
        if south <= latitude <= north and west <= longitude <= east:
            try:
                if water := await self._find_alpine_lake(
                    latitude, longitude, lake is not None
                ):
                    return water
            except SeaTemperatureError as err:
                # The place may be on a coast, which does not need Alplakes.
                failed = err

        sea = water = no_noaa = None
        try:
            if lake is not None:
                if max(lake[1] - lake[0], lake[3] - lake[2]) >= MIN_NOAA_LAKE_SIZE:
                    sea = await self.find_sea_cell(latitude, longitude, 0)
            else:
                # A town at one of the largest lakes is no coast, but its cell has one.
                sea = await self.find_sea_cell(
                    latitude, longitude, SEARCH_RADIUS if coast else 0
                )
        except SeaTemperatureError as err:
            no_noaa = err
            # A lake must not become the sea beside it.
            if lake is None and coast:
                water = await self._find_other_sea(latitude, longitude, err)
        if sea:
            water = {CONF_LATITUDE: sea[0], CONF_LONGITUDE: sea[1]}
        if water and not is_far_sea(latitude, longitude, water):
            return water
        # Without the outlines, other water may stand in for a lake right here.
        if failed is not None:
            raise failed
        # Water right at the place is better than a sea far away.
        water = await self._find_model_water(latitude, longitude, lake) or water
        if water is None and no_noaa is not None:
            raise no_noaa
        return water

    async def _find_other_sea(
        self, latitude: float, longitude: float, failed: SeaTemperatureError
    ) -> dict[str, Any] | None:
        """Return the nearest sea Open-Meteo knows, while NOAA does not answer."""
        try:
            nearest = await self._ask_nearest_sea(latitude, longitude, 0, failed)
        except SeaTemperatureError as err:
            _LOGGER.debug("Open-Meteo has no answer either: %s", err)
            return None
        if nearest is None:
            return None
        return {
            CONF_SOURCE: SOURCE_OPEN_METEO_SEA,
            CONF_LATITUDE: round(nearest["latitude"], 4),
            CONF_LONGITUDE: round(nearest["longitude"], 4),
        }

    async def _ask_nearest_sea(
        self,
        latitude: float,
        longitude: float,
        past_days: int,
        failed: SeaTemperatureError | None = None,
    ) -> dict[str, Any] | None:
        """Return Open-Meteo's answer for the nearest cell around that has values."""
        points = [
            (
                round(max(-MAX_LATITUDE, min(MAX_LATITUDE, latitude + north)), 4),
                round(max(-MAX_LONGITUDE, min(MAX_LONGITUDE, longitude + east)), 4),
            )
            for north in OPEN_METEO_SEA_STEPS
            for east in OPEN_METEO_SEA_STEPS
        ]

        def distance(answer: dict[str, Any]) -> float:
            # The answer is for the nearest sea cell, which can be off the point.
            return distance_km(
                latitude, longitude, answer["latitude"], answer["longitude"]
            )

        return min(
            (
                answer
                for answer in await self._ask_sea(points, past_days, failed)
                if any(value is not None for value in answer["hourly"][SEA_SURFACE])
                and distance(answer) <= FAR_SEA_KM
            ),
            key=distance,
            default=None,
        )

    async def _ask_sea(
        self,
        points: list[tuple[float, float]],
        past_days: int,
        failed: SeaTemperatureError | None = None,
    ) -> list[dict[str, Any]]:
        """Return Open-Meteo's sea temperatures for each point.

        ``failed`` is NOAA's error, if that is why Open-Meteo is asked.
        """
        params = {
            "latitude": ",".join(str(point[0]) for point in points),
            "longitude": ",".join(str(point[1]) for point in points),
            "hourly": SEA_SURFACE,
            "past_days": past_days,
            "forecast_days": 1,
        }
        text = await self._get_open_meteo(OPEN_METEO_SEA_URL, params)
        try:
            answers = json.loads(text)
            # A single point comes without the list around it.
            answers = answers if isinstance(answers, list) else [answers]
            for answer in answers:
                if len(answer["hourly"]["time"]) != len(answer["hourly"][SEA_SURFACE]):
                    raise ValueError("columns of different length")
                float(answer["latitude"]), float(answer["longitude"])
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from Open-Meteo: {err}", SITE_ERROR_RETRY_AFTER
            ) from err
        # The network is fine, so it is NOAA. An answer with an error is no timeout.
        if failed is not None and isinstance(
            failed.__cause__, (aiohttp.ClientConnectionError, TimeoutError)
        ):
            self.hass.data.setdefault(DOMAIN, {})["noaa_next"] = (
                time.monotonic() + NOAA_PAUSE
            )
        return answers

    async def _get_sea_days(
        self,
        latitude: float,
        longitude: float,
        failed: SeaTemperatureError | None = None,
    ) -> dict[date, float]:
        """Return the daily means of the sea at an Open-Meteo point."""
        (answer,) = await self._ask_sea([(latitude, longitude)], CHART_DAYS, failed)
        days = _daily_means(answer["hourly"]["time"], answer["hourly"][SEA_SURFACE])
        # A stored point can lie between two cells after Open-Meteo moved its grid,
        # and get the empty one. NOAA's cells are left out: one may be a lake,
        # which must not become the sea beside it.
        if not days and failed is None:
            answer = await self._ask_nearest_sea(latitude, longitude, CHART_DAYS)
            if answer:
                return _daily_means(
                    answer["hourly"]["time"], answer["hourly"][SEA_SURFACE]
                )
        return days

    async def _get_noaa_days(
        self, latitude: float, longitude: float
    ) -> tuple[dict[date, float], str | None]:
        """Return NOAA's last 30 days, or a stand-in and the source of that."""
        try:
            readings = await self._query(
                DATASET_RECENT,
                f"last-{CHART_DAYS - 1}:last",
                f"({latitude})",
                f"({longitude})",
            )
        except SeaTemperatureError as err:
            kept = self.noaa_days
            if (
                not kept
                or datetime.now(UTC) - datetime.fromisoformat(kept["read"]) >= NOAA_KEEP
            ):
                try:
                    days, source = await self._get_stand_in(latitude, longitude, err)
                except SeaTemperatureError as other:
                    _LOGGER.debug("Open-Meteo has no answer either: %s", other)
                    days = {}
                if days:
                    # Or one failed request would bring back days that are long over.
                    self.noaa_days = None
                    return days, source
                if not kept:
                    raise
            self._ice = kept["ice"]
            return {
                date.fromisoformat(day): value for day, value in kept["days"].items()
            }, None
        days = {reading.day: reading.celsius for reading in readings}
        self._ice = bool(readings) and max(readings).ice
        if days:
            self.noaa_days = {
                "read": datetime.now(UTC).isoformat(),
                "days": {day.isoformat(): value for day, value in days.items()},
                "ice": self._ice,
            }
        return days, None

    async def _get_stand_in(
        self, latitude: float, longitude: float, failed: SeaTemperatureError
    ) -> tuple[dict[date, float], str | None]:
        """Return the days of Open-Meteo at a NOAA cell and which model they are from."""
        if days := await self._get_sea_days(latitude, longitude, failed):
            return days, SOURCE_OPEN_METEO_SEA
        # The marine model has no temperature for the largest lakes, the lake model
        # has one for parts of them. The search counts as 25 requests, so its result is
        # shared: a failed setup is retried every few minutes, with a new object.
        lakes = self.hass.data[DOMAIN].setdefault("stand_in_lakes", {})
        cell = (latitude, longitude)
        if cell not in lakes:
            lakes[cell] = await self._find_model_water(latitude, longitude, None)
        if (lake := lakes[cell]) is None:
            return {}, None
        return await self._get_model_days(
            lake[CONF_LATITUDE], lake[CONF_LONGITUDE]
        ), SOURCE_OPEN_METEO

    async def _find_alpine_lake(
        self, latitude: float, longitude: float, is_lake: bool
    ) -> dict[str, Any] | None:
        """Return the Alplakes lake a place is at, going by the shorelines."""
        text = await self._get(ALPLAKES_OUTLINES_URL)
        try:
            # 400 kB and 100,000 points: too much for the event loop.
            distance, key = await self.hass.async_add_executor_job(
                _nearest_outline, text, latitude, longitude
            )
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(f"Unexpected Alplakes outlines: {err}") from err

        if distance > (ALPLAKES_LAKE_KM if is_lake else ALPLAKES_SHORE_KM):
            return None
        return {
            CONF_SOURCE: SOURCE_ALPLAKES,
            CONF_LAKE: ALPLAKES_MODELS.get(key, key),
            CONF_LATITUDE: round(latitude, 2),
            CONF_LONGITUDE: round(longitude, 2),
        }

    async def get_lake_names(self, lake: str) -> dict[str, str]:
        """Return what an Alplakes lake is called, by language."""
        # The names are those of the whole lake, not of the model's basin.
        key = next(
            (key for key, model in ALPLAKES_MODELS.items() if model == lake), lake
        )
        text = await self._get(ALPLAKES_LAKES_URL)
        try:
            names = next(
                (item["name"] for item in json.loads(text) if item["key"] == key),
                # Steinsee is not in the list.
                {"EN": key.capitalize()},
            )
            return {language: name.strip() for language, name in names.items()}
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(f"Unexpected Alplakes lakes: {err}") from err

    async def _find_model_water(
        self,
        latitude: float,
        longitude: float,
        lake: tuple[float, float, float, float] | None,
    ) -> dict[str, Any] | None:
        """Return the nearest Open-Meteo point that is water: in the lake, if given."""
        if lake is not None:
            south, north, west, east = lake
            points = [
                (
                    round(south + (north - south) * row / 6, 4),
                    round(west + (east - west) * column / 6, 4),
                )
                for row in range(1, 6)
                for column in range(1, 6)
            ]
        else:
            points = [
                (round(latitude + north, 4), round(longitude + east, 4))
                for north in OPEN_METEO_STEPS
                for east in OPEN_METEO_STEPS
            ]
        points.sort(key=lambda p: distance_km(latitude, longitude, *p))
        for point, answer in zip(
            points, await self._ask_model(points, past_days=1), strict=True
        ):
            # The model answers for its grid cell, which may lie outside the lake.
            if lake is not None and not (
                south <= answer["latitude"] <= north
                and west <= answer["longitude"] <= east
            ):
                continue
            if not _is_water(answer["hourly"]):
                continue
            if await self._get_elevation(*point) > MAX_LAKE_ELEVATION:
                return None
            return {
                CONF_SOURCE: SOURCE_OPEN_METEO,
                CONF_LATITUDE: point[0],
                CONF_LONGITUDE: point[1],
            }
        return None

    async def _get_elevation(self, latitude: float, longitude: float) -> float:
        """Return the height of a point in metres."""
        text = await self._get_open_meteo(
            OPEN_METEO_ELEVATION_URL, {"latitude": latitude, "longitude": longitude}
        )
        try:
            return float(json.loads(text)["elevation"][0])
        except (IndexError, KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from Open-Meteo: {err}"
            ) from err

    async def _ask_model(
        self, points: list[tuple[float, float]], past_days: int
    ) -> list[dict[str, Any]]:
        """Return Open-Meteo's answer for each point."""
        params = {
            "latitude": ",".join(str(point[0]) for point in points),
            "longitude": ",".join(str(point[1]) for point in points),
            # Keeps it from correcting the water for the height of the place, which
            # made Lake Victoria 7 degrees colder.
            "elevation": ",".join(["nan"] * len(points)),
            "hourly": "surface_temperature,soil_temperature_54cm",
            "models": "icon_seamless",
            "past_days": past_days,
            "forecast_days": 1,
        }
        text = await self._get_open_meteo(OPEN_METEO_URL, params)
        try:
            answers = json.loads(text)
            # A single point comes without the list around it.
            answers = answers if isinstance(answers, list) else [answers]
            for answer in answers:
                hourly = answer["hourly"]
                if not (
                    len(hourly["time"])
                    == len(hourly["surface_temperature"])
                    == len(hourly["soil_temperature_54cm"])
                ):
                    raise ValueError("columns of different length")
                float(answer["latitude"]), float(answer["longitude"])
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from Open-Meteo: {err}", SITE_ERROR_RETRY_AFTER
            ) from err
        return answers

    async def find_sea_cell(
        self, latitude: float, longitude: float, radius: float = SEARCH_RADIUS
    ) -> tuple[float, float] | None:
        """Return the centre of the nearest grid cell that has a sea temperature.

        A radius of 0 asks for the cell at the point only; a range of any size
        would include its neighbours.
        """

        def around(value: float, limit: float) -> str:
            if not radius:
                return f"({max(-limit, min(limit, value))})"
            low = max(-limit, min(limit, value - radius))
            high = max(-limit, min(limit, value + radius))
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

    async def get_temperatures(self, entry_data: Mapping[str, Any]) -> dict[str, Any]:
        """Fetch the readings of the water an entry points at."""
        latitude, longitude = entry_data[CONF_LATITUDE], entry_data[CONF_LONGITUDE]
        source = entry_data.get(CONF_SOURCE)
        self._ice = None
        if source == SOURCE_ALPLAKES:
            by_day = await self._get_alplakes_days(
                entry_data[CONF_LAKE],
                datetime.now(UTC) - timedelta(days=CHART_DAYS - 1),
                datetime.now(UTC),
            )
            if by_day:
                self._ice = await self._has_lake_ice(
                    entry_data[CONF_LAKE], by_day[max(by_day)]
                )
        elif source == SOURCE_OPEN_METEO:
            by_day = await self._get_model_days(latitude, longitude)
        elif source == SOURCE_OPEN_METEO_SEA:
            by_day = await self._get_sea_days(latitude, longitude)
        else:
            by_day, source = await self._get_noaa_days(latitude, longitude)
        if not by_day:
            return {}

        by_day = {day: round(value, 2) for day, value in by_day.items()}
        latest = max(by_day)
        sst: dict[str, Any] = {"today": by_day[latest]}
        for key, ago in (("yesterday", 1), ("last_week", 7)):
            value = by_day.get(latest - timedelta(days=ago))
            if value is not None:
                sst[key] = value

        # NOAA's average does not go with readings from elsewhere.
        average = self.average({**entry_data, CONF_SOURCE: source}, latest)
        if average:
            sst["average"] = average

        return {
            "date": latest.isoformat(),
            "source": source,
            "ice": self._ice,
            "sst": sst,
            "charts": {
                "last_thirty": {
                    "labels": [day.isoformat() for day in by_day],
                    "series": list(by_day.values()),
                }
            },
        }

    async def get_sea_state(self, entry_data: Mapping[str, Any]) -> dict[str, Any]:
        """Return the waves and the current at sea, each only where there is a model."""
        params = {
            "latitude": entry_data[CONF_LATITUDE],
            "longitude": entry_data[CONF_LONGITUDE],
            "current": ",".join(
                name for fields in SEA_STATE.values() for name in fields.values()
            ),
        }
        text = await self._get_open_meteo(OPEN_METEO_SEA_URL, params)
        try:
            current = json.loads(text)["current"]
            # In UTC, but without saying so.
            asked = datetime.fromisoformat(current["time"]).replace(tzinfo=UTC)
            return {
                key: {field: current[name] for field, name in fields.items()}
                | {"time": asked.isoformat()}
                for key, fields in SEA_STATE.items()
                if current[fields["value"]] is not None
            }
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from Open-Meteo: {err}"
            ) from err

    async def get_air(self, entry_data: Mapping[str, Any]) -> dict[str, Any]:
        """Return the air temperature, in the form of the sea state."""
        params = {
            "latitude": entry_data[CONF_LATITUDE],
            "longitude": entry_data[CONF_LONGITUDE],
            "current": "temperature_2m",
        }
        text = await self._get_open_meteo(OPEN_METEO_URL, params)
        try:
            current = json.loads(text)["current"]
            if current["temperature_2m"] is None:
                return {}
            asked = datetime.fromisoformat(current["time"]).replace(tzinfo=UTC)
            return {
                "air": {"value": current["temperature_2m"], "time": asked.isoformat()}
            }
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from Open-Meteo: {err}"
            ) from err

    async def _has_lake_ice(self, lake: str, celsius: float) -> bool | None:
        """Tell whether an Alplakes lake has ice, or None if that is not known."""
        if celsius > ICE_POSSIBLE:
            return False
        now = datetime.now(UTC)
        try:
            thickness = await self._get_alplakes_days(
                lake, now - timedelta(days=1), now, "TotalIceH"
            )
        except SeaTemperatureError as err:
            _LOGGER.debug("No ice data: %s", err)
            return None
        return thickness[max(thickness)] > 0 if thickness else None

    async def _get_alplakes_days(
        self, lake: str, start: datetime, end: datetime, variable: str = "T"
    ) -> dict[date, float]:
        """Return the daily means of a lake: at 1 m depth, or its ice in metres."""
        text = await self._get(
            f"{ALPLAKES_POINT_URL}/{lake}/{start:%Y%m%d}0000/{end:%Y%m%d%H%M}/1"
            f"?resample=daily&variables={variable}"
        )
        try:
            answer = json.loads(text)
            return {
                date.fromisoformat(day[:10]): float(value)
                for day, value in zip(
                    answer["time"], answer["variables"][variable]["data"], strict=True
                )
                if value is not None
            }
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from Alplakes: {err}", SITE_ERROR_RETRY_AFTER
            ) from err

    async def _get_model_days(
        self, latitude: float, longitude: float
    ) -> dict[date, float]:
        """Return the daily means of an Open-Meteo point until now."""
        (answer,) = await self._ask_model([(latitude, longitude)], CHART_DAYS)
        days = _daily_means(
            answer["hourly"]["time"], answer["hourly"]["surface_temperature"]
        )
        # Fresh water is never below 0 °C; the model then reports its ice.
        self._ice = bool(days) and days[max(days)] < 0
        return {day: max(0.0, mean) for day, mean in days.items()}

    async def load_history(self, entry_data: Mapping[str, Any], day: date) -> None:
        """Load what the 10-year average of a day needs."""
        source = entry_data.get(CONF_SOURCE)
        if source == SOURCE_ALPLAKES:
            await self._load_alplakes_history(entry_data[CONF_LAKE], day)
        elif source is None and (
            self._noaa_average is None or self._noaa_average[0] != day
        ):
            values = await self._get_noaa_history(
                day, entry_data[CONF_LATITUDE], entry_data[CONF_LONGITUDE]
            )
            self._noaa_average = (day, _average(values))

    def average(self, entry_data: Mapping[str, Any], day: date) -> dict[str, float]:
        """Return the 10-year average of a day, or nothing until it is loaded.

        Open-Meteo does not go back ten years.
        """
        source = entry_data.get(CONF_SOURCE)
        if source == SOURCE_ALPLAKES:
            return self._alplakes_average(day)
        if source is None and self._noaa_average and self._noaa_average[0] == day:
            return self._noaa_average[1]
        return {}

    async def _load_alplakes_history(self, lake: str, day: date) -> None:
        """Load this calendar day and the 29 after it for each of the last 10 years.

        Alplakes limits how often it is asked, so all lakes share one queue with
        pauses. What was loaded before an error is kept for the next try.
        """
        queue = self.hass.data.setdefault(DOMAIN, {}).setdefault(
            "alplakes_queue", asyncio.Lock()
        )
        for years in range(1, AVERAGE_YEARS + 1):
            past = _years_before(day, years)
            if past in self._lake_history:
                continue
            start = datetime.combine(past, datetime.min.time())
            async with queue:
                try:
                    days = await self._get_alplakes_days(
                        lake, start, start + timedelta(days=29, hours=23)
                    )
                except SeaTemperatureError as err:
                    # The simulation of some lakes starts later than others.
                    if err.status not in (400, 404):
                        raise
                    days = {}
                for ahead in range(30):
                    self._lake_history[past + timedelta(days=ahead)] = days.get(
                        past + timedelta(days=ahead)
                    )
                await asyncio.sleep(ALPLAKES_PAUSE)

    def _alplakes_average(self, day: date) -> dict[str, float]:
        """Return the 10-year average of a day, or nothing while years are missing."""
        pasts = [_years_before(day, years) for years in range(1, AVERAGE_YEARS + 1)]
        if any(past not in self._lake_history for past in pasts):
            return {}
        return _average(
            [value for past in pasts if (value := self._lake_history[past]) is not None]
        )

    async def _get_noaa_history(
        self, day: date, latitude: float, longitude: float
    ) -> list[float]:
        """Return this calendar day in the last 10 years.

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

        return values
