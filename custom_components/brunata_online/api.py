"""High-level Brunata Online API client for Home Assistant."""
from __future__ import annotations

import logging
from typing import Any

import aiohttp

from .brunata import api as brunata_api
from .const import BACKFILL_DAYS_REFRESH

_LOGGER = logging.getLogger(__name__)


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

    async def async_get_data(
        self, consumption_days: int = BACKFILL_DAYS_REFRESH
    ) -> dict[str, Any]:
        """Fetch cumulative meter readings and daily consumption history."""
        raw_meters = await self._brunata_client.fetch_meter_readings()

        meters: dict[str, dict[str, Any]] = {}
        units_to_fetch: set[tuple[str, str]] = set()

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
            allocation_unit = meter.get("allocationUnit")
            meters[meter_id] = {
                "meter_id": meter_id,
                "meter_no": str(meter.get("meterNo") or meter_id),
                "kind": kind,
                "placement": meter.get("placement") or "Unknown",
                "allocation_unit": allocation_unit,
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
            if allocation_unit:
                units_to_fetch.add((allocation_unit, kind))

        # Fetch daily consumption series per active allocation unit for statistics import
        for allocation_unit, kind in sorted(units_to_fetch):
            payload = await self._brunata_client.fetch_consumption_for_unit(
                allocation_unit=allocation_unit,
                interval=brunata_api.Interval.DAY,
                days=consumption_days,
                referer_suffix=kind,
            )
            if not payload:
                continue
            for line in payload.get("consumptionLines", []):
                line_meter = line.get("meter") or {}
                line_meter_id = str(line_meter.get("meterId") or "")
                if line_meter_id not in meters:
                    continue

                daily_values = [
                    {
                        "from_date": entry["fromDate"],
                        "to_date": entry.get("toDate"),
                        "consumption": float(entry["consumption"]),
                    }
                    for entry in line.get("consumptionValues", [])
                    if entry.get("consumption") is not None and entry.get("fromDate")
                ]
                daily_values.sort(key=lambda item: item["from_date"])
                meters[line_meter_id]["daily_values"] = daily_values

                if daily_values:
                    latest = daily_values[-1]
                    meters[line_meter_id]["last_daily_consumption"] = latest["consumption"]
                    meters[line_meter_id]["last_daily_date"] = latest["from_date"][:10]

        _LOGGER.debug(
            "Fetched %d Brunata meter(s): %s",
            len(meters),
            {
                mid: (m["kind"], m["reading_value"], m["reading_date"], len(m["daily_values"]))
                for mid, m in meters.items()
            },
        )
        return {"meters": meters}
