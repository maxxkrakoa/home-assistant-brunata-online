"""Tests for high-level BrunataOnlineApiClient."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

mock_brunata_client_instance = MagicMock()
mock_brunata_client_instance._get_tokens = AsyncMock(return_value=True)
mock_brunata_client_instance.fetch_meter_readings = AsyncMock()
mock_brunata_client_instance.fetch_consumption_for_unit = AsyncMock()

mock_session_instance = MagicMock()


@pytest.fixture(name="api_module", autouse=True)
def api_module_fixture():
    mock_brunata_api_module = SimpleNamespace(
        BrunataOnlineApiClient=MagicMock(return_value=mock_brunata_client_instance),
        BrunataAuthError=type("BrunataAuthError", (Exception,), {}),
        Interval=SimpleNamespace(DAY="D"),
    )
    mock_const = SimpleNamespace(
        DOMAIN="brunata_online",
        CONF_USERNAME="username",
        CONF_PASSWORD="password",
        BACKFILL_DAYS_REFRESH=14,
        BACKFILL_DAYS_INITIAL=90,
        POLL_INTERVAL_FAST=None,
        POLL_INTERVAL_NORMAL=None,
        PUBLISH_WINDOW_START_HOUR=0,
        PUBLISH_WINDOW_START_MINUTE=30,
        PUBLISH_WINDOW_END_HOUR=5,
    )
    with patch.dict(
        sys.modules,
        {
            "aiohttp": SimpleNamespace(ClientSession=MagicMock()),
            "custom_components.brunata_online.brunata.api": mock_brunata_api_module,
            "custom_components.brunata_online.const": mock_const,
        },
    ):
        if "custom_components.brunata_online.api" in sys.modules:
            del sys.modules["custom_components.brunata_online.api"]
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import custom_components.brunata_online.api as mod

        yield mod


def test_classify_meter(api_module):
    assert api_module.classify_meter({"unit": "8", "superAllocationUnit": 2}) == "water"
    assert api_module.classify_meter({"unit": "7", "superAllocationUnit": 6}) == "electricity"
    assert api_module.classify_meter({"unit": "7", "superAllocationUnit": 3}) == "electricity"
    assert api_module.classify_meter({"unit": "1", "superAllocationUnit": 1}) == "heating"
    assert api_module.classify_meter({"unit": "99", "superAllocationUnit": None}) is None


@pytest.mark.anyio
async def test_async_get_data_cumulative_and_daily(api_module):
    mock_brunata_client_instance.fetch_meter_readings.reset_mock()
    mock_brunata_client_instance.fetch_consumption_for_unit.reset_mock()

    mock_brunata_client_instance.fetch_meter_readings.return_value = [
        # Stub pair with null reading — must be skipped
        {
            "meter": {
                "meterId": 12709725,
                "meterNo": "04B6481955798427",
                "allocationUnit": "P",
                "superAllocationUnit": None,
                "unit": "8",
            },
            "reading": {"readingId": None, "readingDate": None, "value": None},
        },
        {
            "meter": {
                "meterId": 12709720,
                "meterNo": "04B6488910611449",
                "placement": "Teknikrum",
                "allocationUnit": "M",
                "superAllocationUnit": 6,
                "unit": "7",
                "decimals": 3,
                "transmitting": True,
            },
            "reading": {"readingId": None, "readingDate": "2026-12-21T02:42:55+01:00", "value": 7512},
        },
        {
            "meter": {
                "meterId": 12709726,
                "meterNo": "04B6481955798427",
                "placement": "Teknikrum",
                "allocationUnit": "K",
                "superAllocationUnit": 2,
                "unit": "8",
                "decimals": 3,
                "transmitting": True,
            },
            "reading": {"readingId": None, "readingDate": "2026-12-21T01:00:00+01:00", "value": 136.205},
        },
    ]

    async def fake_consumption(
        allocation_unit, interval, days, referer_suffix, start_date=None, end_date=None
    ):
        if allocation_unit == "M":
            return {
                "consumptionLines": [
                    {
                        "meter": {"meterId": 12709720},
                        "consumptionValues": [
                            {"fromDate": "2026-12-20T00:00:00+01:00", "toDate": "2026-12-21T00:00:00+01:00", "consumption": 9.0},
                            {"fromDate": "2026-12-21T00:00:00+01:00", "toDate": "2026-12-22T00:00:00+01:00", "consumption": 9.0},
                        ],
                    }
                ]
            }
        return {
            "consumptionLines": [
                {
                    "meter": {"meterId": 12709726},
                    "consumptionValues": [
                        {"fromDate": "2026-12-19T00:00:00+01:00", "toDate": "2026-12-20T00:00:00+01:00", "consumption": 0.136},
                        {"fromDate": "2026-12-20T00:00:00+01:00", "toDate": "2026-12-21T00:00:00+01:00", "consumption": 0.098},
                        {"fromDate": "2026-12-21T00:00:00+01:00", "toDate": "2026-12-22T00:00:00+01:00", "consumption": None},
                    ],
                }
            ]
        }

    mock_brunata_client_instance.fetch_consumption_for_unit.side_effect = fake_consumption

    api = api_module.BrunataOnlineApiClient("user", "pass", mock_session_instance)
    data = await api.async_get_data(consumption_days=14)

    assert set(data["meters"].keys()) == {"12709720", "12709726"}

    elec = data["meters"]["12709720"]
    assert elec["kind"] == "electricity"
    assert elec["reading_value"] == 7512.0
    assert elec["last_daily_consumption"] == 9.0
    assert elec["last_daily_date"] == "2026-12-21"
    assert len(elec["daily_values"]) == 2

    water = data["meters"]["12709726"]
    assert water["kind"] == "water"
    assert water["reading_value"] == 136.205
    assert water["last_daily_consumption"] == 0.098
    assert water["last_daily_date"] == "2026-12-20"
    assert len(water["daily_values"]) == 2


@pytest.mark.anyio
async def test_async_authenticate(api_module):
    api = api_module.BrunataOnlineApiClient("user", "pass", mock_session_instance)
    mock_brunata_client_instance._get_tokens.return_value = True
    assert await api.async_authenticate() is True
    mock_brunata_client_instance._get_tokens.return_value = False
    assert await api.async_authenticate() is False


@pytest.mark.anyio
async def test_async_get_meters_skips_consumption_calls(api_module):
    mock_brunata_client_instance.fetch_meter_readings.reset_mock()
    mock_brunata_client_instance.fetch_consumption_for_unit.reset_mock()
    mock_brunata_client_instance.fetch_meter_readings.return_value = [
        {
            "meter": {
                "meterId": 12709720,
                "meterNo": "04B6488910611449",
                "placement": "Teknikrum",
                "allocationUnit": "M",
                "superAllocationUnit": 6,
                "unit": "7",
                "decimals": 3,
                "transmitting": True,
            },
            "reading": {"readingId": None, "readingDate": "2026-12-21T02:42:55+01:00", "value": 7512},
        },
    ]

    api = api_module.BrunataOnlineApiClient("user", "pass", mock_session_instance)
    meters = await api.async_get_meters()

    assert set(meters.keys()) == {"12709720"}
    assert meters["12709720"]["daily_values"] == []
    assert meters["12709720"]["last_daily_consumption"] is None
    mock_brunata_client_instance.fetch_consumption_for_unit.assert_not_awaited()


@pytest.mark.anyio
async def test_async_fetch_daily_consumption_bounded_concurrency(api_module):
    import asyncio

    active = 0
    max_active = 0
    calls = 0

    async def slow_consumption(
        allocation_unit, interval, days, referer_suffix, start_date=None, end_date=None
    ):
        nonlocal active, max_active, calls
        calls += 1
        active += 1
        max_active = max(max_active, active)
        try:
            await asyncio.sleep(0.01)
            return {
                "consumptionLines": [
                    {
                        "meter": {"meterId": 12709720 if allocation_unit == "M" else 12709726},
                        "consumptionValues": [
                            {
                                "fromDate": f"{start_date[:10]}T00:00:00+00:00",
                                "toDate": f"{start_date[:10]}T23:59:59+00:00",
                                "consumption": 1.5,
                            }
                        ],
                    }
                ]
            }
        finally:
            active -= 1

    mock_brunata_client_instance.fetch_consumption_for_unit.reset_mock()
    mock_brunata_client_instance.fetch_consumption_for_unit.side_effect = slow_consumption

    meters = {
        "12709720": {
            "meter_id": "12709720",
            "kind": "electricity",
            "allocation_unit": "M",
        },
        "12709726": {
            "meter_id": "12709726",
            "kind": "water",
            "allocation_unit": "K",
        },
    }

    api = api_module.BrunataOnlineApiClient("user", "pass", mock_session_instance)
    result = await api.async_fetch_daily_consumption(
        meters,
        consumption_days={("M", "electricity"): 90, ("K", "water"): 14},
        max_concurrency=2,
    )

    # 90 days -> 4 windows for M; 14 days -> 1 window for K
    assert calls == 5
    assert max_active == 2
    assert len(result["12709720"]) == 4
    assert len(result["12709726"]) == 1
