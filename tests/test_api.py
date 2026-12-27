from __future__ import annotations

import asyncio
import re
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.seatemperatures.api import (
    FrozenLakeError,
    SeaTemperatureAPI,
    SeaTemperatureError,
    _years_before,
)
from custom_components.seatemperatures.const import (
    ALPLAKES_LIST_URL,
    ALPLAKES_POINT_URL,
    CONF_AREA,
    CONF_COUNTRY,
    CONF_DISPLAY_NAME,
    CONF_LAKE,
    CONF_PATH,
    CONF_PLACE,
    CONF_SOURCE,
    DATASET_HISTORY,
    DATASET_RECENT,
    DOMAIN,
    LEGACY_BASE_URL,
    OPEN_METEO_URL,
    SEARCH_URL,
    SOURCE_ALPLAKES,
    SOURCE_OPEN_METEO,
)
from custom_components.seatemperatures.parser import validate_location_path

RECENT = re.compile(DATASET_RECENT)
HISTORY = re.compile(DATASET_HISTORY)
PATH = "/europe/germany/island-of-sylt/"
LEGACY_PAGE = '{"@type":"GeoCoordinates","latitude":54.9085342,"longitude":8.3098216}'
LATEST = date(2026, 12, 25)
CELL = {CONF_LATITUDE: 54.875, CONF_LONGITUDE: 8.375}
LAKE_LIST = re.compile(re.escape(ALPLAKES_LIST_URL))
LAKE_POINT = re.compile(re.escape(ALPLAKES_POINT_URL))
MODEL = re.compile(re.escape(OPEN_METEO_URL))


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
        "address": {"state": state, "country": "Germany"},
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

    average = (await api.get_temperatures(CELL))["sst"]["average"]

    assert average == {"min": 2.0, "max": 8.0, "avg": pytest.approx(5.0)}

    # The averages belong to a day, so a refresh on the same day reuses them.
    await api.get_temperatures(CELL)
    assert len(_urls(aioclient_mock, HISTORY)) == 2
    assert len(_urls(aioclient_mock, RECENT)) == 2


async def test_averages_of_a_leap_day(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, json=_table((date(2028, 2, 29), 54.875, 8.375, 3.0)))
    aioclient_mock.get(HISTORY, json=_table())

    await SeaTemperatureAPI(hass).get_temperatures(CELL)

    # Years without an answer are skipped one by one instead of asked forever.
    urls = _urls(aioclient_mock, HISTORY)
    assert len(urls) == 10
    assert "2018-02-28" in urls[0]


async def test_a_failing_average_does_not_cost_the_reading(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, json=_month())
    aioclient_mock.get(HISTORY, status=503)

    data = await SeaTemperatureAPI(hass).get_temperatures(CELL)

    assert data["sst"]["today"] == 4.0
    assert "average" not in data["sst"]


