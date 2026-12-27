"""Data update coordinator for the Sea Temperatures integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import SITE_ERROR_RETRY_AFTER, SeaTemperatureAPI, SeaTemperatureError
from .const import (
    CONF_COUNTRY,
    CONF_LAKE,
    CONF_PATH,
    CONF_PLACE,
    CONF_SCAN_INTERVAL_HOURS,
    DEFAULT_SCAN_INTERVAL_HOURS,
    MAX_SCAN_INTERVAL_HOURS,
    MIN_SCAN_INTERVAL_HOURS,
)

# The package logger, not this module's: the coordinator logged through it while
# it lived in __init__.py, and a logger filter a user set up for
# custom_components.seatemperatures would not apply to a child logger's records.
_LOGGER = logging.getLogger(__package__)

# The coordinator is the only per-entry state, so it lives on the entry itself.
type SeaTemperatureConfigEntry = ConfigEntry[SeaTemperatureCoordinator]


def async_scan_interval(entry: ConfigEntry) -> timedelta:
    """Return the poll interval for an entry, honouring the options flow."""
    hours = entry.options.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS)
    try:
        hours = int(hours)
    except TypeError, ValueError:
        hours = DEFAULT_SCAN_INTERVAL_HOURS
    if not MIN_SCAN_INTERVAL_HOURS <= hours <= MAX_SCAN_INTERVAL_HOURS:
        # The options flow bounds the form, but a hand-edited or older stored
        # value reaches this reader directly - clamp both ends, not just the
        # one that would hammer the site.
        hours = DEFAULT_SCAN_INTERVAL_HOURS
    return timedelta(hours=hours)


class SeaTemperatureCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetch the readings of one location, once per poll interval."""

    config_entry: SeaTemperatureConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SeaTemperatureConfigEntry,
        location_key: str,
    ) -> None:
        """Set up the coordinator for one config entry.

        ``location_key`` is passed in rather than derived here because
        ``entry_location_key`` lives in ``__init__.py``, which imports this
        module.
        """
        self._place_name = entry.data.get(CONF_PLACE, "Unknown")
        self._api = SeaTemperatureAPI(hass)

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"seatemperatures_{location_key}",
            update_interval=async_scan_interval(entry),
        )

    async def _async_get_source(self) -> Mapping[str, Any]:
        """Return the entry data, looking the water up once for an older entry.

        Entries made before NOAA became the source only know a location path. This
        is not done in async_migrate_entry, because a migration that fails while
        the network is down is not retried.
        """
        data = self.config_entry.data
        if CONF_LATITUDE in data and CONF_LONGITUDE in data:
            return data

        water = None
        if coordinates := await self._api.get_legacy_coordinates(
            data.get(CONF_PATH, "")
        ):
            water = await self._api.find_water(*coordinates)
        elif places := await self._api.search_places(
            # The former site's successor has no lakes, so those go by name.
            ", ".join(filter(None, (data.get(CONF_PLACE), data.get(CONF_COUNTRY))))
        ):
            place = places[0]
            water = await self._api.find_water(
                place.latitude, place.longitude, place.is_lake
            )
        if water is None:
            raise ConfigEntryError(
                f"No water temperature is available for {self._place_name} any more. "
                "Remove the entry and add the place again."
            )

        self.hass.config_entries.async_update_entry(
            self.config_entry, data={**data, **water}
        )
        return self.config_entry.data

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch one refresh, turning an API failure into a single logged one.

        The coordinator logs an UpdateFailed once and stays quiet while the failure
        persists, so the API layer deliberately reports nothing of its own.
        """
        # retry_after also replaces the poll interval once the entry is set up,
        # and the interval is never shorter: pass it on for the setup only.
        in_setup = self.data is None

        try:
            data = await self._api.get_temperatures(await self._async_get_source())
        except SeaTemperatureError as err:
            raise UpdateFailed(
                str(err), retry_after=err.retry_after if in_setup else None
            ) from err

        # 0.0 °C is a valid reading, so test for None, not falsiness.
        if not data or data.get("sst", {}).get("today") is None:
            raise UpdateFailed(
                f"Failed to fetch data for place {self._place_name}",
                retry_after=SITE_ERROR_RETRY_AFTER if in_setup else None,
            )

        lake = self.config_entry.data.get(CONF_LAKE)
        if lake and "average" not in data["sst"]:
            # In the background: with its pauses it would hold up the setup.
            self.config_entry.async_create_background_task(
                self.hass,
                self._async_add_lake_average(lake, date.fromisoformat(data["date"])),
                f"{self.name} average",
            )

        return data

    async def _async_add_lake_average(self, lake: str, day: date) -> None:
        """Load the history of a lake and add its average to the current data."""
        try:
            await self._api.load_alplakes_history(lake, day)
        except SeaTemperatureError as err:
            # The next refresh goes on where this one stopped.
            _LOGGER.debug("No 10-year average yet: %s", err)
            return

        average = self._api.alplakes_average(day)
        if average and self.data and self.data["date"] == day.isoformat():
            self.data = {
                **self.data,
                "sst": {**self.data["sst"], "average": average},
            }
            self.async_update_listeners()
