"""Tests for Brunata Online sensors and coordinator helpers."""
from datetime import datetime, timezone
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


class MockEntity:
    @classmethod
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, *args, **kwargs):
        pass


class MockCoordinatorEntity(MockEntity):
    def __init__(self, coordinator):
        super().__init__()
        self.coordinator = coordinator


class MockSensorEntity(MockEntity):
    pass


class MockCoordinator:
    @classmethod
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass=None, logger=None, name=None, update_interval=None):
        self.data = {}
        self.update_interval = update_interval


@pytest.fixture(name="sensor_module", autouse=True)
def sensor_module_fixture():
    mock_ha_const = SimpleNamespace(
        Platform=SimpleNamespace(SENSOR="sensor", BUTTON="button"),
        UnitOfEnergy=SimpleNamespace(KILO_WATT_HOUR="kWh"),
        UnitOfVolume=SimpleNamespace(CUBIC_METERS="m³", LITERS="L"),
        EntityCategory=SimpleNamespace(DIAGNOSTIC="diagnostic"),
    )
    mock_sensor = SimpleNamespace(
        SensorEntity=MockSensorEntity,
        SensorDeviceClass=SimpleNamespace(ENERGY="energy", WATER="water", TIMESTAMP="timestamp"),
        SensorStateClass=SimpleNamespace(TOTAL_INCREASING="total_increasing"),
    )
    mock_dt = SimpleNamespace(
        parse_datetime=lambda s: datetime.fromisoformat(s) if s else None,
        now=lambda: datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc),
        as_local=lambda d: d,
        as_utc=lambda d: d.astimezone(timezone.utc),
    )
    mock_coord_mod = SimpleNamespace(
        BrunataOnlineDataUpdateCoordinator=MockCoordinator,
        statistic_id_for_meter=lambda m: f"brunata_online:{m['kind']}_{m['meter_id']}",
    )
    mock_device_reg = SimpleNamespace(DeviceInfo=lambda **kw: kw)
    mock_const = SimpleNamespace(
        DOMAIN="brunata_online",
        CONF_USERNAME="username",
        CONF_PASSWORD="password",
        BACKFILL_DAYS_REFRESH=14,
        BACKFILL_DAYS_INITIAL=90,
    )

    with patch.dict(
        sys.modules,
        {
            "homeassistant.const": mock_ha_const,
            "homeassistant.components.sensor": mock_sensor,
            "homeassistant.helpers.device_registry": mock_device_reg,
            "homeassistant.helpers.entity_platform": SimpleNamespace(AddEntitiesCallback=MagicMock),
            "homeassistant.helpers.update_coordinator": SimpleNamespace(
                CoordinatorEntity=MockCoordinatorEntity,
                DataUpdateCoordinator=MockCoordinator,
                UpdateFailed=Exception,
            ),
            "homeassistant.util": SimpleNamespace(dt=mock_dt),
            "custom_components.brunata_online.const": mock_const,
            "custom_components.brunata_online.coordinator": mock_coord_mod,
        },
    ):
        if "custom_components.brunata_online.sensor" in sys.modules:
            del sys.modules["custom_components.brunata_online.sensor"]
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import custom_components.brunata_online.sensor as mod

        yield mod


def test_electricity_and_water_cumulative_sensors(sensor_module):
    coord = MockCoordinator()
    elec_meter = {
        "meter_id": "12709720",
        "meter_no": "04B6488910611449",
        "kind": "electricity",
        "placement": "Teknikrum",
        "allocation_unit": "M",
        "transmitting": True,
        "reading_value": 7512.0,
        "reading_date": "2026-12-21T02:42:55+01:00",
        "last_daily_consumption": 9.0,
        "last_daily_date": "2026-12-21",
    }
    water_meter = {
        "meter_id": "12709726",
        "meter_no": "04B6481955798427",
        "kind": "water",
        "placement": "Teknikrum",
        "allocation_unit": "K",
        "transmitting": True,
        "reading_value": 136.205,
        "reading_date": "2026-12-21T01:00:00+01:00",
        "last_daily_consumption": 0.098,
        "last_daily_date": "2026-12-20",
    }
    coord.data = {"meters": {"12709720": elec_meter, "12709726": water_meter}}

    elec_sensor = sensor_module.BrunataMeterSensor(coord, "12709720", elec_meter)
    assert elec_sensor._attr_device_class == "energy"
    assert elec_sensor._attr_native_unit_of_measurement == "kWh"
    assert elec_sensor._attr_state_class == "total_increasing"
    assert elec_sensor._attr_unique_id == "brunata_online_12709720_meter"
    assert elec_sensor.native_value == 7512.0
    assert elec_sensor.extra_state_attributes["statistic_id"] == "brunata_online:electricity_12709720"
    assert elec_sensor.extra_state_attributes["last_daily_consumption"] == 9.0

    water_sensor = sensor_module.BrunataMeterSensor(coord, "12709726", water_meter)
    assert water_sensor._attr_device_class == "water"
    assert water_sensor._attr_native_unit_of_measurement == "m³"
    assert water_sensor._attr_state_class == "total_increasing"
    assert water_sensor._attr_unique_id == "brunata_online_12709726_meter"
    assert water_sensor.native_value == 136.205
    assert water_sensor.extra_state_attributes["statistic_id"] == "brunata_online:water_12709726"

    last_reading_sensor = sensor_module.BrunataLastReadingSensor(coord, "12709726", water_meter)
    assert last_reading_sensor._attr_device_class == "timestamp"
    assert last_reading_sensor.native_value == datetime.fromisoformat("2026-12-21T01:00:00+01:00")
