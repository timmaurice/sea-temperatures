from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
    UnitOfLength,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from . import build_unique_id, entry_location_key
from .const import (
    ATTRIBUTIONS,
    CONF_AREA,
    CONF_COUNTRY,
    CONF_DISPLAY_NAME,
    CONF_LAKE_NAMES,
    CONF_PLACE,
    CONF_SOURCE,
    DOMAIN,
    NOAA_INFO_URL,
    SOURCE_INFO_URLS,
    SOURCE_NAMES,
    SOURCE_OPEN_METEO_SEA,
)
from .coordinator import SeaTemperatureConfigEntry, SeaTemperatureCoordinator

# The coordinator does the one fetch per location; the sensor only reads its
# data and has no update method or action of its own, so nothing to serialise.
PARALLEL_UPDATES = 0


# Single sensor per place, representing "Today's Temperature"
SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="today",
        # No name and no icon: with has_entity_name, HA names an unnamed sensor
        # after its device class ("Temperature", "Temperatur", ...) in the
        # user's language, and the temperature device class brings the
        # mdi:thermometer default icon with it.
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)

# Added once there is a value: not every sea is in the models, and a lake only has the air.
# The keys are those of the sea state, and must not contain "_" (see the migration).
SEA_STATE_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="air",
        translation_key="air",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="waves",
        translation_key="waves",
        native_unit_of_measurement=UnitOfLength.METERS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="current",
        translation_key="current",
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.SPEED,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SeaTemperatureConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Sea Temperature sensor entry."""
    coordinator = entry.runtime_data

    sensors = [
        SeaTemperatureSensor(coordinator, entry, description) for description in SENSORS
    ]

    async_add_entities(sensors)

    added: set[str] = set()

    @callback
    def add_sea_state() -> None:
        new = [
            description
            for description in SEA_STATE_SENSORS
            if description.key in coordinator.sea_state.keys() - added
        ]
        added.update(description.key for description in new)
        if new:
            async_add_entities(
                SeaStateSensor(coordinator, entry, description) for description in new
            )

    entry.async_on_unload(coordinator.async_add_listener(add_sea_state))
    add_sea_state()


class SeaTemperatureSensor(CoordinatorEntity, SensorEntity):
    """Representation of a Sea Temperature Sensor."""

    _attr_has_entity_name = True
    # The 30-point chart series is the same on every poll; the card reads it from
    # the live state, so one copy per state write would only bloat the recorder.
    _unrecorded_attributes = frozenset({"charts"})

    def __init__(
        self,
        coordinator: SeaTemperatureCoordinator,
        entry: SeaTemperatureConfigEntry,
        description: SensorEntityDescription,
    ):
        super().__init__(coordinator)
        self.entity_description = description
        self._entry = entry
        self._place_name = entry.data.get(CONF_PLACE, "Unknown")
        # Shared with the unique_id migration, so both sides agree on the id.
        self._location_key = entry_location_key(entry)

        place_prefix = slugify(self._place_name)

        # Slugified: the raw location path produced ids like
        # "seatemperatures_/europe/germany/island-of-sylt/_today". Entry
        # version 4 rewrites the registry, so existing entities keep their
        # entity_id and their history.
        self._attr_unique_id = build_unique_id(self._location_key, description.key)
        self.entity_id = f"sensor.{DOMAIN}_{place_prefix}_{description.key}"

    @property
    def attribution(self) -> str | None:
        """Return the credit for the source of the current reading."""
        data = self.coordinator.data or self._entry.data
        return ATTRIBUTIONS.get(data.get(CONF_SOURCE))

    @property
    def native_value(self) -> float | None:
        """Return the state of the sensor."""
        # native_value is read on every state write, so nothing here logs the
        # payload: it carries the 30-point chart series, and one place turned
        # debug logging for this integration into an unreadable wall of numbers.
        if not self.coordinator.data:
            return None

        return self.coordinator.data["sst"].get(self.entity_description.key)

    @property
    def extra_state_attributes(self):
        """Return the state attributes."""
        if not self.coordinator.data:
            return None

        data = self.coordinator.data
        sst_data = data["sst"]

        attrs = {}
        for attr_key in ["yesterday", "last_week"]:
            if attr_key in sst_data:
                attrs[attr_key] = sst_data[attr_key]

        if "date" in data:
            attrs["date"] = data["date"]

        if "average" in sst_data:
            for avg_key in ["min", "max", "avg"]:
                if avg_key in sst_data["average"]:
                    attrs[f"average_{avg_key}"] = round(sst_data["average"][avg_key], 2)

        if "charts" in data:
            attrs["charts"] = data["charts"]

        attrs["source"] = SOURCE_NAMES[data.get(CONF_SOURCE)]
        # Missing where the source does not say.
        if data.get("ice") is not None:
            attrs["ice"] = data["ice"]
        # Where the reading is for, which is not exactly the place.
        for key in (ATTR_LATITUDE, ATTR_LONGITUDE):
            if key in self._entry.data:
                attrs[key] = self._entry.data[key]
        attrs["place"] = self._place_name
        # Which of these are known depends on how the entry was made.
        for key in (CONF_COUNTRY, CONF_AREA):
            if key in self._entry.data:
                attrs[key] = self._entry.data[key]
        if names := self._entry.data.get(CONF_LAKE_NAMES):
            language = self.hass.config.language[:2].upper()
            if name := names.get(language) or names.get("EN"):
                attrs["lake"] = name

        return attrs

    @property
    def device_info(self):
        """Return device information."""
        return {
            "identifiers": {(DOMAIN, self._location_key)},
            "name": self._entry.data.get(CONF_DISPLAY_NAME) or self._place_name,
            "manufacturer": "Sea Temperatures",
            "model": "Sea Temperature Monitor",
            "configuration_url": SOURCE_INFO_URLS.get(
                self._entry.data.get(CONF_SOURCE), NOAA_INFO_URL
            ),
        }


class SeaStateSensor(SeaTemperatureSensor):
    """The air temperature at a place, or the waves or the current by the sea."""

    @property
    def _reading(self) -> dict[str, Any]:
        return self.coordinator.sea_state.get(self.entity_description.key, {})

    @property
    def available(self) -> bool:
        """Return whether there is a value: it comes apart from the temperature."""
        return super().available and bool(self._reading)

    @property
    def attribution(self) -> str:
        """Return the credit, which is never NOAA's."""
        return ATTRIBUTIONS[SOURCE_OPEN_METEO_SEA]

    @property
    def native_value(self) -> float | None:
        """Return the temperature, the wave height or the speed of the current."""
        return self._reading.get("value")

    @property
    def extra_state_attributes(self) -> dict[str, float | str]:
        """Return the time, the direction in degrees and the period in seconds."""
        return {
            key: value
            for key, value in self._reading.items()
            if key != "value" and value is not None
        }
