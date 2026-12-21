"""Button platform for Home Assistant Brunata Online."""
from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import BrunataOnlineDataUpdateCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Brunata Online refresh button."""
    coordinator: BrunataOnlineDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    meters: dict[str, dict[str, Any]] = coordinator.data.get("meters") or {}
    if not meters:
        return
    # Attach one refresh button to the first meter device
    first_meter = next(iter(meters.values()))
    async_add_entities([BrunataRefreshButton(coordinator, entry.entry_id, first_meter)])


class BrunataRefreshButton(
    CoordinatorEntity[BrunataOnlineDataUpdateCoordinator], ButtonEntity
):
    """Button to trigger an immediate Brunata Online refresh."""

    _attr_has_entity_name = True
    _attr_name = "Refresh data"
    _attr_icon = "mdi:refresh"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: BrunataOnlineDataUpdateCoordinator,
        entry_id: str,
        anchor_meter: dict[str, Any],
    ) -> None:
        """Initialize the refresh button."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{entry_id}_refresh"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, anchor_meter["meter_id"])},
        )

    async def async_press(self) -> None:
        """Handle button press."""
        await self.coordinator.async_request_refresh()
