"""Fixtures for all tests."""

from unittest.mock import patch

import pytest

from custom_components.seatemperatures.api import SeaTemperatureAPI


@pytest.fixture(autouse=True)
def _no_sea_state():
    """Every place at the sea asks for waves, which only some tests are about."""
    with patch.object(SeaTemperatureAPI, "get_sea_state", return_value={}):
        yield
