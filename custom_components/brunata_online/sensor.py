"""Sensor platform for Home Assistant Brunata Online."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import BrunataOnlineDataUpdateCoordinator, statistic_id_for_meter


def _build_device_info(meter: dict[str, Any]) -> DeviceInfo:
    """Build Home Assistant DeviceInfo for a Brunata physical meter."""
    kind_label = meter["kind"].capitalize()
    return DeviceInfo(
        identifiers={(DOMAIN, meter["meter_id"])},
        manufacturer="Brunata",
        model=f"Meter {meter['meter_no']}",
        name=f"Brunata {kind_label}",
        suggested_area=meter.get("placement") or None,
    )


def _sensor_spec_for_kind(kind: str) -> tuple[SensorDeviceClass, str, int]:
    """Return (device_class, native_unit, suggested_display_precision)."""
    if kind == "water":
        return (SensorDeviceClass.WATER, UnitOfVolume.CUBIC_METERS, 3)
    return (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, 1)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Brunata Online sensor entities dynamically per meter."""
    coordinator: BrunataOnlineDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    meters: dict[str, dict[str, Any]] = coordinator.data.get("meters") or {}

    entities: list[SensorEntity] = []
    for meter_id, meter in meters.items():
        entities.append(BrunataMeterSensor(coordinator, meter_id, meter))
        entities.append(BrunataLastReadingSensor(coordinator, meter_id, meter))

    async_add_entities(entities)


class BrunataMeterSensor(CoordinatorEntity[BrunataOnlineDataUpdateCoordinator], SensorEntity):
    """Cumulative meter reading sensor (TOTAL_INCREASING)."""

    _attr_has_entity_name = True
    _attr_name = "Meter"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(
        self,
        coordinator: BrunataOnlineDataUpdateCoordinator,
        meter_id: str,
        initial_meter: dict[str, Any],
    ) -> None:
        """Initialize cumulative meter sensor."""
        super().__init__(coordinator)
        self._meter_id = meter_id
        device_class, unit, precision = _sensor_spec_for_kind(initial_meter["kind"])
        self._attr_unique_id = f"{DOMAIN}_{meter_id}_meter"
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit
        self._attr_suggested_display_precision = precision
        self._attr_device_info = _build_device_info(initial_meter)

    def _get_meter(self) -> dict[str, Any] | None:
        return (self.coordinator.data.get("meters") or {}).get(self._meter_id)

    @property
    def native_value(self) -> float | None:
        """Return the cumulative lifetime meter reading."""
        meter = self._get_meter()
        return meter.get("reading_value") if meter else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return rich meter metadata and last daily consumption."""
        meter = self._get_meter()
        if not meter:
            return {}
        return {
            "meter_id": meter.get("meter_id"),
            "meter_no": meter.get("meter_no"),
            "placement": meter.get("placement"),
            "allocation_unit": meter.get("allocation_unit"),
            "transmitting": meter.get("transmitting"),
            "reading_date": meter.get("reading_date"),
            "last_daily_consumption": meter.get("last_daily_consumption"),
            "last_daily_date": meter.get("last_daily_date"),
            "statistic_id": statistic_id_for_meter(meter),
        }


class BrunataLastReadingSensor(
    CoordinatorEntity[BrunataOnlineDataUpdateCoordinator], SensorEntity
):
    """Diagnostic timestamp sensor showing when Brunata last read the meter."""

    _attr_has_entity_name = True
    _attr_name = "Last reading"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: BrunataOnlineDataUpdateCoordinator,
        meter_id: str,
        initial_meter: dict[str, Any],
    ) -> None:
        """Initialize diagnostic last-reading sensor."""
        super().__init__(coordinator)
        self._meter_id = meter_id
        self._attr_unique_id = f"{DOMAIN}_{meter_id}_last_reading"
        self._attr_device_info = _build_device_info(initial_meter)

    @property
    def native_value(self) -> datetime | None:
        """Return timezone-aware timestamp of the last meter reading."""
        meter = (self.coordinator.data.get("meters") or {}).get(self._meter_id)
        raw_date = meter.get("reading_date") if meter else None
        if not raw_date:
            return None
        return dt_util.parse_datetime(raw_date)
