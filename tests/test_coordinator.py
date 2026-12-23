"""Tests for BrunataOnlineDataUpdateCoordinator fast setup and background backfill."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
import sys
from types import SimpleNamespace
from typing import Generic, TypeVar
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_T = TypeVar("_T")


class _FakeAuthError(Exception):
    pass


class _FakeConfigEntryAuthFailed(Exception):
    pass


class _FakeUpdateFailed(Exception):
    pass


class _FakeDataUpdateCoordinator(Generic[_T]):
    def __init__(self, hass, logger, name, update_interval):
        self.hass = hass
        self.logger = logger
        self.name = name
        self.update_interval = update_interval
        self.data = None
        self._listeners = []

    def async_update_listeners(self):
        for cb in list(self._listeners):
            cb()

    async def async_config_entry_first_refresh(self):
        self.data = await self._async_update_data()


@pytest.fixture(name="coord_module")
def coord_module_fixture():
    mock_recorder_instance = MagicMock()

    async def fake_exec_job(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    mock_recorder_instance.async_add_executor_job = AsyncMock(side_effect=fake_exec_job)

    mock_dt_util = SimpleNamespace(
        now=lambda: datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        parse_datetime=lambda s: datetime.fromisoformat(s),
        as_utc=lambda dt: dt.astimezone(timezone.utc),
        as_local=lambda dt: dt.astimezone(timezone.utc),
    )

    ha_modules = {
        "homeassistant": SimpleNamespace(),
        "homeassistant.components": SimpleNamespace(),
        "homeassistant.components.recorder": SimpleNamespace(
            get_instance=lambda hass: mock_recorder_instance
        ),
        "homeassistant.components.recorder.models": SimpleNamespace(
            StatisticData=lambda **kw: kw,
            StatisticMetaData=lambda **kw: kw,
        ),
        "homeassistant.components.recorder.statistics": SimpleNamespace(
            async_add_external_statistics=MagicMock(),
            get_last_statistics=MagicMock(return_value={}),
        ),
        "homeassistant.config_entries": SimpleNamespace(ConfigEntry=object),
        "homeassistant.const": SimpleNamespace(
            Platform=SimpleNamespace(SENSOR="sensor", BUTTON="button"),
            UnitOfEnergy=SimpleNamespace(KILO_WATT_HOUR="kWh"),
            UnitOfVolume=SimpleNamespace(CUBIC_METERS="m³"),
        ),
        "homeassistant.core": SimpleNamespace(HomeAssistant=object, ServiceCall=object),
        "homeassistant.exceptions": SimpleNamespace(
            ConfigEntryAuthFailed=_FakeConfigEntryAuthFailed
        ),
        "homeassistant.helpers": SimpleNamespace(),
        "homeassistant.helpers.aiohttp_client": SimpleNamespace(
            async_get_clientsession=MagicMock()
        ),
        "homeassistant.helpers.update_coordinator": SimpleNamespace(
            DataUpdateCoordinator=_FakeDataUpdateCoordinator,
            UpdateFailed=_FakeUpdateFailed,
        ),
        "homeassistant.util": SimpleNamespace(dt=mock_dt_util),
        "custom_components.brunata_online.brunata.api": SimpleNamespace(
            BrunataOnlineApiClient=MagicMock(),
            BrunataAuthError=_FakeAuthError,
            Interval=SimpleNamespace(DAY="D"),
        ),
        "custom_components.brunata_online.const": SimpleNamespace(
            DOMAIN="brunata_online",
            CONF_USERNAME="username",
            CONF_PASSWORD="password",
            POLL_INTERVAL_FAST=timedelta(minutes=30),
            POLL_INTERVAL_NORMAL=timedelta(hours=6),
            PUBLISH_WINDOW_START_HOUR=0,
            PUBLISH_WINDOW_START_MINUTE=30,
            PUBLISH_WINDOW_END_HOUR=5,
            BACKFILL_DAYS_INITIAL=90,
            BACKFILL_DAYS_REFRESH=14,
        ),
    }

    with patch.dict(sys.modules, ha_modules):
        for mod_name in (
            "custom_components.brunata_online.api",
            "custom_components.brunata_online.coordinator",
        ):
            sys.modules.pop(mod_name, None)
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import custom_components.brunata_online.coordinator as coord_mod

        yield coord_mod, ha_modules["homeassistant.components.recorder.statistics"]


def _sample_meters(reading_value: float = 100.0):
    return {
        "1": {
            "meter_id": "1",
            "meter_no": "M1",
            "kind": "electricity",
            "allocation_unit": "M",
            "transmitting": True,
            "reading_value": reading_value,
            "reading_date": "2026-12-23T02:00:00+00:00",
            "last_daily_consumption": None,
            "last_daily_date": None,
            "daily_values": [],
        },
        "2": {
            "meter_id": "2",
            "meter_no": "M2",
            "kind": "water",
            "allocation_unit": "K",
            "transmitting": True,
            "reading_value": 50.0,
            "reading_date": "2026-12-23T01:00:00+00:00",
            "last_daily_consumption": None,
            "last_daily_date": None,
            "daily_values": [],
        },
    }


def _make_entry():
    entry = MagicMock()
    entry.entry_id = "entry1"

    def create_bg_task(hass, coro, name=None):
        return asyncio.create_task(coro, name=name)

    entry.async_create_background_task = MagicMock(side_effect=create_bg_task)
    entry.async_start_reauth = MagicMock()
    return entry


def test_compute_unit_backfill_days(coord_module):
    coord_mod, _ = coord_module
    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    meters = _sample_meters()
    meters["3"] = {
        "meter_id": "3",
        "meter_no": "M3",
        "kind": "electricity",
        "allocation_unit": "M",
    }

    last_stats = {
        "1": {"start": (now - timedelta(days=1)).timestamp()},
        "2": {"start": (now - timedelta(days=40)).timestamp()},
        "3": None,  # Same unit as meter 1, no history -> forces 90
    }
    assert coord_mod.compute_unit_backfill_days(meters, last_stats, now_utc=now) == {
        ("M", "electricity"): 90,
        ("K", "water"): 42,
    }

    last_stats_recent = {
        "1": {"start": (now - timedelta(days=1)).timestamp()},
        "2": {"start": (now - timedelta(days=2)).timestamp()},
        "3": {"start": (now - timedelta(days=3)).timestamp()},
    }
    assert coord_mod.compute_unit_backfill_days(
        meters, last_stats_recent, now_utc=now
    ) == {
        ("M", "electricity"): 14,
        ("K", "water"): 14,
    }


@pytest.mark.anyio
async def test_first_refresh_skips_daily_consumption(coord_module):
    coord_mod, stats_mod = coord_module
    client = MagicMock()
    client.async_get_meters = AsyncMock(return_value=_sample_meters())
    client.async_fetch_daily_consumption = AsyncMock(
        side_effect=AssertionError("Must not be called during first refresh")
    )

    hass = MagicMock()
    entry = _make_entry()
    coordinator = coord_mod.BrunataOnlineDataUpdateCoordinator(hass, client, entry=entry)

    await coordinator.async_config_entry_first_refresh()

    client.async_get_meters.assert_awaited_once()
    client.async_fetch_daily_consumption.assert_not_awaited()
    stats_mod.get_last_statistics.assert_not_called()
    assert set(coordinator.data["meters"].keys()) == {"1", "2"}
    assert coordinator._did_initial_backfill is False


@pytest.mark.anyio
async def test_backfill_preserves_newer_concurrent_meter_reading(coord_module):
    coord_mod, _ = coord_module
    fetch_started = asyncio.Event()
    allow_finish = asyncio.Event()

    async def fake_fetch_daily(meters, consumption_days=14):
        fetch_started.set()
        await allow_finish.wait()
        return {
            "1": [
                {
                    "from_date": "2026-12-22T00:00:00+00:00",
                    "to_date": "2026-12-23T00:00:00+00:00",
                    "consumption": 4.2,
                }
            ]
        }

    client = MagicMock()
    client.async_get_meters = AsyncMock(return_value=_sample_meters(100.0))
    client.async_fetch_daily_consumption = AsyncMock(side_effect=fake_fetch_daily)

    hass = MagicMock()
    entry = _make_entry()
    coordinator = coord_mod.BrunataOnlineDataUpdateCoordinator(hass, client, entry=entry)
    await coordinator.async_config_entry_first_refresh()

    coordinator.schedule_initial_backfill()
    await fetch_started.wait()

    # Simulate a concurrent refresh updating meter 1 reading_value
    coordinator.data = {"meters": _sample_meters(123.5)}
    allow_finish.set()
    await coordinator._backfill_task

    assert coordinator.data["meters"]["1"]["reading_value"] == 123.5
    assert coordinator.data["meters"]["1"]["last_daily_consumption"] == 4.2
    assert coordinator._did_initial_backfill is True


@pytest.mark.anyio
async def test_cancel_backfill_leaves_flag_false(coord_module):
    coord_mod, _ = coord_module
    fetch_started = asyncio.Event()
    never_set = asyncio.Event()

    async def blocked_fetch(meters, consumption_days=14):
        fetch_started.set()
        await never_set.wait()

    client = MagicMock()
    client.async_get_meters = AsyncMock(return_value=_sample_meters())
    client.async_fetch_daily_consumption = AsyncMock(side_effect=blocked_fetch)

    coordinator = coord_mod.BrunataOnlineDataUpdateCoordinator(
        MagicMock(), client, entry=_make_entry()
    )
    await coordinator.async_config_entry_first_refresh()

    coordinator.schedule_initial_backfill()
    await fetch_started.wait()
    await coordinator.async_cancel_backfill()

    assert coordinator._did_initial_backfill is False
    assert coordinator._backfill_task is None


@pytest.mark.anyio
async def test_backfill_auth_error_triggers_reauth(coord_module):
    coord_mod, _ = coord_module
    client = MagicMock()
    client.async_get_meters = AsyncMock(return_value=_sample_meters())
    client.async_fetch_daily_consumption = AsyncMock(
        side_effect=_FakeAuthError("401")
    )

    hass = MagicMock()
    entry = _make_entry()
    coordinator = coord_mod.BrunataOnlineDataUpdateCoordinator(hass, client, entry=entry)
    await coordinator.async_config_entry_first_refresh()

    coordinator.schedule_initial_backfill()
    await coordinator._backfill_task

    assert coordinator._did_initial_backfill is False
    entry.async_start_reauth.assert_called_once_with(hass)
