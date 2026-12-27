from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from statistics import fmean
from typing import Any, NamedTuple
from urllib.parse import urlencode

import aiohttp
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    ALPLAKES_LIST_URL,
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
    OPEN_METEO_URL,
    SEARCH_URL,
    SOURCE_ALPLAKES,
    SOURCE_OPEN_METEO,
)
from .parser import validate_location_path

_LOGGER = logging.getLogger(__name__)

_COORDINATES_RE = re.compile(
    r'"latitude":\s*(-?\d+(?:\.\d+)?),\s*"longitude":\s*(-?\d+(?:\.\d+)?)'
)

# How far from the chosen point a sea reading may be, in degrees. The grid has no
# value for cells on land, and harbours and fjords are often in one.
SEARCH_RADIUS = 1.0
# A lake must not get the temperature of a coast nearby: only the cell it is in counts.
LAKE_SEARCH_RADIUS = 0.125
# The outermost cell centres; the server rejects a request beyond them.
MAX_LATITUDE = 89.875
MAX_LONGITUDE = 179.875

# South, north, west and east of the lakes Alplakes knows.
ALPLAKES_AREA = (44.5, 49.0, 5.0, 16.5)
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

# Water hardly changes over a day, land does: the largest mean daily swing, in
# degrees, at which an Open-Meteo grid cell counts as a lake.
MAX_LAKE_SWING = 1.5
# Melting snow stays just as calm, at 0 °C: colder water cannot be told from it.
MIN_LAKE_MEAN = 1.0
# The points tried around a place, in degrees. Fine enough for a narrow lake.
OPEN_METEO_STEPS = (-0.1, -0.05, 0, 0.05, 0.1)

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
    is_lake: bool = False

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


def _average(values: list[float]) -> dict[str, float]:
    """Return low, high and mean, or nothing without values."""
    if not values:
        return {}
    return {"min": min(values), "max": max(values), "avg": fmean(values)}


