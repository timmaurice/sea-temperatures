"""A real Home Assistant for the tests, built from the core's own setup code.

pytest-homeassistant-custom-component pins one exact core and lags behind its
releases, so the suite could not follow Home Assistant. This builds the same
kind of instance with the steps bootstrap runs, against whatever core is
installed.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import pytest
from homeassistant import config_entries, loader
from homeassistant.bootstrap import async_load_base_functionality
from homeassistant.core import HomeAssistant

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@pytest.fixture
async def hass(tmp_path: Path) -> AsyncGenerator[HomeAssistant]:
    """Return a running-loop Home Assistant that loads custom_components/."""
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    loader.async_setup(hass)
    assert await async_load_base_functionality(hass)
    # The integration depends on http. No test serves HTTP, and a real http
    # setup binds port 8123 and probes the network, so count it as loaded.
    hass.config.components.add("http")
    yield hass
    await hass.async_stop(force=True)


class MockConfigEntry(config_entries.ConfigEntry):
    """A config entry with defaults for every field a test does not care about."""

    def __init__(
        self,
        *,
        domain: str,
        data: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        title: str = "Mock Title",
        unique_id: str | None = None,
        version: int = 1,
        minor_version: int = 1,
        source: str = config_entries.SOURCE_USER,
    ) -> None:
        """Initialize."""
        super().__init__(
            data=data or {},
            discovery_keys=MappingProxyType({}),
            domain=domain,
            minor_version=minor_version,
            options=options or {},
            source=source,
            subentries_data=None,
            title=title,
            unique_id=unique_id,
            version=version,
        )

    def add_to_hass(self, hass: HomeAssistant) -> None:
        """Register the entry without setting it up, as a stored entry would be.

        The manager has no public call for that: `async_add` also sets it up.
        """
        hass.config_entries._entries[self.entry_id] = self
