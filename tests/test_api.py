from __future__ import annotations

import asyncio
import re
import time
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.seatemperatures.api import (
    SeaTemperatureAPI,
    SeaTemperatureError,
    _years_before,
)
from custom_components.seatemperatures.const import (
    ALPLAKES_LAKES_URL,
    ALPLAKES_OUTLINES_URL,
    ALPLAKES_POINT_URL,
    CONF_AREA,
    CONF_COUNTRY,
    CONF_DISPLAY_NAME,
    CONF_LAKE,
    CONF_LAKE_NAMES,
    CONF_PATH,
    CONF_PLACE,
    CONF_SOURCE,
    DATASET_HISTORY,
    DATASET_RECENT,
    DOMAIN,
    LEGACY_BASE_URL,
    OPEN_METEO_ELEVATION_URL,
    OPEN_METEO_SEA_URL,
    OPEN_METEO_URL,
    SEARCH_URL,
    SOURCE_ALPLAKES,
    SOURCE_OPEN_METEO,
    SOURCE_OPEN_METEO_SEA,
)
from custom_components.seatemperatures.parser import validate_location_path

# The originals, which conftest.py replaces.
GET_SEA_STATE = SeaTemperatureAPI.get_sea_state
GET_AIR = SeaTemperatureAPI.get_air
RECENT = re.compile(DATASET_RECENT)
HISTORY = re.compile(DATASET_HISTORY)
PATH = "/europe/germany/island-of-sylt/"
LEGACY_PAGE = '{"@type":"GeoCoordinates","latitude":54.9085342,"longitude":8.3098216}'
LATEST = date(2026, 12, 25)
CELL = {CONF_LATITUDE: 54.875, CONF_LONGITUDE: 8.375}
OUTLINES = re.compile(re.escape(ALPLAKES_OUTLINES_URL))
LAKE_POINT = re.compile(re.escape(ALPLAKES_POINT_URL))
MODEL = re.compile(re.escape(OPEN_METEO_URL))
SEA = re.compile(re.escape(OPEN_METEO_SEA_URL))
ELEVATION = re.compile(re.escape(OPEN_METEO_ELEVATION_URL))


@pytest.fixture(autouse=True)
def _no_card_registration(enable_custom_integrations: None):
    """The card registration in async_setup is not what is under test."""
    with (
        patch("custom_components.seatemperatures.async_setup", return_value=True),
        patch("custom_components.seatemperatures.api.SEARCH_PAUSE", 0),
    ):
        yield


def _table(*rows: tuple[date, float, float, float | None]) -> dict:
    """An ERDDAP answer."""
    return {
        "table": {
            "rows": [
                [f"{day}T12:00:00Z", 0, lat, lon, sst] for day, lat, lon, sst in rows
            ]
        }
    }


def _month(missing: int | None = None) -> dict:
    """30 days up to LATEST, each 0.1 °C colder than the one before."""
    return _table(
        *(
            (LATEST - timedelta(days=ago), 54.875, 8.375, round(4 + ago / 10, 2))
            for ago in range(29, -1, -1)
            if ago != missing
        )
    )


# Sylt itself is land in the grid; the cell to the west is the closest at sea.
CELLS = _table(
    (LATEST, 54.875, 8.125, 5.53),
    (LATEST, 54.875, 8.375, 4.4),
    (LATEST, 54.875, 8.625, None),
    (LATEST, 55.125, 8.375, 4.46),
)
LAND = _table((LATEST, 48.125, 11.625, None))


SEARCH = re.compile(re.escape(SEARCH_URL))


def _found(name: str, lat: str, lon: str, state: str = "Schleswig-Holstein") -> dict:
    """One Nominatim result."""
    return {
        "name": name,
        "lat": lat,
        "lon": lon,
        "category": "boundary",
        "type": "administrative",
        "addresstype": "town",
        "address": {"state": state, "country": "Germany"},
        "boundingbox": ["54.0", "55.0", "8.0", "9.0"],
    }


SYLT = _found("Sylt", "54.8873", "8.3589")


def _urls(aioclient_mock: AiohttpClientMocker, pattern: re.Pattern) -> list[str]:
    return [str(c[1]) for c in aioclient_mock.mock_calls if pattern.search(str(c[1]))]


async def test_validate_location_path() -> None:
    """Location paths should be normalized and validated."""
    assert validate_location_path(PATH.rstrip("/")) == PATH

    for bad in ("https://example.com/europe/", "/../../etc/passwd", "", "/", "a/b"):
        with pytest.raises(ValueError):
            validate_location_path(bad)


async def test_readings(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, json=_month())
    aioclient_mock.get(HISTORY, json=_table())

    data = await SeaTemperatureAPI(hass).get_temperatures(CELL)

    assert data["date"] == "2026-12-25"
    assert data["sst"] == {"today": 4.0, "yesterday": 4.1, "last_week": 4.7}
    chart = data["charts"]["last_thirty"]
    assert len(chart["labels"]) == len(chart["series"]) == 30
    assert (chart["labels"][0], chart["series"][0]) == ("2026-11-26", 6.9)
    assert (chart["labels"][-1], chart["series"][-1]) == ("2026-12-25", 4.0)


async def test_a_missing_day_is_not_replaced_by_its_neighbour(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, json=_month(missing=1))
    aioclient_mock.get(HISTORY, json=_table())

    data = await SeaTemperatureAPI(hass).get_temperatures(CELL)

    assert data["sst"] == {"today": 4.0, "last_week": 4.7}