class SeaTemperatureAPI:
    """API to fetch sea temperature data."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the API."""
        self.hass = hass
        self._headers = {"User-Agent": DEFAULT_USER_AGENT}
        self._averages: tuple[date, dict[str, float]] | None = None
        self._lake_history: dict[date, float] = {}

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
                    item.get("type") in ("lake", "reservoir", "water"),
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

    async def find_water(
        self, latitude: float, longitude: float, is_lake: bool = False
    ) -> dict[str, Any] | None:
        """Return the entry data that says where to read the water at a place."""
        failed: SeaTemperatureError | None = None

        south, north, west, east = ALPLAKES_AREA
        if south <= latitude <= north and west <= longitude <= east:
            try:
                if lake := await self._find_alpine_lake(latitude, longitude):
                    return lake
            except SeaTemperatureError as err:
                # The place may be on a coast, which does not need Alplakes.
                failed = err

        cell = await self.find_sea_cell(
            latitude, longitude, LAKE_SEARCH_RADIUS if is_lake else SEARCH_RADIUS
        )
        if cell is not None:
            return {CONF_LATITUDE: cell[0], CONF_LONGITUDE: cell[1]}
        if failed is not None:
            raise failed
        return await self._find_model_lake(latitude, longitude)

    async def _find_alpine_lake(
        self, latitude: float, longitude: float
    ) -> dict[str, Any] | None:
        """Return the Alplakes lake a place is at.

        The list has only the centre and the area of a lake. Lakes in the Alps are
        long, so a shore can be four radii of a round lake of that area away.
        """
        nearest: tuple[float, dict[str, Any]] | None = None
        try:
            for lake in json.loads(await self._get(ALPLAKES_LIST_URL)):
                if "1D" not in lake["filters"]:
                    continue
                kilometres = 111 * math.hypot(
                    lake["latitude"] - latitude,
                    (lake["longitude"] - longitude) * math.cos(math.radians(latitude)),
                )
                reach = 4 * math.sqrt(lake["area"] / math.pi) + 2
                share = kilometres / reach
                if share <= 1 and (nearest is None or share < nearest[0]):
                    nearest = (share, lake)
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(f"Unexpected Alplakes list: {err}") from err

        if nearest is None:
            return None
        lake = nearest[1]
        return {
            CONF_SOURCE: SOURCE_ALPLAKES,
            CONF_LAKE: ALPLAKES_MODELS.get(lake["key"], lake["key"]),
            CONF_LATITUDE: lake["latitude"],
            CONF_LONGITUDE: lake["longitude"],
        }

    async def _find_model_lake(
        self, latitude: float, longitude: float
    ) -> dict[str, Any] | None:
        """Return the nearest Open-Meteo point that behaves like a lake."""
        points = [
            (round(latitude + north, 4), round(longitude + east, 4))
            for north in OPEN_METEO_STEPS
            for east in OPEN_METEO_STEPS
        ]
        points.sort(key=lambda p: math.hypot(p[0] - latitude, p[1] - longitude))
        for point, days in zip(points, await self._get_model_days(points), strict=True):
            if (
                days
                and fmean(max(hours) - min(hours) for hours in days.values())
                <= MAX_LAKE_SWING
                and fmean(fmean(hours) for hours in days.values()) >= MIN_LAKE_MEAN
            ):
                return {
                    CONF_SOURCE: SOURCE_OPEN_METEO,
                    CONF_LATITUDE: point[0],
                    CONF_LONGITUDE: point[1],
                }
        return None

    async def _get_model_days(
        self, points: list[tuple[float, float]]
    ) -> list[dict[date, list[float]]]:
        """Return the hourly surface temperatures of each point, by day until now."""
        params = {
            "latitude": ",".join(str(point[0]) for point in points),
            "longitude": ",".join(str(point[1]) for point in points),
            "hourly": "surface_temperature",
            "models": "icon_seamless",
            "past_days": CHART_DAYS - 1,
            "forecast_days": 1,
        }
        text = await self._get(f"{OPEN_METEO_URL}?{urlencode(params)}")
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M")
        result = []
        try:
            answers = json.loads(text)
            # A single point comes without the list around it.
            for answer in answers if isinstance(answers, list) else [answers]:
                days: dict[date, list[float]] = {}
                hourly = answer["hourly"]
                for time, value in zip(
                    hourly["time"], hourly["surface_temperature"], strict=True
                ):
                    if value is not None and time <= now:
                        days.setdefault(date.fromisoformat(time[:10]), []).append(value)
                result.append(days)
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from Open-Meteo: {err}", SITE_ERROR_RETRY_AFTER
            ) from err
        return result

    async def find_sea_cell(
        self, latitude: float, longitude: float, radius: float = SEARCH_RADIUS
    ) -> tuple[float, float] | None:
        """Return the centre of the nearest grid cell that has a sea temperature."""

        def around(value: float, limit: float) -> str:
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
        if source == SOURCE_ALPLAKES:
            by_day = await self._get_alplakes_days(
                entry_data[CONF_LAKE],
                datetime.now(UTC) - timedelta(days=CHART_DAYS - 1),
                datetime.now(UTC),
            )
        elif source == SOURCE_OPEN_METEO:
            (days,) = await self._get_model_days([(latitude, longitude)])
            # Fresh water is never below 0 °C; the model then reports its ice.
            by_day = {day: max(0.0, fmean(hours)) for day, hours in days.items()}
        else:
            readings = await self._query(
                DATASET_RECENT,
                f"last-{CHART_DAYS - 1}:last",
                f"({latitude})",
                f"({longitude})",
            )
            by_day = {reading.day: reading.celsius for reading in readings}
        if not by_day:
            return {}

        by_day = {day: round(value, 2) for day, value in by_day.items()}
        latest = max(by_day)
        sst: dict[str, Any] = {"today": by_day[latest]}
        for key, ago in (("yesterday", 1), ("last_week", 7)):
            value = by_day.get(latest - timedelta(days=ago))
            if value is not None:
                sst[key] = value

        if source == SOURCE_ALPLAKES:
            average = self.alplakes_average(latest)
        elif source == SOURCE_OPEN_METEO:
            average = {}  # It does not go back ten years.
        else:
            average = await self._get_noaa_average(latest, latitude, longitude)
        if average:
            sst["average"] = average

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

    async def _get_alplakes_days(
        self, lake: str, start: datetime, end: datetime
    ) -> dict[date, float]:
        """Return the daily means of a lake at 1 m depth."""
        text = await self._get(
            f"{ALPLAKES_POINT_URL}/{lake}/{start:%Y%m%d}0000/{end:%Y%m%d%H%M}/1"
            "?resample=daily"
        )
        try:
            answer = json.loads(text)
            return {
                date.fromisoformat(time[:10]): float(value)
                for time, value in zip(
                    answer["time"], answer["variables"]["T"]["data"], strict=True
                )
                if value is not None
            }
        except (KeyError, TypeError, ValueError) as err:
            raise SeaTemperatureError(
                f"Unexpected answer from Alplakes: {err}", SITE_ERROR_RETRY_AFTER
            ) from err

    async def load_alplakes_history(self, lake: str, day: date) -> None:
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
                self._lake_history |= await self._get_alplakes_days(
                    lake, start, start + timedelta(days=29, hours=23)
                )
                await asyncio.sleep(ALPLAKES_PAUSE)

    def alplakes_average(self, day: date) -> dict[str, float]:
        """Return the 10-year average of a day, or nothing while years are missing."""
        values = [
            self._lake_history[past]
            for years in range(1, AVERAGE_YEARS + 1)
            if (past := _years_before(day, years)) in self._lake_history
        ]
        return _average(values) if len(values) == AVERAGE_YEARS else {}

    async def _get_noaa_average(
        self, day: date, latitude: float, longitude: float
    ) -> dict[str, float]:
        """Return the 10-year average, asking once per day of readings."""
        if self._averages is None or self._averages[0] != day:
            try:
                values = await self._get_noaa_history(day, latitude, longitude)
            except SeaTemperatureError as err:
                # The reading itself is fine; the next refresh asks again.
                _LOGGER.debug("No 10-year average: %s", err)
                return {}
            self._averages = (day, _average(values))
        return self._averages[1]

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
