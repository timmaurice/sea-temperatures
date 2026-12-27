from __future__ import annotations

import re
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.seatemperatures.api import (
    SeaTemperatureAPI,
    SeaTemperatureError,
)
from custom_components.seatemperatures.const import (
    CONF_AREA,
    CONF_COUNTRY,
    CONF_DISPLAY_NAME,
    CONF_PATH,
    CONF_PLACE,
    DATASET_HISTORY,
    DATASET_RECENT,
    DOMAIN,
    LEGACY_BASE_URL,
    SEARCH_URL,
)
from custom_components.seatemperatures.parser import validate_location_path

RECENT = re.compile(DATASET_RECENT)
HISTORY = re.compile(DATASET_HISTORY)
PATH = "/europe/germany/island-of-sylt/"
LEGACY_PAGE = '{"@type":"GeoCoordinates","latitude":54.9085342,"longitude":8.3098216}'
LATEST = date(2026, 12, 25)


@pytest.fixture(autouse=True)
def _no_card_registration(enable_custom_integrations: None):
    """The card registration in async_setup is not what is under test."""
    with patch("custom_components.seatemperatures.async_setup", return_value=True):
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

    data = await SeaTemperatureAPI(hass).get_temperatures(54.875, 8.375)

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

    data = await SeaTemperatureAPI(hass).get_temperatures(54.875, 8.375)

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

    average = (await api.get_temperatures(54.875, 8.375))["sst"]["average"]

    assert average == {"min": 2.0, "max": 8.0, "avg": pytest.approx(5.0)}

    # The averages belong to a day, so a refresh on the same day reuses them.
    await api.get_temperatures(54.875, 8.375)
    assert len(_urls(aioclient_mock, HISTORY)) == 2
    assert len(_urls(aioclient_mock, RECENT)) == 2


async def test_averages_of_a_leap_day(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, json=_table((date(2028, 2, 29), 54.875, 8.375, 3.0)))
    aioclient_mock.get(HISTORY, json=_table())

    await SeaTemperatureAPI(hass).get_temperatures(54.875, 8.375)

    # Years without an answer are skipped one by one instead of asked forever.
    urls = _urls(aioclient_mock, HISTORY)
    assert len(urls) == 10
    assert "2018-02-28" in urls[0]


async def test_a_failing_average_does_not_cost_the_reading(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RECENT, json=_month())
    aioclient_mock.get(HISTORY, status=503)

    data = await SeaTemperatureAPI(hass).get_temperatures(54.875, 8.375)

    assert data["sst"]["today"] == 4.0
    assert "average" not in data["sst"]


async def test_a_login_page_is_a_failed_fetch(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A hotel network answers 200 with HTML."""
    aioclient_mock.get(RECENT, text="<html>Please log in</html>")

    with pytest.raises(SeaTemperatureError):
        await SeaTemperatureAPI(hass).get_temperatures(54.875, 8.375)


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


# --- config flow ---------------------------------------------------------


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


async def test_an_older_entry_waits_while_the_former_site_is_down(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(LEGACY_BASE_URL + PATH, status=503)

    entry = await _setup_legacy(hass)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert CONF_LATITUDE not in entry.data


@pytest.mark.parametrize("page", ["<html>All locations</html>", LEGACY_PAGE])
async def test_an_older_entry_that_cannot_be_moved_says_so(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, page: str
) -> None:
    """Either the place is unknown there, or it is a lake NOAA has no value for."""
    aioclient_mock.get(LEGACY_BASE_URL + PATH, text=page)
    aioclient_mock.get(RECENT, json=LAND)

    entry = await _setup_legacy(hass)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "Island of Sylt" in entry.reason