async def test_averages_start_over_after_a_gap_in_the_dataset(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Ten missing days in 2023 shift every later row of the first answer."""
    aioclient_mock.get(RECENT, json=_month())
    shifted = [(date(year, 12, 26), 54.875, 8.375, 5.0) for year in range(2016, 2023)]
    shifted.append((date(2024, 1, 8), 54.875, 8.375, 99.0))
    aioclient_mock.get(re.compile(r"2016-12-25"), json=_table(*shifted))
    aioclient_mock.get(
        re.compile(r"\(2023-12-25"),
        json=_table(
            (date(2023, 12, 22), 54.875, 8.375, 2.0),
            (date(2024, 12, 24), 54.875, 8.375, 8.0),
            (date(2025, 12, 24), 54.875, 8.375, 5.0),
        ),
    )
    api = SeaTemperatureAPI(hass)

    assert "average" not in (await api.get_temperatures(CELL))["sst"]
    await api.load_history(CELL, LATEST)

    assert api.average(CELL, LATEST) == {
        "min": 2.0,
        "max": 8.0,
        "avg": pytest.approx(5.0),
    }

    # The averages belong to a day, so a refresh on the same day reuses them.
    assert (await api.get_temperatures(CELL))["sst"]["average"]["min"] == 2.0
    await api.load_history(CELL, LATEST)
    assert len(_urls(aioclient_mock, HISTORY)) == 2
    assert len(_urls(aioclient_mock, RECENT)) == 2


async def test_averages_of_a_leap_day(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(HISTORY, json=_table())

    await SeaTemperatureAPI(hass).load_history(CELL, date(2028, 2, 29))

    # Years without an answer are skipped one by one instead of asked forever.
    urls = _urls(aioclient_mock, HISTORY)
    assert len(urls) == 10
    assert "2018-02-28" in urls[0]


async def test_a_login_page_is_a_failed_fetch(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A hotel network answers 200 with HTML."""
    aioclient_mock.get(RECENT, text="<html>Please log in</html>")
    aioclient_mock.get(SEA, text="<html>Please log in</html>")

    with pytest.raises(SeaTemperatureError):
        await SeaTemperatureAPI(hass).get_temperatures(CELL)


async def test_the_nearest_cell_at_sea_is_used(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, json=CELLS)

    assert await SeaTemperatureAPI(hass).find_sea_cell(54.9, 8.6) == (54.875, 8.375)


@pytest.mark.parametrize(
    ("longitude", "expected"),
    [(179.95, "(178.95):(179.875)"), (-179.95, "(-179.875):(-178.95)")],
)
async def test_the_search_stays_on_the_map(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    longitude: float,
    expected: str,
) -> None:
    """The server rejects a request beyond the outermost cells."""
    aioclient_mock.get(RECENT, json=LAND)

    assert await SeaTemperatureAPI(hass).find_sea_cell(89.5, longitude) is None

    (url,) = _urls(aioclient_mock, RECENT)
    assert "(88.5):(89.875)" in url
    assert expected in url


# --- lakes ---------------------------------------------------------------


def _model(
    points: int = 25,
    water: tuple[int, ...] = (),
    mean: float = 6.0,
    position: tuple[float, float] = (0.0, 0.0),
) -> list:
    """An Open-Meteo answer: land, but water at the given points."""
    start = datetime.now(UTC).replace(hour=0, minute=0) - timedelta(days=30)
    hours = [f"{start + timedelta(hours=h):%Y-%m-%dT%H:00}" for h in range(31 * 24)]
    calm = [mean] * len(hours)
    return [
        {
            "latitude": position[0],
            "longitude": position[1],
            "hourly": {
                "time": hours,
                "surface_temperature": calm,
                # As steady as a lake, like snow or a Norwegian winter, but the
                # soil below is a little warmer.
                "soil_temperature_54cm": calm
                if i in water
                else [mean + 0.4] * len(hours),
            },
        }
        for i in range(points)
    ]


def _lake_answer(first: date, values: list[float]) -> dict:
    times = [f"{first + timedelta(days=i)}T00:00:00+00:00" for i in range(len(values))]
    return {"time": times, "variables": {"T": {"data": values}}}


def _square(key: str, south: float, north: float, west: float, east: float) -> dict:
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    return {
        "properties": {"key": key},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


LAKES = {
    "features": [
        _square("constance", 47.5, 47.8, 8.9, 9.7),
        _square("como", 45.82, 46.17, 9.07, 9.39),
        _square("maggiore", 45.72, 46.18, 8.48, 8.7),
        _square("lugano", 45.9, 46.03, 8.9, 9.05),
        _square("garda", 45.44, 45.88, 10.52, 10.7),
    ]
}
NO_LAKES = {"features": [_square("far", 48.9, 48.95, 16.0, 16.1)]}
COMO = {CONF_SOURCE: SOURCE_ALPLAKES, CONF_LAKE: "como"} | {
    CONF_LATITUDE: 46.022,
    CONF_LONGITUDE: 9.266,
}


@pytest.mark.parametrize(
    ("place", "extent", "lake"),
    [
        ((47.55, 9.69), None, "upperconstance"),  # Lindau, on an island in it
        ((45.81, 9.085), None, "como"),  # the town of Como, 1 km from the shore
        ((46.0, 9.26), (45.82, 46.17, 9.07, 9.39), "como"),  # the lake itself
        ((45.82, 8.825), None, None),  # Varese, 10 km from Lake Maggiore
        ((45.735, 10.475), None, None),  # Idro, 3.5 km from this Lake Garda
        ((46.0, 8.89), (45.99, 46.01, 8.88, 8.891), None),  # a pond beside Lugano
    ],
)
async def test_an_alpine_lake_is_found_by_its_shore(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    place: tuple[float, float],
    extent: tuple[float, float, float, float] | None,
    lake: str | None,
) -> None:
    aioclient_mock.get(OUTLINES, json=LAKES)
    aioclient_mock.get(RECENT, json=LAND)
    aioclient_mock.get(MODEL, json=_model())

    water = await SeaTemperatureAPI(hass).find_water(*place, extent)

    assert (water and water[CONF_LAKE]) == lake


async def test_a_place_at_a_lake_does_not_get_a_far_sea_while_alplakes_is_down(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Velden would be tied to the Adriatic, 110 km away, for good."""
    aioclient_mock.get(OUTLINES, status=503)
    aioclient_mock.get(RECENT, json=_table((LATEST, 45.625, 13.625, 11.0)))

    with pytest.raises(SeaTemperatureError):
        await SeaTemperatureAPI(hass).find_water(46.613, 14.04)


async def test_a_coast_near_the_alps_does_not_need_alplakes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(OUTLINES, status=503)
    aioclient_mock.get(RECENT, json=_table((LATEST, 45.375, 12.375, 8.63)))

    water = await SeaTemperatureAPI(hass).find_water(45.43, 12.33)

    assert water == {CONF_LATITUDE: 45.375, CONF_LONGITUDE: 12.375}


async def test_a_small_lake_does_not_get_noaa_s_copy_of_the_sea(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """NOAA has a value over Lake Skadar, but it is that of the Adriatic."""
    aioclient_mock.get(MODEL, json=_model())

    skadar = (42.03, 42.31, 19.03, 19.43)
    assert await SeaTemperatureAPI(hass).find_water(42.17, 19.31, skadar) is None
    assert not _urls(aioclient_mock, RECENT)


async def test_a_very_large_lake_gets_its_own_noaa_cell(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, json=_table((LATEST, 43.875, -87.125, 5.68)))

    michigan = (41.6, 46.1, -88.1, -84.7)
    water = await SeaTemperatureAPI(hass).find_water(43.9, -87.1, michigan)

    assert water == {CONF_LATITUDE: 43.875, CONF_LONGITUDE: -87.125}
    # One cell: a range of any size would include the ones around it.
    assert _urls(aioclient_mock, RECENT)[0].endswith("%5B(43.9)%5D%5B(-87.1)%5D")


async def test_a_lake_only_gets_water_inside_it(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The cell for a point in Lago di Varano may lie in the open sea beside it."""
    varano = (41.84, 41.91, 15.67, 15.8)
    aioclient_mock.get(ELEVATION, json={"elevation": [0.0]})
    api = SeaTemperatureAPI(hass)

    everywhere = tuple(range(25))
    aioclient_mock.get(MODEL, json=_model(water=everywhere, position=(41.98, 15.74)))
    assert await api.find_water(41.88, 15.74, varano) is None

    aioclient_mock.clear_requests()
    aioclient_mock.get(ELEVATION, json={"elevation": [0.0]})
    aioclient_mock.get(MODEL, json=_model(water=everywhere, position=(41.88, 15.74)))
    water = await api.find_water(41.88, 15.74, varano)
    assert water[CONF_SOURCE] == SOURCE_OPEN_METEO
    assert varano[0] < water[CONF_LATITUDE] < varano[1]
    assert varano[2] < water[CONF_LONGITUDE] < varano[3]


async def test_calm_land_is_not_water(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Flåm in winter: the ground hardly changes over a day either."""
    aioclient_mock.get(RECENT, json=LAND)
    aioclient_mock.get(MODEL, json=_model(mean=4.6))

    assert await SeaTemperatureAPI(hass).find_water(60.86, 7.11) is None


async def test_the_model_does_not_correct_water_for_its_height(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, json=LAND)
    aioclient_mock.get(MODEL, json=_model(water=(3,), mean=27.0))
    aioclient_mock.get(ELEVATION, json={"elevation": [1133.0]})
    api = SeaTemperatureAPI(hass)

    assert (await api.find_water(-0.1, 34.75))[CONF_SOURCE] == SOURCE_OPEN_METEO
    assert "elevation=nan,nan" in _urls(aioclient_mock, MODEL)[0]

    # Titicaca: several degrees off at that height.
    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, json=LAND)
    aioclient_mock.get(MODEL, json=_model(water=(3,), mean=19.5))
    aioclient_mock.get(ELEVATION, json={"elevation": [3812.0]})
    assert await api.find_water(-15.84, -70.03) is None


async def test_water_at_the_place_beats_a_far_sea(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Lelystad lies at the IJsselmeer, 50 km from the North Sea."""
    aioclient_mock.get(OUTLINES, json=NO_LAKES)
    aioclient_mock.get(RECENT, json=_table((LATEST, 52.875, 4.625, 8.0)))
    aioclient_mock.get(MODEL, json=_model(water=(3,)))
    aioclient_mock.get(ELEVATION, json={"elevation": [0.0]})

    water = await SeaTemperatureAPI(hass).find_water(52.52, 5.47)

    assert water[CONF_SOURCE] == SOURCE_OPEN_METEO


async def test_noaa_is_not_asked_for_everything_at_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Twenty places after a restart got refused with 429."""
    running = {RECENT: 0, HISTORY: 0}
    most = dict(running)

    def answer(pattern: re.Pattern, body: dict):
        async def respond(method, url, data):
            running[pattern] += 1
            most[pattern] = max(most[pattern], running[pattern])
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            running[pattern] -= 1
            return AiohttpClientMockResponse(method, url, json=body)

        return respond

    aioclient_mock.get(RECENT, side_effect=answer(RECENT, _month()))
    aioclient_mock.get(HISTORY, side_effect=answer(HISTORY, _table()))

    async def place() -> None:
        api = SeaTemperatureAPI(hass)
        await api.get_temperatures(CELL)
        await api.load_history(CELL, LATEST)

    await asyncio.gather(*(place() for _ in range(20)))

    assert most == {RECENT: 2, HISTORY: 1}


async def test_searches_wait_for_each_other(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Five entries after an upgrade must not ask at the same moment."""
    aioclient_mock.get(SEARCH, json=[])
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    with (
        patch("custom_components.seatemperatures.api.SEARCH_PAUSE", 1.1),
        patch("custom_components.seatemperatures.api.asyncio.sleep", sleep),
    ):
        await asyncio.gather(
            *(SeaTemperatureAPI(hass).search_places("x") for _ in range(3))
        )

    assert waits[0] <= 0
    assert all(0.9 < wait <= 1.1 for wait in waits[1:])


async def test_years_before_the_simulation_are_asked_for_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Lago di Caldonazzo only goes back to 2021."""
    day = date(2026, 12, 27)
    lake = {CONF_SOURCE: SOURCE_ALPLAKES, CONF_LAKE: "caldonazzo"}
    for years in range(1, 11):
        past = _years_before(day, years)
        url = re.compile(rf"/caldonazzo/{past:%Y%m%d}0000/")
        if past.year > 2020:
            aioclient_mock.get(url, json=_lake_answer(past, [float(years)] * 30))
        else:
            aioclient_mock.get(url, status=400)
    api = SeaTemperatureAPI(hass)

    with patch("custom_components.seatemperatures.api.ALPLAKES_PAUSE", 0):
        await api.load_history(lake, day)
        assert api.average(lake, day) == {"min": 1.0, "max": 5.0, "avg": 3.0}
        await api.load_history(lake, day + timedelta(days=2))

    assert len(_urls(aioclient_mock, LAKE_POINT)) == 10


async def test_a_lake_waits_for_alplakes_instead_of_being_refused(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(OUTLINES, status=503)
    aioclient_mock.get(RECENT, json=LAND)

    with pytest.raises(SeaTemperatureError):
        await SeaTemperatureAPI(hass).find_water(47.55, 9.69)


async def test_an_alpine_lake_gets_its_average_in_the_background(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    today = datetime.now(UTC).date()
    first = today - timedelta(days=29)
    aioclient_mock.get(
        re.compile(rf"/como/{first:%Y%m%d}0000/"),
        json=_lake_answer(first, [10 - i / 10 for i in range(30)]),
    )
    years = [_years_before(today, ago) for ago in range(1, 11)]
    for index, past in enumerate(years[:4]):
        aioclient_mock.get(
            re.compile(rf"/como/{past:%Y%m%d}0000/"),
            json=_lake_answer(past, [float(index)] * 30),
        )
    # Alplakes has enough of us for now.
    aioclient_mock.get(re.compile(rf"/como/{years[4]:%Y%m%d}0000/"), status=429)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        data={CONF_PLACE: "Como", CONF_LAKE_NAMES: {"EN": "Lake Como"}} | COMO,
    )
    entry.add_to_hass(hass)

    with patch("custom_components.seatemperatures.api.ALPLAKES_PAUSE", 0):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        sensor = "sensor.seatemperatures_como_today"
        state = hass.states.get(sensor)
        assert state.state == "7.1"
        assert state.attributes["yesterday"] == 7.2
        assert state.attributes["last_week"] == 7.8
        assert "average_avg" not in state.attributes

        # The next refresh asks only for the years that are missing.
        aioclient_mock.clear_requests()
        aioclient_mock.get(
            re.compile(rf"/como/{first:%Y%m%d}0000/"),
            json=_lake_answer(first, [7.1] * 30),
        )
        for index, past in enumerate(years[4:], 4):
            aioclient_mock.get(
                re.compile(rf"/como/{past:%Y%m%d}0000/"),
                json=_lake_answer(past, [float(index)] * 30),
            )
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)

        attributes = hass.states.get(sensor).attributes
        assert attributes["average_min"] == 0
        assert attributes["average_max"] == 9
        assert attributes["average_avg"] == 4.5
        assert len(_urls(aioclient_mock, LAKE_POINT)) == 1 + 6

        # And later ones for none, as each answer covers a month.
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(_urls(aioclient_mock, LAKE_POINT)) == 1 + 6 + 1


@pytest.mark.parametrize(
    ("model", "language", "name"),
    [
        ("upperconstance", "de", "Bodensee"),
        ("upperconstance", "nl", "Lake Constance"),
        ("neuchatel", "fr", "Lac de Neuchâtel"),
        ("steinsee", "de", "Steinsee"),
        # No name is no reason to lose the sensor.
        ("como", "nl", None),
    ],
)
async def test_the_name_of_an_alpine_lake(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    model: str,
    language: str,
    name: str | None,
) -> None:
    """A place added before gets it as well, and the list is loaded once."""
    hass.config.language = language
    lakes = [
        {"key": "constance", "name": {"EN": "Lake Constance", "DE": "Bodensee"}},
        # With the space that Alplakes has there.
        {"key": "como", "name": {"DE": "Comer See"}},
        {"key": "neuchatel", "name": {"EN": "Lake N", "FR": "Lac de Neuchâtel "}},
    ]
    today = datetime.now(UTC).date()
    aioclient_mock.get(LAKE_POINT, json=_lake_answer(today, [7.1]))
    aioclient_mock.get(ALPLAKES_LAKES_URL, status=503)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        data={CONF_PLACE: "Lindau"} | COMO | {CONF_LAKE: model},
    )
    entry.add_to_hass(hass)

    def lake() -> str | None:
        state = hass.states.get("sensor.seatemperatures_lindau_today")
        assert state.state == "7.1"
        return state.attributes.get("lake")

    with patch("custom_components.seatemperatures.api.ALPLAKES_PAUSE", 0):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.state is ConfigEntryState.LOADED
        assert lake() is None

        aioclient_mock.clear_requests()
        aioclient_mock.get(LAKE_POINT, json=_lake_answer(today, [7.1]))
        aioclient_mock.get(ALPLAKES_LAKES_URL, json=lakes)
        for _ in range(2):
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done(wait_background_tasks=True)
            assert lake() == name
        # The sensor is still there after a restart.
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert lake() == name
    assert len(_urls(aioclient_mock, re.compile("list.json"))) == 1


async def test_readings_of_a_lake_from_the_weather_model(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Without a 10-year average, and never below freezing."""
    data = {CONF_SOURCE: SOURCE_OPEN_METEO, CONF_LATITUDE: 46.8, CONF_LONGITUDE: 17.7}
    # A single point comes without the list around it.
    aioclient_mock.get(MODEL, json=_model(1, water=(0,))[0])
    readings = await SeaTemperatureAPI(hass).get_temperatures(data)
    assert readings["date"] == datetime.now(UTC).date().isoformat()
    assert readings["sst"]["last_week"] == 6.0
    assert readings["ice"] is False
    assert "average" not in readings["sst"]

    aioclient_mock.clear_requests()
    aioclient_mock.get(MODEL, json=_model(1, water=(0,), mean=-4.0)[0])
    readings = await SeaTemperatureAPI(hass).get_temperatures(data)
    assert readings["sst"]["today"] == 0.0
    assert readings["ice"] is True


@pytest.mark.parametrize("source", [SOURCE_OPEN_METEO, SOURCE_OPEN_METEO_SEA])
async def test_a_day_that_has_just_begun_is_no_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer, source: str
) -> None:
    """Water that is 2 °C colder every night has the same temperature every day."""
    freezer.move_to("2026-12-27T06:20:00Z")
    (answer,) = _sea() if source == SOURCE_OPEN_METEO_SEA else _model(1, water=(0,))
    hourly = answer["hourly"]
    for name in hourly.keys() - {"time"}:
        hourly[name] = [10.0 if int(h[11:13]) < 12 else 12.0 for h in hourly["time"]]
    aioclient_mock.get(SEA if source == SOURCE_OPEN_METEO_SEA else MODEL, json=[answer])

    data = await SeaTemperatureAPI(hass).get_temperatures(
        {CONF_SOURCE: source, CONF_LATITUDE: 46.8, CONF_LONGITUDE: 17.7}
    )

    assert data["date"] == "2026-12-27"
    assert data["sst"] == {"today": 11.0, "yesterday": 11.0, "last_week": 11.0}
    chart = data["charts"]["last_thirty"]
    assert chart["series"] == [11.0] * 30
    assert chart["labels"][0] == "2026-11-28"


@pytest.mark.parametrize(
    ("share", "ice"), [(None, False), (0.1, False), (0.15, True), (0.99, True)]
)
async def test_ice_on_the_sea(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    share: float | None,
    ice: bool,
) -> None:
    table = _month()
    # The ice of the days before does not count.
    for row in table["table"]["rows"]:
        row.append(0.5)
    table["table"]["rows"][-1][-1] = share
    aioclient_mock.get(RECENT, json=table)
    api = SeaTemperatureAPI(hass)
    assert (await api.get_temperatures(CELL))["ice"] is ice
    assert ",ice%5Blast-29:last%5D" in _urls(aioclient_mock, RECENT)[0]

    # Kept with the readings during a short outage, unknown from Open-Meteo.
    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, status=503)
    aioclient_mock.get(SEA, json=_sea())
    assert (await api.get_temperatures(CELL))["ice"] is ice
    assert (await SeaTemperatureAPI(hass).get_temperatures(CELL))["ice"] is None


@pytest.mark.parametrize(
    ("celsius", "answer", "ice"),
    [
        (1.2, {"thickness": [0.0, 0.2]}, True),
        (1.2, {"thickness": [0.1, 0.0]}, False),
        (1.2, {"thickness": []}, None),
        (1.2, {"status": 400}, None),
        # Not asked at all: there is no mock for it.
        (8.0, None, False),
    ],
)
async def test_ice_on_an_alpine_lake(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    celsius: float,
    answer: dict | None,
    ice: bool | None,
) -> None:
    today = datetime.now(UTC).date()
    aioclient_mock.get(
        re.compile(r"/como/.*variables=T$"), json=_lake_answer(today, [celsius])
    )
    if answer and "thickness" in answer:
        thickness = _lake_answer(today - timedelta(days=1), answer["thickness"])
        thickness["variables"] = {"TotalIceH": thickness["variables"]["T"]}
        answer = {"json": thickness}
    if answer:
        aioclient_mock.get(re.compile(r"/como/.*variables=TotalIceH$"), **answer)

    data = await SeaTemperatureAPI(hass).get_temperatures(COMO)
    assert data["sst"]["today"] == celsius
    assert data["ice"] is ice


WAVES = {"wave_height": 1.24, "wave_direction": 268, "wave_period": 6.25}
NO_WAVES = dict.fromkeys(WAVES)
CURRENT = {"ocean_current_velocity": 4.0, "ocean_current_direction": 82}
NO_CURRENT = dict.fromkeys(CURRENT)
AT = {"time": "2026-12-27T22:15"}


async def test_waves_and_current_at_the_sea(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(SEARCH, json=[SYLT])
    aioclient_mock.get(HISTORY, json=_table())
    aioclient_mock.get(re.compile(r"sst%5Blast%5D"), json=CELLS)
    aioclient_mock.get(RECENT, json=_month())

    def sensor(key: str):
        return hass.states.get(f"sensor.seatemperatures_sylt_{key}")

    async def refresh(entry, **answer) -> None:
        aioclient_mock.clear_requests()
        aioclient_mock.get(HISTORY, json=_table())
        aioclient_mock.get(RECENT, json=_month())
        aioclient_mock.get(SEA, **answer)
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)

    with patch.object(SeaTemperatureAPI, "get_sea_state", GET_SEA_STATE):
        aioclient_mock.get(SEA, json={"current": WAVES | NO_CURRENT | AT})
        entry = (await _add(hass, "Sylt"))["result"]
        await hass.async_block_till_done(wait_background_tasks=True)

        assert sensor("waves").state == "1.24"
        attributes = sensor("waves").attributes
        assert (attributes["direction"], attributes["period"]) == (268, 6.25)
        assert attributes["time"] == "2026-12-27T22:15:00+00:00"
        assert attributes["friendly_name"].endswith(" Wave height")
        assert "Open-Meteo" in attributes["attribution"]
        # Those of the temperature do not belong here; the card goes by them.
        assert not {"yesterday", "charts", "latitude"} & set(attributes)
        assert sensor("current") is None

        # The model covers the place now.
        await refresh(entry, json={"current": NO_WAVES | CURRENT | AT})
        assert sensor("current").state == "4.0"
        assert sensor("current").attributes["direction"] == 82
        assert sensor("waves").state == "unavailable"

        # The temperature does not depend on it.
        await refresh(entry, status=429)
        assert sensor("current").state == "unavailable"
        assert sensor("today").state == "4.0"


async def test_the_air_at_a_lake_and_at_the_sea(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    lake = {CONF_SOURCE: SOURCE_OPEN_METEO, CONF_LATITUDE: 46.8, CONF_LONGITUDE: 17.7}
    entries = [
        MockConfigEntry(domain=DOMAIN, version=4, data={CONF_PLACE: name} | data)
        for name, data in (("Lake", lake), ("Sea", CELL))
    ]
    air = re.compile(r"/forecast.*current=temperature_2m")

    async def refresh(answer: dict) -> None:
        aioclient_mock.clear_requests()
        aioclient_mock.get(HISTORY, json=_table())
        aioclient_mock.get(RECENT, json=_month())
        aioclient_mock.get(air, **answer)
        aioclient_mock.get(MODEL, json=_model(1, water=(0,)))
        for entry in entries:
            if entry.state is ConfigEntryState.LOADED:
                await entry.runtime_data.async_refresh()
            else:
                entry.add_to_hass(hass)
                await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    waves = {"waves": {"value": 1.2}}
    with (
        patch.object(SeaTemperatureAPI, "get_air", GET_AIR),
        patch.object(SeaTemperatureAPI, "get_sea_state", return_value=waves),
    ):
        # Not every point has one.
        await refresh({"json": {"current": {"temperature_2m": None} | AT}})
        assert hass.states.get("sensor.seatemperatures_lake_air") is None

        await refresh({"json": {"current": {"temperature_2m": -2.9} | AT}})
        for place in ("lake", "sea"):
            state = hass.states.get(f"sensor.seatemperatures_{place}_air")
            assert state.state == "-2.9"
            assert state.attributes["time"] == "2026-12-27T22:15:00+00:00"
            assert state.attributes["friendly_name"].endswith(" Air temperature")
            assert "Open-Meteo" in state.attributes["attribution"]
            # The card would take it for the water.
            assert not {"yesterday", "charts"} & set(state.attributes)

        # Neither the waves nor the water depend on it.
        await refresh({"status": 429})
        assert hass.states.get("sensor.seatemperatures_sea_air").state == "unavailable"
        assert hass.states.get("sensor.seatemperatures_sea_waves").state == "1.2"
        assert hass.states.get("sensor.seatemperatures_sea_today").state == "4.0"


async def test_a_lake_has_no_waves(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    lake = {CONF_SOURCE: SOURCE_OPEN_METEO, CONF_LATITUDE: 46.8, CONF_LONGITUDE: 17.7}
    aioclient_mock.get(MODEL, json=_model(1, water=(0,)))
    entry = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_PLACE: "B"} | lake)
    entry.add_to_hass(hass)
    with patch.object(SeaTemperatureAPI, "get_sea_state") as asked:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    asked.assert_not_called()
    attributes = hass.states.get("sensor.seatemperatures_b_today").attributes
    assert (attributes["latitude"], attributes["longitude"]) == (46.8, 17.7)
    assert attributes["ice"] is False


async def test_lakes_do_not_queue_for_the_same_timeout(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    """Home Assistant's start took 30 s longer for every three lakes."""

    async def hang(*_args):
        await asyncio.sleep(0)
        raise TimeoutError

    aioclient_mock.get(MODEL, side_effect=hang)
    lake = {CONF_SOURCE: SOURCE_OPEN_METEO, CONF_LATITUDE: 46.8, CONF_LONGITUDE: 17.7}
    errors = await asyncio.gather(
        *(SeaTemperatureAPI(hass).get_temperatures(lake) for _ in range(12)),
        return_exceptions=True,
    )
    assert all(isinstance(error, SeaTemperatureError) for error in errors)
    assert len(_urls(aioclient_mock, MODEL)) == 3

    # Over before Home Assistant tries a failed setup again.
    freezer.tick(5)
    aioclient_mock.clear_requests()
    aioclient_mock.get(MODEL, json=_model(1, water=(0,)))
    assert (await SeaTemperatureAPI(hass).get_temperatures(lake))["sst"]["today"] == 6.0


async def test_open_meteo_is_not_asked_for_everything_at_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """It refuses too many requests at the same time."""
    running = most = 0

    async def answer(method, url, _data):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0)
        running -= 1
        return AiohttpClientMockResponse(
            method, url, json={"current": WAVES | CURRENT | AT}
        )

    aioclient_mock.get(SEA, side_effect=answer)
    await asyncio.gather(
        *(GET_SEA_STATE(SeaTemperatureAPI(hass), CELL) for _ in range(12))
    )
    assert most == 3


async def test_an_older_lake_entry_is_found_by_its_name(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The former site's successor has no lakes, so it cannot say where they are."""
    path = "/europe/germany/lindau/"
    aioclient_mock.get(LEGACY_BASE_URL + path, text="<html>All locations</html>")
    aioclient_mock.get(SEARCH, json=[_found("Lindau", "47.55", "9.69", "Bavaria")])
    aioclient_mock.get(ALPLAKES_LAKES_URL, json=[])
    aioclient_mock.get(OUTLINES, json=LAKES)
    today = datetime.now(UTC).date()
    aioclient_mock.get(
        LAKE_POINT,
        json={"time": [f"{today}T00:00"], "variables": {"T": {"data": [6.5]}}},
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id=path,
        data={CONF_PLACE: "Lindau", CONF_PATH: path, CONF_COUNTRY: "Germany"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert "q=Lindau,+Germany&" in _urls(aioclient_mock, SEARCH)[0]
    assert entry.data[CONF_LAKE] == "upperconstance"
    state = hass.states.get("sensor.seatemperatures_lindau_today")
    assert state.state == "6.5"
    assert state.attributes["attribution"] == "Data: Alplakes, Eawag (CC BY 4.0)"


# --- config flow ---------------------------------------------------------


async def _start(hass: HomeAssistant) -> str:
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert flow["type"] is FlowResultType.FORM
    return flow["flow_id"]


async def _add(hass: HomeAssistant, query: str) -> dict:
    """Search and take the first result."""
    flow_id = await _start(hass)
    configure = hass.config_entries.flow.async_configure
    result = await configure(flow_id, {"query": query})
    assert result["step_id"] == "pick"
    result = await configure(flow_id, {"query": query, "result": "0"})
    await hass.async_block_till_done()
    return result


def _labels(result: dict) -> list[str]:
    selector = result["data_schema"].schema["result"]
    return [option["label"] for option in selector.config["options"]]


async def test_adding_a_place(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    hass.config.language = "de"
    aioclient_mock.get(SEARCH, json=[SYLT])
    aioclient_mock.get(RECENT, json=CELLS)
    aioclient_mock.get(HISTORY, json=_table())

    result = await _add(hass, " Sylt & Amrum ")

    (url,) = _urls(aioclient_mock, SEARCH)
    assert "q=Sylt+%26+Amrum&" in url
    assert "accept-language=de" in url
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Sylt (Schleswig-Holstein, Germany) Sea Temperature"
    assert result["data"] == {
        CONF_PLACE: "Sylt",
        CONF_AREA: "Schleswig-Holstein",
        CONF_COUNTRY: "Germany",
        CONF_DISPLAY_NAME: "Sylt (Schleswig-Holstein, Germany)",
        CONF_LATITUDE: 54.875,
        CONF_LONGITUDE: 8.375,
    }
    state = hass.states.get("sensor.seatemperatures_sylt_today")
    assert state is not None
    assert state.attributes["country"] == "Germany"
    # The search does not provide these, so they must not show up empty.
    assert not {"continent", "path"} & set(state.attributes)

    # The same place again is refused, a second beach in the same cell is not.
    assert (await _add(hass, "Sylt"))["reason"] == "already_configured"
    aioclient_mock.clear_requests()
    aioclient_mock.get(SEARCH, json=[_found("Westerland", "54.9", "8.3")])
    aioclient_mock.get(RECENT, json=CELLS)
    aioclient_mock.get(HISTORY, json=_table())
    assert (await _add(hass, "Westerland"))["type"] is FlowResultType.CREATE_ENTRY
    assert hass.states.get("sensor.seatemperatures_westerland_today") is not None


async def test_results_can_be_told_apart(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(
        SEARCH,
        json=[
            SYLT,
            _found("Sylt", "54.90", "8.33"),  # the municipality: same place
            _found("", "54.90", "8.33"),  # a house number has no name
            _found("Neustadt", "54.10", "10.81"),
            _found("Neustadt", "54.80", "9.10"),
            {"name": "Nordsee", "lat": "55", "lon": "5", "category": "place"},
        ],
    )

    result = await hass.config_entries.flow.async_configure(
        await _start(hass), {"query": "x"}
    )

    assert _labels(result) == [
        "Sylt (Schleswig-Holstein, Germany)",
        "Neustadt (Schleswig-Holstein, Germany) [54.10, 10.81]",
        "Neustadt (Schleswig-Holstein, Germany) [54.80, 9.10]",
        "Nordsee",
    ]


async def test_errors_can_be_corrected_in_the_form(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    flow_id = await _start(hass)

    async def submit(search: dict | None, recent: dict | None, **user_input) -> dict:
        aioclient_mock.clear_requests()
        if search:
            aioclient_mock.get(SEARCH, **search)
        if recent:
            aioclient_mock.get(RECENT, **recent)
            aioclient_mock.get(HISTORY, json=_table())
            aioclient_mock.get(OUTLINES, json=NO_LAKES)
            aioclient_mock.get(MODEL, json=_model())
            aioclient_mock.get(SEA, status=503)
        return await hass.config_entries.flow.async_configure(flow_id, user_input)

    # Nothing to search for, so nothing is sent.
    result = await submit(None, None, query="  ")
    assert result["errors"] == {"query": "not_found"}
    result = await submit({"status": 503}, None, query="Slyt")
    assert result["errors"] == {"base": "search_failed"}
    result = await submit({"text": "<html>log in</html>"}, None, query="Slyt")
    assert result["errors"] == {"base": "search_failed"}
    result = await submit({"json": []}, None, query="Slyt")
    assert result["errors"] == {"query": "not_found"}

    munich = _found("Munich", "48.1", "11.6", "Bavaria")
    result = await submit({"json": [munich]}, None, query="Munich")
    assert result["step_id"] == "pick"
    result = await submit(None, {"status": 503}, query="Munich", result="0")
    assert result["errors"] == {"base": "cannot_connect"}
    result = await submit(None, {"json": LAND}, query="Munich", result="0")
    assert result["errors"] == {"result": "no_sea"}

    # Changed text searches again instead of adding the preselected result.
    result = await submit({"json": [SYLT]}, None, query="Sylt", result="0")
    assert result["step_id"] == "pick"
    assert _labels(result) == ["Sylt (Schleswig-Holstein, Germany)"]
    result = await submit(None, {"json": CELLS}, query="Sylt", result="0")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_a_far_sea_is_confirmed_first(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(SEARCH, json=[_found("Waren", "53.517", "12.68")])
    aioclient_mock.get(RECENT, json=_table((LATEST, 54.125, 13.625, 5.0)))
    aioclient_mock.get(HISTORY, json=_table())
    aioclient_mock.get(OUTLINES, json=NO_LAKES)
    aioclient_mock.get(MODEL, json=_model())

    flow_id = await _start(hass)
    configure = hass.config_entries.flow.async_configure
    await configure(flow_id, {"query": "Waren"})
    result = await configure(flow_id, {"query": "Waren", "result": "0"})

    assert result["step_id"] == "far"
    assert result["description_placeholders"]["distance"] == "92"
    assert not hass.config_entries.async_entries(DOMAIN)

    result = await configure(flow_id, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_a_lake_is_offered_beside_the_town_of_the_same_name(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    lake = _found("Arendsee", "52.89", "11.47") | {"type": "lake, sinkhole"}
    aioclient_mock.get(SEARCH, json=[_found("Arendsee", "52.88", "11.49"), lake])

    result = await hass.config_entries.flow.async_configure(
        await _start(hass), {"query": "Arendsee"}
    )

    assert _labels(result) == [
        "Arendsee (Schleswig-Holstein, Germany)",
        "💧 Arendsee (Schleswig-Holstein, Germany)",
    ]


async def test_the_search_has_islands_but_no_shops_or_dry_lakes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    dry = {
        "category": "water",
        "type": "lake",
        "extratags": {"intermittent": "yes"},
        "boundingbox": ["-29.0", "-27.8", "136.7", "137.9"],
    }
    aioclient_mock.get(
        SEARCH,
        json=[
            _found("Taveuni Region", "-16.8", "-179.9") | {"addresstype": "county"},
            _found("Taveuni", "-16.8", "-179.9")
            | {"category": "place", "type": "island", "addresstype": "island"},
            _found("Taveuni Bar", "50.0", "8.0") | {"category": "amenity"},
            _found("Lake Eyre", "-28.4", "137.3") | dry,
            _found("Lake Eyre Locality", "-28.5", "137.2") | {"category": "place"},
        ],
    )

    places = await SeaTemperatureAPI(hass).search_places("Taveuni")

    # The region comes last, as it is hardly what someone looks for.
    assert [place.name for place in places] == ["Taveuni", "Taveuni Region"]
    # This filter is what hid the islands.
    assert "layer=" not in _urls(aioclient_mock, SEARCH)[0]


# --- entries of the former data source -----------------------------------


async def _setup_legacy(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id=PATH,
        data={CONF_PLACE: "Island of Sylt", CONF_PATH: PATH, CONF_COUNTRY: "Germany"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_an_older_entry_is_moved_to_its_grid_cell_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(LEGACY_BASE_URL + PATH, text=LEGACY_PAGE)
    aioclient_mock.get(re.compile(r"sst%5Blast%5D"), json=CELLS)
    aioclient_mock.get(re.compile(r"sst%5Blast-29:last%5D"), json=_month())
    aioclient_mock.get(HISTORY, json=_table())

    entry = await _setup_legacy(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {
        CONF_PLACE: "Island of Sylt",
        CONF_PATH: PATH,
        CONF_COUNTRY: "Germany",
        CONF_LATITUDE: 54.875,
        CONF_LONGITUDE: 8.375,
    }
    state = hass.states.get("sensor.seatemperatures_island_of_sylt_today")
    assert state.state == "4.0"
    assert state.attributes["country"] == "Germany"

    await entry.runtime_data.async_refresh()
    await hass.config_entries.async_reload(entry.entry_id)
    assert len(_urls(aioclient_mock, re.compile(LEGACY_BASE_URL))) == 1


@pytest.mark.parametrize(
    "answer", [{"status": 404}, {"status": 503}, {"exc": aiohttp.ClientError("gone")}]
)
async def test_an_older_entry_goes_by_name_once_the_former_site_is_gone(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, answer: dict
) -> None:
    aioclient_mock.get(LEGACY_BASE_URL + PATH, **answer)
    aioclient_mock.get(SEARCH, json=[SYLT])
    aioclient_mock.get(re.compile(r"sst%5Blast%5D"), json=CELLS)
    aioclient_mock.get(re.compile(r"sst%5Blast-29:last%5D"), json=_month())
    aioclient_mock.get(HISTORY, json=_table())

    entry = await _setup_legacy(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_LATITUDE] == 54.875
    # The entry says "Island of Sylt", which the search does not know.
    assert "q=Sylt,+Germany&" in _urls(aioclient_mock, SEARCH)[0]


@pytest.mark.parametrize("search", [{"status": 503}, {"json": []}])
async def test_an_older_entry_keeps_trying_without_any_answer(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, search: dict
) -> None:
    """It may be the user's own network that is down."""
    aioclient_mock.get(LEGACY_BASE_URL + PATH, status=503)
    aioclient_mock.get(SEARCH, **search)

    entry = await _setup_legacy(hass)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert CONF_LATITUDE not in entry.data


async def _setup_named(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int, area: str
) -> MockConfigEntry:
    """Set up an older entry of a town whose nearest sea is 90 km away."""
    path = "/europe/germany/waren/"
    aioclient_mock.get(LEGACY_BASE_URL + path, status=status, text="All locations")
    aioclient_mock.get(MODEL, json=_model())
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id=path,
        data={
            CONF_PLACE: "Waren",
            CONF_PATH: path,
            CONF_AREA: area,
            CONF_COUNTRY: "Germany",
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize(
    ("status", "state"),
    [(200, ConfigEntryState.SETUP_ERROR), (503, ConfigEntryState.SETUP_RETRY)],
)
async def test_an_older_lake_entry_never_gets_a_far_sea(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    state: ConfigEntryState,
) -> None:
    aioclient_mock.get(SEARCH, json=[_found("Waren", "53.517", "12.68")])
    # Only a request for an area around the town reaches the Baltic.
    aioclient_mock.get(
        re.compile(r"\(52\.517\):\(54\.517\)"),
        json=_table((LATEST, 54.125, 13.625, 5.0)),
    )
    aioclient_mock.get(RECENT, json=LAND)

    entry = await _setup_named(hass, aioclient_mock, status, "")

    assert entry.state is state
    assert CONF_LATITUDE not in entry.data


async def test_the_area_picks_the_right_namesake(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(
        re.compile(r"q=Waren,\+Mecklenburg,\+Germany&"),
        json=[_found("Waren", "53.517", "12.68")],
    )
    aioclient_mock.get(RECENT, json=_table((LATEST, 53.625, 12.625, 5.0)))
    aioclient_mock.get(HISTORY, json=_table())

    entry = await _setup_named(hass, aioclient_mock, 200, "Mecklenburg")

    assert entry.data[CONF_LATITUDE] == 53.625


async def test_a_version_1_coast_without_a_path_gets_the_sea(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The former site was never asked about it, so it may well be a coast."""
    aioclient_mock.get(SEARCH, json=[_found("Phuket", "7.89", "98.39")])
    aioclient_mock.get(RECENT, json=_table((LATEST, 7.875, 98.125, 30.4)))
    aioclient_mock.get(MODEL, json=_model())
    aioclient_mock.get(HISTORY, json=_table())
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id="77",
        data={CONF_PLACE: "Phuket", CONF_COUNTRY: "Thailand", "place_id": "77"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.seatemperatures_phuket_today").state == "30.4"


async def test_only_a_close_sea_counts_while_the_former_site_is_down(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Plön lies at a lake, 28 km from the Baltic."""
    aioclient_mock.get(SEARCH, json=[_found("Waren", "54.16", "10.42")])
    aioclient_mock.get(RECENT, json=_table((LATEST, 54.375, 10.625, 5.3)))

    entry = await _setup_named(hass, aioclient_mock, 503, "")

    assert entry.state is ConfigEntryState.SETUP_RETRY
    # What to do comes before the technical part.
    assert entry.reason.startswith("No water temperature was found for Waren. Remove")


async def test_namesakes_in_an_unknown_area_are_not_guessed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(re.compile(r"q=Waren,\+Lakes"), json=[])
    aioclient_mock.get(
        SEARCH,
        json=[
            _found("Waren", "53.517", "12.68"),
            _found("Waren", "48.1", "11.6", "Bavaria"),
        ],
    )

    entry = await _setup_named(hass, aioclient_mock, 200, "Lakes")

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not _urls(aioclient_mock, RECENT)


@pytest.mark.parametrize("page", ["<html>All locations</html>", LEGACY_PAGE])
async def test_an_older_entry_that_cannot_be_moved_says_so(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, page: str
) -> None:
    """Either the place is unknown there, or it is a lake NOAA has no value for."""
    aioclient_mock.get(LEGACY_BASE_URL + PATH, text=page)
    aioclient_mock.get(SEARCH, json=[SYLT])
    aioclient_mock.get(RECENT, json=LAND)
    aioclient_mock.get(MODEL, json=_model())

    entry = await _setup_legacy(hass)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "Island of Sylt" in entry.reason


UNREACHABLE = {"exc": aiohttp.ServerTimeoutError("Connection timeout")}
SEA_CELL = (54.88, 8.29)


def _sea(points: int = 1, value: float | None = 6.8, at=SEA_CELL) -> list:
    """An Open-Meteo answer with the same sea temperature at every hour."""
    return [
        {
            "latitude": at[0],
            "longitude": at[1],
            "hourly": {
                "time": answer["hourly"]["time"],
                "sea_surface_temperature": [value] * len(answer["hourly"]["time"]),
            },
        }
        for answer in _model(points)
    ]


async def test_a_place_works_while_noaa_cannot_be_reached(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, **UNREACHABLE)
    aioclient_mock.get(SEA, json=_sea())

    data = await SeaTemperatureAPI(hass).get_temperatures(CELL)

    assert data["date"] == datetime.now(UTC).date().isoformat()
    assert data["source"] == SOURCE_OPEN_METEO_SEA
    assert data["sst"] == {"today": 6.8, "yesterday": 6.8, "last_week": 6.8}
    assert len(data["charts"]["last_thirty"]["series"]) == 30

    # The next place does not wait for the same timeout.
    await SeaTemperatureAPI(hass).get_temperatures(CELL)
    assert len(_urls(aioclient_mock, RECENT)) == 1


async def test_a_short_outage_does_not_change_the_source(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    aioclient_mock.get(RECENT, json=_month())
    api = SeaTemperatureAPI(hass)
    before = await api.get_temperatures(CELL)

    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, **UNREACHABLE)
    assert await api.get_temperatures(CELL) == before

    freezer.tick(timedelta(hours=25))
    aioclient_mock.get(SEA, json=_sea())
    data = await api.get_temperatures(CELL)
    assert data["source"] == SOURCE_OPEN_METEO_SEA


async def test_old_readings_do_not_come_back_once_replaced(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage, freezer
) -> None:
    """One refusal by Open-Meteo brought back the temperature of ten days ago."""
    aioclient_mock.get(RECENT, json=_month())
    aioclient_mock.get(HISTORY, json=_table())
    entry = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_PLACE: "Sylt"} | CELL)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.runtime_data.data["source"] is None

    freezer.tick(timedelta(days=10))
    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, status=503)
    aioclient_mock.get(SEA, json=_sea())
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data["source"] == SOURCE_OPEN_METEO_SEA

    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, status=503)
    aioclient_mock.get(SEA, status=429)
    await entry.runtime_data.async_refresh()
    assert not entry.runtime_data.last_update_success
    # Nor after a restart.
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_a_dead_network_is_not_blamed_on_noaa(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    aioclient_mock.get(RECENT, **UNREACHABLE)
    aioclient_mock.get(SEA, **UNREACHABLE)
    for _ in range(2):
        with pytest.raises(SeaTemperatureError, match="noaa"):
            await SeaTemperatureAPI(hass).get_temperatures(CELL)
        # Home Assistant's first retry of a failed setup.
        freezer.tick(5)
    assert len(_urls(aioclient_mock, RECENT)) == 2


@pytest.mark.parametrize(
    "timeout", [aiohttp.ServerTimeoutError("Connection timeout"), TimeoutError()]
)
async def test_places_do_not_queue_for_the_same_timeout(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer,
    timeout: Exception,
) -> None:
    """Home Assistant's start took 30 s longer for every two places."""
    aioclient_mock.get(RECENT, exc=timeout)
    aioclient_mock.get(SEA, json=_sea())
    stored = {CONF_SOURCE: SOURCE_OPEN_METEO_SEA} | CELL
    entries = [
        MockConfigEntry(domain=DOMAIN, version=4, data={CONF_PLACE: f"P{i}"} | data)
        for i, data in enumerate([stored] * 6)
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entries[0].entry_id)
    await hass.async_block_till_done()

    assert all(entry.state is ConfigEntryState.LOADED for entry in entries)
    assert 1 <= len(_urls(aioclient_mock, RECENT)) <= 2

    # Once Open-Meteo stood in for a NOAA place, NOAA is left alone for longer.
    freezer.tick(5)
    asked = len(_urls(aioclient_mock, RECENT))
    for _ in range(2):
        await SeaTemperatureAPI(hass).get_temperatures(CELL)
        freezer.tick(5)
    assert len(_urls(aioclient_mock, RECENT)) == asked + 1


async def test_a_late_timeout_does_not_shorten_the_pause(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    async def late(*_args):
        # Open-Meteo stood in for another place in the meantime.
        hass.data[DOMAIN]["noaa_next"] = time.monotonic() + 600
        raise TimeoutError

    aioclient_mock.get(RECENT, side_effect=late)
    for wait in (5, 0):
        with pytest.raises(SeaTemperatureError):
            await SeaTemperatureAPI(hass).find_sea_cell(54.9, 8.3)
        freezer.tick(wait)
    assert len(_urls(aioclient_mock, RECENT)) == 1


async def test_a_slow_history_does_not_stop_the_readings(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(HISTORY, exc=TimeoutError())
    aioclient_mock.get(RECENT, json=_month())
    api = SeaTemperatureAPI(hass)
    with pytest.raises(SeaTemperatureError):
        await api.load_history(CELL, LATEST)
    assert (await api.get_temperatures(CELL))["source"] is None


@pytest.mark.parametrize("taken", [False, True])
async def test_a_place_added_during_an_outage_cannot_be_added_again(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, taken: bool
) -> None:
    aioclient_mock.get(SEARCH, json=[SYLT])
    aioclient_mock.get(RECENT, status=503)
    aioclient_mock.get(re.compile(r"marine.*past_days=0"), json=_sea(9))
    aioclient_mock.get(re.compile(r"marine.*past_days=30"), json=_sea())
    entry = (await _add(hass, "Sylt"))["result"]
    assert entry.unique_id == "54.88_8.29_sylt"
    if taken:
        # Two entries must never share an id.
        MockConfigEntry(domain=DOMAIN, unique_id="54.875_8.375_sylt").add_to_hass(hass)

    aioclient_mock.clear_requests()
    aioclient_mock.get(SEARCH, json=[SYLT])
    aioclient_mock.get(re.compile(r"sst%5Blast-29:last%5D"), json=_month())
    aioclient_mock.get(RECENT, json=CELLS)
    aioclient_mock.get(HISTORY, json=_table())
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert CONF_SOURCE not in entry.data
    assert entry.unique_id == ("54.88_8.29_sylt" if taken else "54.875_8.375_sylt")
    assert (await _add(hass, "Sylt"))["reason"] == "already_configured"


async def test_water_without_noaa(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, status=503)
    aioclient_mock.get(SEA, json=_sea(9))
    aioclient_mock.get(MODEL, json=_model(water=(12,)))
    aioclient_mock.get(ELEVATION, json={"elevation": [60]})
    api = SeaTemperatureAPI(hass)

    assert await api.find_water(54.9, 8.33) == {
        CONF_SOURCE: SOURCE_OPEN_METEO_SEA,
        CONF_LATITUDE: 54.88,
        CONF_LONGITUDE: 8.29,
    }
    # Too far from that sea, but at a lake.
    lake = await api.find_water(54.9, 12.68)
    assert lake[CONF_SOURCE] == SOURCE_OPEN_METEO

    # Neither: the place may well have a sea that only NOAA knows.
    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, status=503)
    aioclient_mock.get(SEA, json=_sea(9, None))
    aioclient_mock.get(MODEL, json=_model())
    with pytest.raises(SeaTemperatureError):
        await api.find_water(54.9, 8.33)


async def test_a_stored_point_on_an_empty_cell_uses_the_nearest_with_values(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Open-Meteo moved its grid, and Shanghai's point then got an empty cell."""
    stored = {
        CONF_SOURCE: SOURCE_OPEN_METEO_SEA,
        CONF_LATITUDE: 54.88,
        CONF_LONGITUDE: 8.29,
    }
    around = [
        *_sea(1, None),
        *_sea(1, 9.9, at=(54.88, 8.49)),
        *_sea(1, 7.5, at=(54.9, 8.3)),
        *_sea(6, 1.1, at=(56.0, 8.3)),
    ]
    aioclient_mock.get(re.compile(r"marine.*latitude=54.88&"), json=_sea(1, None))
    aioclient_mock.get(re.compile(r"marine.*latitude=54.73,"), json=around)

    data = await SeaTemperatureAPI(hass).get_temperatures(stored)
    assert data["sst"]["today"] == 7.5
    assert len(data["charts"]["last_thirty"]["series"]) == 30

    # Too far away does not count.
    aioclient_mock.clear_requests()
    aioclient_mock.get(re.compile(r"marine.*latitude=54.88&"), json=_sea(1, None))
    aioclient_mock.get(
        re.compile(r"marine.*latitude=54.73,"), json=_sea(9, 1.1, at=(56.0, 8.3))
    )
    assert await SeaTemperatureAPI(hass).get_temperatures(stored) == {}


async def test_an_older_entry_starts_without_noaa_and_returns_to_it(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(LEGACY_BASE_URL + PATH, text=LEGACY_PAGE)
    aioclient_mock.get(RECENT, status=503)
    aioclient_mock.get(re.compile(r"marine.*past_days=0"), json=_sea(9))
    aioclient_mock.get(re.compile(r"marine.*past_days=30"), json=_sea())

    entry = await _setup_legacy(hass)

    entity_id = "sensor.seatemperatures_island_of_sylt_today"
    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get(entity_id)
    assert state.state == "6.8"
    assert "Open-Meteo" in state.attributes["attribution"]
    assert state.attributes["source"] == "Open-Meteo"
    assert "average_avg" not in state.attributes

    def noaa(cells: dict) -> None:
        aioclient_mock.clear_requests()
        aioclient_mock.get(re.compile(r"sst%5Blast%5D"), json=cells)
        aioclient_mock.get(re.compile(r"sst%5Blast-29:last%5D"), json=_month())
        aioclient_mock.get(HISTORY, json=_table())
        aioclient_mock.get(SEA, json=_sea())

    # NOAA's nearest cell is too far away to stand for this place.
    noaa(_table((LATEST, 54.125, 8.375, 5.0)))
    await entry.runtime_data.async_refresh()
    assert entry.data[CONF_SOURCE] == SOURCE_OPEN_METEO_SEA

    noaa(CELLS)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert CONF_SOURCE not in entry.data
    assert (entry.data[CONF_LATITUDE], entry.data[CONF_LONGITUDE]) == (54.875, 8.375)
    state = hass.states.get(entity_id)
    assert state.state == "4.0"
    assert state.attributes["source"] == "NOAA"
    assert "attribution" not in state.attributes


# --- the largest lakes, which Open-Meteo's marine model does not have -----

ERIE = {CONF_LATITUDE: 42.875, CONF_LONGITUDE: -79.125}


async def _setup_erie(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_PLACE: "Erie"} | ERIE)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


def _noaa_is_gone(aioclient_mock: AiohttpClientMocker, **model) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, status=404)
    aioclient_mock.get(HISTORY, status=404)
    aioclient_mock.get(SEA, json=_sea(1, None))
    aioclient_mock.get(re.compile(r"/forecast.*past_days=1&"), json=_model(**model))
    aioclient_mock.get(
        re.compile(r"/forecast.*past_days=30&"), json=_model(1, water=(0,))
    )
    aioclient_mock.get(ELEVATION, json={"elevation": [174]})


async def test_the_last_readings_stay_where_nothing_stands_in(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage, freezer
) -> None:
    aioclient_mock.get(RECENT, json=_month())
    aioclient_mock.get(HISTORY, json=_table())
    entry = await _setup_erie(hass)
    key = f"{DOMAIN}.{entry.entry_id}"
    assert key in hass_storage

    # An answer without readings is no reason to forget the ones before.
    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, json=_table())
    await entry.runtime_data.async_refresh()

    _noaa_is_gone(aioclient_mock)
    freezer.tick(timedelta(days=5))
    # The restart: a new coordinator, which only has the file.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get("sensor.seatemperatures_erie_today")
    assert state.state == "4.0"
    assert state.attributes["source"] == "NOAA"
    assert state.attributes["date"] == LATEST.isoformat()
    assert state.attributes["ice"] is False
    assert len(state.attributes["charts"]["last_thirty"]["series"]) == 30

    # Also when Open-Meteo is down as well.
    aioclient_mock.clear_requests()
    aioclient_mock.get(re.compile("."), status=503)
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.last_update_success

    await hass.config_entries.async_remove(entry.entry_id)
    assert key not in hass_storage


async def test_the_lake_model_stands_in_where_it_has_the_lake(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    _noaa_is_gone(aioclient_mock, water=(12,))
    with patch.object(SeaTemperatureAPI, "get_sea_state", return_value={}) as waves:
        entry = await _setup_erie(hass)
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("sensor.seatemperatures_erie_today")
    assert state.state == "6.0"
    assert state.attributes["source"] == "Open-Meteo"
    assert "Open-Meteo" in state.attributes["attribution"]
    # The entry still belongs to NOAA, and its waves are not left to get old.
    assert CONF_SOURCE not in entry.data
    assert waves.call_count == 2
    # The point is searched for once.
    assert len(_urls(aioclient_mock, re.compile(r"/forecast.*past_days=1&"))) == 1

    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, json=_month())
    aioclient_mock.get(HISTORY, json=_table())
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("sensor.seatemperatures_erie_today")
    assert (state.state, state.attributes["source"]) == ("4.0", "NOAA")


async def test_a_lake_the_model_does_not_have_is_searched_for_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Every retry of a failed setup would otherwise cost 25 requests."""
    _noaa_is_gone(aioclient_mock)
    entry = await _setup_erie(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert len(_urls(aioclient_mock, RECENT)) == 2
    assert len(_urls(aioclient_mock, MODEL)) == 1


async def test_no_lake_stands_in_while_the_marine_model_is_down(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The place may be at the sea: nobody said that it has no temperature there."""
    aioclient_mock.get(RECENT, status=404)
    aioclient_mock.get(SEA, status=503)
    with pytest.raises(SeaTemperatureError, match="404"):
        await SeaTemperatureAPI(hass).get_temperatures(CELL)
    assert not _urls(aioclient_mock, MODEL)