async def test_a_login_page_is_a_failed_fetch(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A hotel network answers 200 with HTML."""
    aioclient_mock.get(RECENT, text="<html>Please log in</html>")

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


def _model(points: int, swing: float = 0.4, mean: float = 6.0, calm: int = 0) -> list:
    """An Open-Meteo answer: land with this swing, but water at the point ``calm``."""
    start = datetime.now(UTC).replace(hour=0, minute=0) - timedelta(days=29)
    hours = [f"{start + timedelta(hours=h):%Y-%m-%dT%H:00}" for h in range(30 * 24)]

    def values(change: float) -> list[float]:
        return [mean + (change / 2 if h % 24 < 12 else -change / 2) for h in range(720)]

    return [
        {
            "hourly": {
                "time": hours,
                "surface_temperature": values(0.4 if calm and i == calm else swing),
            }
        }
        for i in range(points)
    ]


def _lake(key: str, area: float, lat: float, lon: float, *filters: str) -> dict:
    return {
        "key": key,
        "area": area,
        "latitude": lat,
        "longitude": lon,
        "filters": list(filters or ("1D", "satellite")),
    }


def _lake_answer(first: date, values: list[float]) -> dict:
    times = [f"{first + timedelta(days=i)}T00:00:00+00:00" for i in range(len(values))]
    return {"time": times, "variables": {"T": {"data": values}}}


LAKES = [
    _lake("constance", 473, 47.629, 9.374),
    _lake("como", 146, 46.022, 9.266),
    _lake("lugano", 48.7, 45.99, 8.97),
    _lake("pond", 0.1, 47.55, 9.69, "satellite"),
    _lake("garda", 370, 45.58, 10.63),
    _lake("ledro", 2.2, 45.876, 10.752, "satellite"),
]
COMO = {CONF_SOURCE: SOURCE_ALPLAKES, CONF_LAKE: "como"} | {
    CONF_LATITUDE: 46.022,
    CONF_LONGITUDE: 9.266,
}


@pytest.mark.parametrize(
    ("place", "lake"),
    [
        ((47.55, 9.69), "upperconstance"),  # Lindau, 25 km from the centre
        ((45.81, 9.08), "como"),  # the town of Como, at the far end
        ((46.0, 8.95), "upperlugano"),  # the smaller lake wins at its own shore
    ],
)
async def test_an_alpine_lake_is_found_from_its_shore(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    place: tuple[float, float],
    lake: str,
) -> None:
    aioclient_mock.get(LAKE_LIST, json=LAKES)

    water = await SeaTemperatureAPI(hass).find_water(*place)

    assert water[CONF_SOURCE] == SOURCE_ALPLAKES
    assert water[CONF_LAKE] == lake


@pytest.mark.parametrize("is_lake", [True, False])
async def test_a_lake_without_a_simulation_does_not_get_the_next_one(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, is_lake: bool
) -> None:
    """Lake Ledro lies 600 m above Lake Garda, and so does the village at it."""
    aioclient_mock.get(LAKE_LIST, json=LAKES)
    aioclient_mock.get(RECENT, json=LAND)
    aioclient_mock.get(MODEL, json=_model(25, swing=8))

    assert await SeaTemperatureAPI(hass).find_water(45.87, 10.77, is_lake) is None


async def test_a_place_at_a_lake_does_not_get_a_far_sea_while_alplakes_is_down(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Velden would be tied to the Adriatic, 110 km away, for good."""
    aioclient_mock.get(LAKE_LIST, status=503)
    aioclient_mock.get(RECENT, json=_table((LATEST, 45.625, 13.625, 11.0)))

    with pytest.raises(SeaTemperatureError):
        await SeaTemperatureAPI(hass).find_water(46.613, 14.04)


@pytest.mark.parametrize("mean", [0.0, -1.5])
async def test_a_frozen_lake_is_not_called_unknown(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mean: float
) -> None:
    aioclient_mock.get(RECENT, json=LAND)
    aioclient_mock.get(MODEL, json=_model(25, mean=mean))

    with pytest.raises(FrozenLakeError):
        await SeaTemperatureAPI(hass).find_water(61.3, 28.2, True)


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
    for years in range(1, 11):
        past = _years_before(day, years)
        url = re.compile(rf"/caldonazzo/{past:%Y%m%d}0000/")
        if past.year > 2020:
            aioclient_mock.get(url, json=_lake_answer(past, [float(years)] * 30))
        else:
            aioclient_mock.get(url, status=400)
    api = SeaTemperatureAPI(hass)

    with patch("custom_components.seatemperatures.api.ALPLAKES_PAUSE", 0):
        await api.load_alplakes_history("caldonazzo", day)
        assert api.alplakes_average(day) == {"min": 1.0, "max": 5.0, "avg": 3.0}
        await api.load_alplakes_history("caldonazzo", day + timedelta(days=2))

    assert len(_urls(aioclient_mock, LAKE_POINT)) == 10


async def test_a_coast_near_the_alps_does_not_need_alplakes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(LAKE_LIST, status=503)
    aioclient_mock.get(RECENT, json=_table((LATEST, 45.375, 12.375, 8.63)))

    water = await SeaTemperatureAPI(hass).find_water(45.43, 12.33)

    assert water == {CONF_LATITUDE: 45.375, CONF_LONGITUDE: 12.375}


async def test_a_lake_waits_for_alplakes_instead_of_being_refused(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(LAKE_LIST, status=503)
    aioclient_mock.get(RECENT, json=LAND)

    with pytest.raises(SeaTemperatureError):
        await SeaTemperatureAPI(hass).find_water(47.55, 9.69)


async def test_a_lake_near_a_coast_does_not_get_the_sea(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The Baltic is within the radius a town on the coast may use."""
    aioclient_mock.get(RECENT, json=LAND)
    aioclient_mock.get(MODEL, json=_model(25, swing=8, calm=1))

    water = await SeaTemperatureAPI(hass).find_water(53.42, 12.7, is_lake=True)

    (url,) = _urls(aioclient_mock, RECENT)
    # One cell: a range of any size would include the ones around it.
    assert url.endswith("%5B(53.42)%5D%5B(12.7)%5D")
    # The second nearest point is the first that behaves like water.
    assert water[CONF_SOURCE] == SOURCE_OPEN_METEO
    assert (water[CONF_LATITUDE], water[CONF_LONGITUDE]) == (53.47, 12.7)


@pytest.mark.parametrize("model", [{"swing": 8}, {"mean": -5.9}])
async def test_land_and_impossible_lakes_are_refused(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, model: dict
) -> None:
    aioclient_mock.get(RECENT, json=LAND)
    aioclient_mock.get(MODEL, json=_model(25, **model))

    assert await SeaTemperatureAPI(hass).find_water(-15.8, -69.4, True) is None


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
    entry = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_PLACE: "Como"} | COMO)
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


async def test_readings_of_a_lake_from_the_weather_model(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Without a 10-year average, and never below freezing."""
    data = {CONF_SOURCE: SOURCE_OPEN_METEO, CONF_LATITUDE: 46.8, CONF_LONGITUDE: 17.7}
    # A single point comes without the list around it.
    aioclient_mock.get(MODEL, json=_model(1)[0])
    readings = await SeaTemperatureAPI(hass).get_temperatures(data)
    assert readings["date"] == datetime.now(UTC).date().isoformat()
    assert readings["sst"]["last_week"] == 6.0
    assert "average" not in readings["sst"]

    aioclient_mock.clear_requests()
    aioclient_mock.get(MODEL, json=_model(1, mean=-4.0)[0])
    readings = await SeaTemperatureAPI(hass).get_temperatures(data)
    assert readings["sst"]["today"] == 0.0


async def test_an_older_lake_entry_is_found_by_its_name(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The former site's successor has no lakes, so it cannot say where they are."""
    path = "/europe/germany/lindau/"
    aioclient_mock.get(LEGACY_BASE_URL + path, text="<html>All locations</html>")
    aioclient_mock.get(SEARCH, json=[_found("Lindau", "47.55", "9.69", "Bavaria")])
    aioclient_mock.get(LAKE_LIST, json=LAKES)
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
            {"name": "Nordsee", "lat": "55.0", "lon": "5.0"},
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
            aioclient_mock.get(LAKE_LIST, json=[])
            aioclient_mock.get(MODEL, json=_model(25, swing=8))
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
    aioclient_mock.get(LAKE_LIST, json=[])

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
    aioclient_mock.get(MODEL, json=_model(25, swing=8))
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
    aioclient_mock.get(MODEL, json=_model(25, swing=8))

    entry = await _setup_legacy(hass)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "Island of Sylt" in entry.reason
