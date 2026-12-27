"""Data update coordinator for the Sea Temperatures integration."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import SITE_ERROR_RETRY_AFTER, SeaTemperatureAPI, SeaTemperatureError
from .const import (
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
    except (TypeError, ValueError):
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

    async def _async_get_cell(self) -> tuple[float, float]:
        """Return the grid cell to read, looking it up once for an older entry.

        Entries made before NOAA became the source only know a location path. This
        is not done in async_migrate_entry, because a migration that fails while
        the network is down is not retried.
        """
        data = self.config_entry.data
        if CONF_LATITUDE in data and CONF_LONGITUDE in data:
            return data[CONF_LATITUDE], data[CONF_LONGITUDE]

        coordinates = await self._api.get_legacy_coordinates(data.get(CONF_PATH, ""))
        cell = await self._api.find_sea_cell(*coordinates) if coordinates else None
        if cell is None:
            raise ConfigEntryError(
                f"No sea temperature is available for {self._place_name} any more. "
                "Remove the entry and add the place again."
            )

        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={**data, CONF_LATITUDE: cell[0], CONF_LONGITUDE: cell[1]},
        )
        return cell

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch one refresh, turning an API failure into a single logged one.

        The coordinator logs an UpdateFailed once and stays quiet while the failure
        persists, so the API layer deliberately reports nothing of its own.
        """
        # retry_after also replaces the poll interval once the entry is set up,
        # and the interval is never shorter: pass it on for the setup only.
        in_setup = self.data is None

        try:
            latitude, longitude = await self._async_get_cell()
            data = await self._api.get_temperatures(latitude, longitude)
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

        return data
