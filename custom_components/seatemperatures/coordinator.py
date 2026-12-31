"""Data update coordinator for the Sea Temperatures integration."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    SITE_ERROR_RETRY_AFTER,
    Place,
    SeaTemperatureAPI,
    SeaTemperatureError,
    distance_km,
    is_far_sea,
)
from .const import (
    CONF_AREA,
    CONF_COUNTRY,
    CONF_LAKE,
    CONF_LAKE_NAMES,
    CONF_PATH,
    CONF_PLACE,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_SOURCE,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
    MAX_SCAN_INTERVAL_HOURS,
    MIN_SCAN_INTERVAL_HOURS,
    SOURCE_ALPLAKES,
    SOURCE_OPEN_METEO_SEA,
)

# The package logger, not this module's: the coordinator logged through it while
# it lived in __init__.py, and a logger filter a user set up for
# custom_components.seatemperatures would not apply to a child logger's records.
_LOGGER = logging.getLogger(__package__)

# Search results of the same name within this distance are the same place.
SAME_PLACE_KM = 100

# A sea has to be this close when only the name of a place is known: within about
# one grid cell.
NAMED_SEA_KM = 20
# The former site was never asked about version 1 entries: most are coasts.
UNASKED_SEA_KM = 30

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


def noaa_store(hass: HomeAssistant, entry: ConfigEntry) -> Store[dict[str, Any] | None]:
    """Return the file with NOAA's last readings for an entry."""
    return Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")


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
        # Air, waves and current, by sensor; a lake only has the air.
        self.sea_state: dict[str, dict[str, Any]] = {}

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"seatemperatures_{location_key}",
            update_interval=async_scan_interval(entry),
        )

    async def _async_setup(self) -> None:
        """Load NOAA's last readings, in case it does not answer after a restart."""
        self._api.noaa_days = await noaa_store(
            self.hass, self.config_entry
        ).async_load()

    async def _async_get_source(self) -> Mapping[str, Any]:
        """Return the entry data, looking the water up once for an older entry.

        Entries made before NOAA became the source only know a location path. This
        is not done in async_migrate_entry, because a migration that fails while
        the network is down is not retried.
        """
        data = self.config_entry.data
        if data.get(CONF_SOURCE) == SOURCE_OPEN_METEO_SEA:
            return await self._async_return_to_noaa()
        if CONF_LATITUDE in data and CONF_LONGITUDE in data:
            return data

        advice = (
            f"No water temperature was found for {self._place_name}. "
            "Remove the entry and add the place again"
        )
        path = data.get(CONF_PATH)
        unreachable: SeaTemperatureError | None = None
        coordinates = None
        try:
            coordinates = await self._api.get_legacy_coordinates(path or "")
        except SeaTemperatureError as err:
            # It may be gone for good, so the name has to do.
            unreachable = err

        if coordinates:
            water = await self._api.find_water(*coordinates)
        else:
            water = None
            if place := await self._async_search_place():
                water = await self._api.find_water(
                    place.latitude,
                    place.longitude,
                    place.lake,
                    # The successor of the former site knows its coasts, not its
                    # lakes. What it was asked for and does not know must not
                    # become a coast.
                    coast=unreachable is not None or not path,
                )
                # Nobody is there to confirm it, so it has to be close.
                if water and is_far_sea(
                    place.latitude,
                    place.longitude,
                    water,
                    NAMED_SEA_KM if unreachable else UNASKED_SEA_KM,
                ):
                    water = None
            if water is None and unreachable is not None:
                # The search did answer, so asking again soon would not help.
                raise SeaTemperatureError(
                    f"{advice} if this does not go away. ({unreachable})",
                    SITE_ERROR_RETRY_AFTER,
                )
        if water is None:
            raise ConfigEntryError(f"{advice}.")

        self.hass.config_entries.async_update_entry(
            self.config_entry, data={**data, **water}
        )
        return self.config_entry.data

    async def _async_return_to_noaa(self) -> Mapping[str, Any]:
        """Move a place that was set up without NOAA to its cell, once it answers."""
        data = self.config_entry.data
        try:
            cell = await self._api.find_sea_cell(
                data[CONF_LATITUDE], data[CONF_LONGITUDE]
            )
        except SeaTemperatureError:
            return data
        if cell is None:
            return data
        water = {CONF_LATITUDE: cell[0], CONF_LONGITUDE: cell[1]}
        if is_far_sea(data[CONF_LATITUDE], data[CONF_LONGITUDE], water):
            return data
        moved = {key: value for key, value in data.items() if key != CONF_SOURCE}
        moved |= water
        # The id has the cell in it, so that the place cannot be added twice.
        unique_id = self.config_entry.unique_id or ""
        old_cell = f"{data[CONF_LATITUDE]}_{data[CONF_LONGITUDE]}_"
        if unique_id.startswith(old_cell):
            new_id = f"{cell[0]}_{cell[1]}_{unique_id.removeprefix(old_cell)}"
            if not self.hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN, new_id
            ):
                unique_id = new_id
        self.hass.config_entries.async_update_entry(
            self.config_entry, data=moved, unique_id=unique_id or None
        )
        return self.config_entry.data

    async def _async_search_place(self) -> Place | None:
        """Find the place of an older entry by its name and area."""
        data = self.config_entry.data
        name, area, country = (
            # The former site wrote "Island of Sylt" and "State of Rio de Janeiro".
            re.sub(r"^(Island|State) of ", "", data.get(key) or "")
            for key in (CONF_PLACE, CONF_AREA, CONF_COUNTRY)
        )
        if not name:
            return None
        # The area often ends in the country already.
        region = area if country and country in area else f"{area}, {country}"
        if area and (places := await self._api.search_places(f"{name}, {region}")):
            return places[0]

        places = await self._api.search_places(", ".join(filter(None, (name, country))))
        # The search did not know the area, so it cannot tell namesakes apart.
        if area and any(
            place.name == places[0].name
            and distance_km(
                places[0].latitude, places[0].longitude, place.latitude, place.longitude
            )
            > SAME_PLACE_KM
            for place in places
        ):
            return None
        return places[0] if places else None

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch one refresh, turning an API failure into a single logged one.

        The coordinator logs an UpdateFailed once and stays quiet while the failure
        persists, so the API layer deliberately reports nothing of its own.
        """
        # retry_after also replaces the poll interval once the entry is set up,
        # and the interval is never shorter: pass it on for the setup only.
        in_setup = self.data is None
        kept = self._api.noaa_days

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

        if self._api.noaa_days is not kept:
            await noaa_store(self.hass, self.config_entry).async_save(
                self._api.noaa_days
            )

        if "average" not in data["sst"] and data["source"] in (None, SOURCE_ALPLAKES):
            # In the background: it waits for its turn, which would hold up the setup.
            self.config_entry.async_create_background_task(
                self.hass,
                self._async_add_average(date.fromisoformat(data["date"])),
                f"{self.name} average",
            )
        if CONF_LAKE in self.config_entry.data and (
            CONF_LAKE_NAMES not in self.config_entry.data
        ):
            self.config_entry.async_create_background_task(
                self.hass, self._async_add_lake_names(), f"{self.name} lake names"
            )
        # In the background as well: the temperature does not depend on it.
        self.config_entry.async_create_background_task(
            self.hass, self._async_update_sea_state(), f"{self.name} sea state"
        )

        return data

    async def _async_add_lake_names(self) -> None:
        """Look up once what the lake is called."""
        try:
            names = await self._api.get_lake_names(self.config_entry.data[CONF_LAKE])
        except SeaTemperatureError as err:
            # The next refresh tries again.
            _LOGGER.debug("No name of the lake yet: %s", err)
            return
        self.hass.config_entries.async_update_entry(
            self.config_entry, data={**self.config_entry.data, CONF_LAKE_NAMES: names}
        )
        self.async_update_listeners()

    async def _async_update_sea_state(self) -> None:
        """Fetch the air temperature and, at the sea, the waves and the current."""
        data = self.config_entry.data
        requests = [self._api.get_air]
        # By the entry: the lake model may stand in for the temperature only.
        if data.get(CONF_SOURCE) in (None, SOURCE_OPEN_METEO_SEA):
            requests.append(self._api.get_sea_state)
        state: dict[str, dict[str, Any]] = {}
        for request in requests:
            try:
                state |= await request(data)
            except SeaTemperatureError as err:
                _LOGGER.debug("No air temperature, waves or current: %s", err)
        self.sea_state = state
        self.async_update_listeners()

    async def _async_add_average(self, day: date) -> None:
        """Load the history of the place and add its average to the current data."""
        source = self.config_entry.data
        try:
            await self._api.load_history(source, day)
        except SeaTemperatureError as err:
            # The next refresh goes on where this one stopped.
            _LOGGER.debug("No 10-year average yet: %s", err)
            return

        average = self._api.average(source, day)
        if average and self.data and self.data["date"] == day.isoformat():
            self.data = {
                **self.data,
                "sst": {**self.data["sst"], "average": average},
            }
            self.async_update_listeners()
