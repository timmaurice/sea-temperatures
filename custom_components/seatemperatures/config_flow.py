from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from homeassistant.util import slugify

from .api import (
    Place,
    SeaTemperatureAPI,
    SeaTemperatureError,
    distance_km,
    is_far_sea,
)
from .const import (
    CONF_AREA,
    CONF_COUNTRY,
    CONF_DISPLAY_NAME,
    CONF_PLACE,
    CONF_SCAN_INTERVAL_HOURS,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
    MAX_SCAN_INTERVAL_HOURS,
    MIN_SCAN_INTERVAL_HOURS,
)

_LOGGER = logging.getLogger(__name__)

CONF_QUERY = "query"
CONF_RESULT = "result"


class SeaTemperatureConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Sea Temperature."""

    VERSION = 4

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> SeaTemperatureOptionsFlow:
        """Return the options flow handler."""
        return SeaTemperatureOptionsFlow()

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._query = ""
        self._places: list[Place] = []
        self._place: Place
        self._water: dict[str, Any] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Search for a place by name."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._query = user_input[CONF_QUERY].strip()
            try:
                self._places = (
                    await SeaTemperatureAPI(self.hass).search_places(self._query)
                    if self._query
                    else []
                )
            except SeaTemperatureError as err:
                _LOGGER.warning("The place search failed: %s", err)
                errors["base"] = "search_failed"
            else:
                if self._places:
                    return await self.async_step_pick()
                errors[CONF_QUERY] = "not_found"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {vol.Required(CONF_QUERY, default=self._query): TextSelector()}
            ),
            errors=errors,
        )

    async def async_step_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Pick one of the places found, or search again."""
        errors: dict[str, str] = {}

        if user_input is not None:
            if user_input[CONF_QUERY].strip() != self._query:
                return await self.async_step_user(user_input)

            self._place = self._places[int(user_input[CONF_RESULT])]
            try:
                self._water = await SeaTemperatureAPI(self.hass).find_water(
                    self._place.latitude, self._place.longitude, self._place.lake
                )
            except SeaTemperatureError as err:
                _LOGGER.warning("Looking up the water failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                if self._water is None:
                    errors[CONF_RESULT] = "no_sea"
                elif is_far_sea(
                    self._place.latitude, self._place.longitude, self._water
                ):
                    return await self.async_step_far()
                else:
                    return await self._async_create()

        names = [
            f"💧 {place.display_name}" if place.is_lake else place.display_name
            for place in self._places
        ]
        options = [
            SelectOptionDict(
                value=str(index),
                # Same name in the same area: only the position tells them apart.
                label=f"{name} [{place.latitude:.2f}, {place.longitude:.2f}]"
                if names.count(name) > 1
                else name,
            )
            for index, (name, place) in enumerate(zip(names, self._places, strict=True))
        ]
        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_RESULT, default="0"): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.LIST
                        )
                    ),
                    vol.Required(CONF_QUERY, default=self._query): TextSelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_far(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask before a place, perhaps at a lake, gets the sea from far away."""
        if user_input is not None:
            return await self._async_create()

        distance = distance_km(
            self._place.latitude,
            self._place.longitude,
            self._water[CONF_LATITUDE],
            self._water[CONF_LONGITUDE],
        )
        return self.async_show_form(
            step_id="far",
            data_schema=vol.Schema({}),
            description_placeholders={
                "place": self._place.display_name,
                "distance": str(round(distance)),
            },
        )

    async def _async_create(self) -> FlowResult:
        """Create the entry for the picked place."""
        place, water = self._place, self._water
        # With the name in it, two beaches in one cell can both be added.
        await self.async_set_unique_id(
            f"{water[CONF_LATITUDE]}_{water[CONF_LONGITUDE]}_{slugify(place.name)}"
        )
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=f"{place.display_name} Sea Temperature",
            data={
                CONF_COUNTRY: place.country,
                CONF_AREA: place.area,
                CONF_PLACE: place.name,
                CONF_DISPLAY_NAME: place.display_name,
                **water,
            },
        )


class SeaTemperatureOptionsFlow(config_entries.OptionsFlowWithReload):
    """Let an existing entry be re-tuned without being deleted.

    Only the poll interval is offered. Repointing an entry at a different beach
    is deliberately *not* an option: keeping the entity while swapping the place
    would splice two locations' readings into one long-term statistic - the
    history this flow exists to protect. A different place is a different entry.

    The coordinator reads the interval once, at setup, so the entry has to be
    reloaded after a save; the base class does that.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the options step."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_SCAN_INTERVAL_HOURS: int(user_input[CONF_SCAN_INTERVAL_HOURS])
                }
            )

        current = self.config_entry.options.get(
            CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS
        )

        data_schema = vol.Schema(
            {
                vol.Required(CONF_SCAN_INTERVAL_HOURS, default=current): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL_HOURS,
                        max=MAX_SCAN_INTERVAL_HOURS,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="h",
                    )
                ),
            }
        )

        return self.async_show_form(
            step_id="init", data_schema=data_schema, last_step=True
        )
