"""Global fixtures for Home Assistant Brunata Online integration."""
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest


class _SubscriptableBase:
    @classmethod
    def __class_getitem__(cls, item):
        return cls


class _StubDataUpdateCoordinator(_SubscriptableBase):
    def __init__(self, hass=None, logger=None, name=None, update_interval=None):
        self.hass = hass
        self.data = {}
        self.update_interval = update_interval


class _StubCoordinatorEntity(_SubscriptableBase):
    def __init__(self, coordinator):
        self.coordinator = coordinator


# Mock homeassistant module tree for standalone unit tests
module_mock = MagicMock()
for mod_name in (
    "homeassistant",
    "homeassistant.config_entries",
    "homeassistant.const",
    "homeassistant.core",
    "homeassistant.exceptions",
    "homeassistant.components",
    "homeassistant.components.button",
    "homeassistant.components.recorder",
    "homeassistant.components.recorder.models",
    "homeassistant.components.recorder.statistics",
    "homeassistant.components.sensor",
    "homeassistant.helpers",
    "homeassistant.helpers.aiohttp_client",
    "homeassistant.helpers.device_registry",
    "homeassistant.helpers.entity_platform",
    "homeassistant.util",
):
    sys.modules.setdefault(mod_name, module_mock)

sys.modules.setdefault(
    "homeassistant.helpers.update_coordinator",
    SimpleNamespace(
        DataUpdateCoordinator=_StubDataUpdateCoordinator,
        CoordinatorEntity=_StubCoordinatorEntity,
        UpdateFailed=Exception,
    ),
)


@pytest.fixture
def anyio_backend():
    return "asyncio"
