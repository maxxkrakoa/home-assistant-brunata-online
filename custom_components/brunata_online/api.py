"""High-level Brunata Online API client for Home Assistant."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any

import aiohttp

from .brunata import api as brunata_api
from .const import BACKFILL_DAYS_REFRESH

_LOGGER = logging.getLogger(__name__)
MAX_DAILY_WINDOW_DAYS = 28
DEFAULT_MAX_CONCURRENCY = 3


def _build_daily_windows(consumption_days: int) -> list[tuple[str, str]]:
    """Split a lookback period into <=28-day UTC ISO-8601 windows."""
    now_utc = datetime.now(timezone.utc)
    windows: list[tuple[str, str]] = []
    end_cursor = now_utc.replace(hour=23, minute=59, second=59, microsecond=0)
    remaining = max(consumption_days, 1)
    while remaining > 0:
        span = min(remaining, MAX_DAILY_WINDOW_DAYS)
        start_cursor = (end_cursor - timedelta(days=span)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        windows.append(
            (
                start_cursor.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                end_cursor.strftime("%Y-%m-%dT%H:%M:%S.999Z"),
            )
        )
        end_cursor = (start_cursor - timedelta(days=1)).replace(
            hour=23, minute=59, second=59, microsecond=0
        )
        remaining -= span
    windows.reverse()
    return windows


def apply_daily_values(
    meters: dict[str, dict[str, Any]],
    daily_by_meter: dict[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """Return a shallow-copied meters mapping updated with daily consumption values."""
    updated: dict[str, dict[str, Any]] = {}
    for meter_id, meter in meters.items():
        meter_copy = dict(meter)
        if meter_id in daily_by_meter:
            daily_values = daily_by_meter[meter_id]
            meter_copy["daily_values"] = daily_values
            if daily_values:
                latest = daily_values[-1]
                meter_copy["last_daily_consumption"] = latest["consumption"]
                meter_copy["last_daily_date"] = latest["from_date"][:10]
        updated[meter_id] = meter_copy
    return updated


def classify_meter(meter: dict[str, Any]) -> str | None:
    """Classify a Brunata meter dict into 'electricity', 'water', or 'heating'."""
    unit = str(meter.get("unit") or "")
    super_unit = meter.get("superAllocationUnit")

    if unit == "8" or super_unit == 2:
        return "water"
    if unit == "7" or super_unit in (3, 6):
        return "electricity"
    if super_unit == 1:
        return "heating"
    return None


class BrunataOnlineApiClient:
    """High-level API client wrapping brunata.api.BrunataOnlineApiClient."""

    def __init__(
        self, username: str, password: str, session: aiohttp.ClientSession
    ) -> None:
        self._username = username
        self._password = password
        self._session = session
        self._brunata_client = brunata_api.BrunataOnlineApiClient(
            self._username, self._password, self._session
        )

    async def async_authenticate(self) -> bool:
        """Validate credentials against Brunata Online."""
        _LOGGER.debug("Validating credentials for user: %s", self._username)
        valid = await self._brunata_client._get_tokens()
        _LOGGER.debug("Credential validation result: %s", valid)
        return valid

    async def async_get_meters(self) -> dict[str, dict[str, Any]]:
        """Fetch cumulative meter readings without historical daily consumption."""
        started = time.monotonic()
        raw_meters = await self._brunata_client.fetch_meter_readings()

        meters: dict[str, dict[str, Any]] = {}
        for item in raw_meters:
            meter = item.get("meter") or {}
            reading = item.get("reading") or {}
            reading_value = reading.get("value")
            if reading_value is None:
                continue

            kind = classify_meter(meter)
            if kind is None:
                _LOGGER.debug(
                    "Skipping unrecognized meter %s (unit=%s, superAllocationUnit=%s)",
                    meter.get("meterId"),
                    meter.get("unit"),
                    meter.get("superAllocationUnit"),
                )
                continue

            meter_id = str(meter.get("meterId"))
            meters[meter_id] = {
                "meter_id": meter_id,
                "meter_no": str(meter.get("meterNo") or meter_id),
                "kind": kind,
                "placement": meter.get("placement") or "Unknown",
                "allocation_unit": meter.get("allocationUnit"),
                "super_allocation_unit": meter.get("superAllocationUnit"),
                "unit_code": str(meter.get("unit") or ""),
                "decimals": meter.get("decimals"),
                "transmitting": bool(meter.get("transmitting", True)),
                "reading_value": float(reading_value),
                "reading_date": reading.get("readingDate"),
                "last_daily_consumption": None,
                "last_daily_date": None,
                "daily_values": [],
            }

        _LOGGER.debug(
            "Fetched %d Brunata meter(s) in %.2fs",
            len(meters),
            time.monotonic() - started,
        )
        return meters

    async def async_fetch_daily_consumption(
        self,
        meters: dict[str, dict[str, Any]],
        consumption_days: int | dict[tuple[str, str], int] = BACKFILL_DAYS_REFRESH,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    ) -> dict[str, list[dict[str, Any]]]:
        """Fetch daily consumption values concurrently in <=28-day windows."""
        started = time.monotonic()
        units_to_fetch: set[tuple[str, str]] = {
            (meter["allocation_unit"], meter["kind"])
            for meter in meters.values()
            if meter.get("allocation_unit")
        }

        tasks_spec: list[tuple[str, str, int, str, str]] = []
        for allocation_unit, kind in sorted(units_to_fetch):
            unit_days = (
                consumption_days.get((allocation_unit, kind), BACKFILL_DAYS_REFRESH)
                if isinstance(consumption_days, dict)
                else consumption_days
            )
            for start_iso, end_iso in _build_daily_windows(unit_days):
                tasks_spec.append((allocation_unit, kind, unit_days, start_iso, end_iso))

        semaphore = asyncio.Semaphore(max(max_concurrency, 1))

        async def _fetch_window(
            allocation_unit: str,
            kind: str,
            unit_days: int,
            start_iso: str,
            end_iso: str,
        ) -> dict[str, Any] | None:
            async with semaphore:
                return await self._brunata_client.fetch_consumption_for_unit(
                    allocation_unit=allocation_unit,
                    interval=brunata_api.Interval.DAY,
                    days=unit_days,
                    referer_suffix=kind,
                    start_date=start_iso,
                    end_date=end_iso,
                )

        payloads = await asyncio.gather(
            *(_fetch_window(*spec) for spec in tasks_spec)
        )

        daily_by_meter_map: dict[str, dict[str, dict[str, Any]]] = {
            mid: {} for mid in meters
        }
        for payload in payloads:
            if not payload:
                continue
            for line in payload.get("consumptionLines", []):
                line_meter = line.get("meter") or {}
                line_meter_id = str(line_meter.get("meterId") or "")
                if line_meter_id not in daily_by_meter_map:
                    continue
                for entry in line.get("consumptionValues", []):
                    if entry.get("consumption") is None or not entry.get("fromDate"):
                        continue
                    daily_by_meter_map[line_meter_id][entry["fromDate"]] = {
                        "from_date": entry["fromDate"],
                        "to_date": entry.get("toDate"),
                        "consumption": float(entry["consumption"]),
                    }

        result = {
            meter_id: sorted(entries_map.values(), key=lambda item: item["from_date"])
            for meter_id, entries_map in daily_by_meter_map.items()
        }
        _LOGGER.debug(
            "Fetched daily consumption for %d unit(s) across %d window(s) in %.2fs",
            len(units_to_fetch),
            len(tasks_spec),
            time.monotonic() - started,
        )
        return result

    async def async_get_data(
        self, consumption_days: int = BACKFILL_DAYS_REFRESH
    ) -> dict[str, Any]:
        """Fetch cumulative meter readings and daily consumption history."""
        meters = await self.async_get_meters()
        daily_by_meter = await self.async_fetch_daily_consumption(
            meters, consumption_days=consumption_days
        )
        updated_meters = apply_daily_values(meters, daily_by_meter)

        _LOGGER.debug(
            "Fetched %d Brunata meter(s): %s",
            len(updated_meters),
            {
                mid: (
                    m["kind"],
                    m["reading_value"],
                    m["reading_date"],
                    len(m["daily_values"]),
                )
                for mid, m in updated_meters.items()
            },
        )
        return {"meters": updated_meters}
