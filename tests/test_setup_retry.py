"""How often a beach is asked for again when its first fetch fails.

These run against a real Home Assistant instance, because the schedule under
test is the one its setup retry keeps.
"""

from __future__ import annotations

import re
from datetime import timedelta
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.seatemperatures.const import (
    CONF_PLACE,
    CONF_SCAN_INTERVAL_HOURS,
    DATASET_HISTORY,
    DATASET_RECENT,
    DOMAIN,
    OPEN_METEO_SEA_URL,
)

RECENT = re.compile(DATASET_RECENT)
HISTORY = re.compile(DATASET_HISTORY)
SEA = re.compile(re.escape(OPEN_METEO_SEA_URL))
EMPTY = {"table": {"rows": []}}
READING = {"table": {"rows": [["2026-12-25T12:00:00Z", 0, 55.625, 12.625, 4.44]]}}


@pytest.fixture(autouse=True)
def _no_card_registration(enable_custom_integrations: None):
    """The card registration in async_setup is not what is under test."""
    with patch("custom_components.seatemperatures.async_setup", return_value=True):
        yield


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="55.625_12.625_copenhagen",
        data={
            CONF_PLACE: "Copenhagen",
            CONF_LATITUDE: 55.625,
            CONF_LONGITUDE: 12.625,
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _requests_after(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    minutes: int,
) -> int:
    """Let the time pass in steps of 5 s, the shortest wait core uses."""
    for _ in range(minutes * 12):
        freezer.tick(timedelta(seconds=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    return sum(1 for call in aioclient_mock.mock_calls if RECENT.search(str(call[1])))


@pytest.mark.parametrize(
    "answer",
    [
        {"status": 503},
        {"status": 429, "headers": {"Retry-After": "60"}},
        {"status": 503, "headers": {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}},
        {"text": "<html>down for maintenance</html>"},
        {"json": EMPTY},
        {"exc": TimeoutError()},
    ],
)
async def test_a_failing_site_is_left_alone_for_an_hour(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    answer: dict,
) -> None:
    """Core alone would ask about a dozen times in that hour."""
    aioclient_mock.get(RECENT, **answer)
    aioclient_mock.get(SEA, status=503)
    entry = await _setup(hass)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert await _requests_after(hass, freezer, aioclient_mock, 59) == 1

    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, json=READING)
    aioclient_mock.get(HISTORY, json=EMPTY)
    assert await _requests_after(hass, freezer, aioclient_mock, 2) == 1
    assert entry.state is ConfigEntryState.LOADED


async def test_a_longer_retry_after_is_honoured(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The site knows better than we do when it wants the next request."""
    aioclient_mock.get(RECENT, status=429, headers={"Retry-After": "7200"})
    aioclient_mock.get(SEA, status=503)
    await _setup(hass)

    assert await _requests_after(hass, freezer, aioclient_mock, 119) == 1
    assert await _requests_after(hass, freezer, aioclient_mock, 2) == 2


async def test_an_unreachable_site_is_retried_soon(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """No request arrived, so there is nobody to spare - and the user's own
    network may be back any second."""
    aioclient_mock.get(
        RECENT,
        exc=aiohttp.ClientConnectorError(MagicMock(), OSError("no route to host")),
    )
    aioclient_mock.get(SEA, exc=aiohttp.ClientError("no network"))
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, json=READING)
    aioclient_mock.get(HISTORY, json=EMPTY)
    await _requests_after(hass, freezer, aioclient_mock, 1)
    assert entry.state is ConfigEntryState.LOADED


async def test_a_failed_poll_keeps_the_poll_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A wait shorter than the interval would make an outage cost the site more
    requests than a healthy day."""
    aioclient_mock.get(RECENT, json=READING)
    aioclient_mock.get(HISTORY, json=EMPTY)
    await _setup(hass)

    aioclient_mock.clear_requests()
    aioclient_mock.get(RECENT, status=503)
    # One poll after 2 h, one after 4 h.
    assert await _requests_after(hass, freezer, aioclient_mock, 5 * 60) == 2


async def test_saving_the_options_applies_the_new_interval(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The coordinator reads the interval once, at setup, so a new interval only
    takes effect if saving the options reloads the entry."""
    aioclient_mock.get(RECENT, json=READING)
    aioclient_mock.get(HISTORY, json=EMPTY)
    entry = await _setup(hass)
    assert entry.runtime_data.update_interval == timedelta(hours=2)

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        flow["flow_id"], {CONF_SCAN_INTERVAL_HOURS: 6}
    )
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.update_interval == timedelta(hours=6)
