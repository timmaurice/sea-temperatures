"""Fixtures for all tests."""

from unittest.mock import patch

import pytest

from custom_components.seatemperatures.api import SeaTemperatureAPI


@pytest.fixture(autouse=True)
def _no_files(hass_storage):
    """NOAA's last readings are stored, which must not reach the next test."""


@pytest.fixture(autouse=True)
def _no_sea_state():
    """Every place asks for the air and waves, which only some tests are about."""
    with (
        patch.object(SeaTemperatureAPI, "get_sea_state", return_value={}),
        patch.object(SeaTemperatureAPI, "get_air", return_value={}),
    ):
        yield
