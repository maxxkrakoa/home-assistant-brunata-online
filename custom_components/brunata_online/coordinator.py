"""DataUpdateCoordinator for Home Assistant Brunata Online."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime, time, timezone
import logging
import time as time_mod
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .api import BrunataOnlineApiClient, apply_daily_values
from .brunata.api import BrunataAuthError
from .const import (
    BACKFILL_DAYS_INITIAL,
    BACKFILL_DAYS_REFRESH,
    DOMAIN,
    POLL_INTERVAL_FAST,
    POLL_INTERVAL_NORMAL,
    PUBLISH_WINDOW_END_HOUR,
    PUBLISH_WINDOW_START_HOUR,
    PUBLISH_WINDOW_START_MINUTE,
)

_LOGGER = logging.getLogger(__name__)

# Support HA 2025+/2026+ StatisticMeanType if available
try:
    from homeassistant.components.recorder.models import StatisticMeanType

    _STAT_MEAN_TYPE_KW = {"mean_type": StatisticMeanType.NONE}
except ImportError:
    _STAT_MEAN_TYPE_KW = {}


def statistic_id_for_meter(meter: dict[str, Any]) -> str:
    """Return a stable external statistic_id for a Brunata meter."""
    return f"{DOMAIN}:{meter['kind']}_{meter['meter_id']}"


def _meter_unit_info(kind: str) -> tuple[str, str]:
    """Return (unit_of_measurement, unit_class) for a meter kind."""
    if kind == "water":
        return (UnitOfVolume.CUBIC_METERS, "volume")
    return (UnitOfEnergy.KILO_WATT_HOUR, "energy")


def _in_publish_window(now_local: datetime) -> bool:
    """Return True if local time falls in Brunata's daily publish window."""
    current = now_local.time()
    start = time(PUBLISH_WINDOW_START_HOUR, PUBLISH_WINDOW_START_MINUTE)
    end = time(PUBLISH_WINDOW_END_HOUR, 0)
    return start <= current < end


def _all_meters_caught_up(meters: dict[str, dict[str, Any]], now_local: datetime) -> bool:
    """Return True when every transmitting meter has a reading dated today."""
    today = now_local.date()
    transmitting = [m for m in meters.values() if m.get("transmitting", True)]
    if not transmitting:
        return True
    for meter in transmitting:
        raw_date = meter.get("reading_date")
        if not raw_date:
            return False
        parsed = dt_util.parse_datetime(raw_date)
        if parsed is None:
            return False
        if dt_util.as_local(parsed).date() < today:
            return False
    return True


def compute_unit_backfill_days(
    meters: dict[str, dict[str, Any]],
    last_stats_by_meter: dict[str, dict[str, Any] | None],
    now_utc: datetime | None = None,
) -> dict[tuple[str, str], int]:
    """Compute per-(allocation_unit, kind) lookback days based on recorder state."""
    current_utc = now_utc or datetime.now(timezone.utc)
    unit_days: dict[tuple[str, str], int] = {}

    for meter_id, meter in meters.items():
        allocation_unit = meter.get("allocation_unit")
        if not allocation_unit:
            continue
        key = (allocation_unit, meter["kind"])
        last_row = last_stats_by_meter.get(meter_id)
        if not last_row or last_row.get("start") is None:
            needed = BACKFILL_DAYS_INITIAL
        else:
            last_dt = datetime.fromtimestamp(float(last_row["start"]), tz=timezone.utc)
            gap_days = max(0, (current_utc - last_dt).days)
            needed = min(
                BACKFILL_DAYS_INITIAL, max(BACKFILL_DAYS_REFRESH, gap_days + 2)
            )
        unit_days[key] = max(unit_days.get(key, 0), needed)

    return unit_days


class BrunataOnlineDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Manage fetching Brunata data, adaptive polling, and exact-day statistics."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: BrunataOnlineApiClient,
        entry: ConfigEntry | None = None,
    ) -> None:
        """Initialize the coordinator."""
        self.client = client
        self._entry = entry
        self._initial_refresh_done = False
        self._did_initial_backfill = False
        self._backfill_task: asyncio.Task[None] | None = None
        self._stats_lock = asyncio.Lock()
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            name=DOMAIN,
            update_interval=POLL_INTERVAL_FAST,
        )

    def _update_polling_interval(self, meters: dict[str, dict[str, Any]]) -> None:
        """Poll every 30m during 00:30-05:00 until caught up, otherwise every 6h."""
        now_local = dt_util.now()
        if _in_publish_window(now_local) and not _all_meters_caught_up(meters, now_local):
            target = POLL_INTERVAL_FAST
        else:
            target = POLL_INTERVAL_NORMAL

        if self.update_interval != target:
            _LOGGER.debug("Adjusting Brunata poll interval to %s", target)
            self.update_interval = target

    async def _async_get_last_stats_map(
        self, meters: dict[str, dict[str, Any]]
    ) -> dict[str, dict[str, Any] | None]:
        """Fetch latest recorder statistic row for each meter."""
        recorder = get_instance(self.hass)
        result: dict[str, dict[str, Any] | None] = {}
        for meter_id, meter in meters.items():
            stat_id = statistic_id_for_meter(meter)
            last_stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, stat_id, True, {"sum", "state"}
            )
            rows = last_stats.get(stat_id) if last_stats else None
            result[meter_id] = rows[0] if rows else None
        return result

    async def _async_import_meter_statistics(
        self,
        meters: dict[str, dict[str, Any]],
        last_stats_by_meter: dict[str, dict[str, Any] | None] | None = None,
    ) -> None:
        """Import exact-day external statistics idempotently into HA Recorder."""
        recorder = get_instance(self.hass) if last_stats_by_meter is None else None
        for meter_id, meter in meters.items():
            daily_values = meter.get("daily_values") or []
            if not daily_values:
                continue

            stat_id = statistic_id_for_meter(meter)
            unit, unit_class = _meter_unit_info(meter["kind"])

            if last_stats_by_meter is not None and meter_id in last_stats_by_meter:
                last_row = last_stats_by_meter[meter_id]
            else:
                last_stats = await recorder.async_add_executor_job(
                    get_last_statistics, self.hass, 1, stat_id, True, {"sum", "state"}
                )
                rows = last_stats.get(stat_id) if last_stats else None
                last_row = rows[0] if rows else None

            last_start_ts: float | None = None
            running_sum = 0.0
            if last_row:
                last_start_ts = float(last_row["start"])
                if last_row.get("sum") is not None:
                    running_sum = float(last_row["sum"])

            new_stats: list[StatisticData] = []
            for entry in daily_values:
                parsed = dt_util.parse_datetime(entry["from_date"])
                if parsed is None:
                    continue
                start_utc = dt_util.as_utc(parsed).replace(
                    minute=0, second=0, microsecond=0
                )
                if last_start_ts is not None and start_utc.timestamp() <= last_start_ts:
                    continue
                value = float(entry["consumption"])
                running_sum = round(running_sum + value, 6)
                new_stats.append(
                    StatisticData(
                        start=start_utc,
                        state=value,
                        sum=running_sum,
                    )
                )

            if not new_stats:
                continue

            kind_label = meter["kind"].capitalize()
            metadata = StatisticMetaData(
                has_mean=False,
                has_sum=True,
                name=f"Brunata {kind_label} ({meter['meter_no']})",
                source=DOMAIN,
                statistic_id=stat_id,
                unit_of_measurement=unit,
                unit_class=unit_class,
                **_STAT_MEAN_TYPE_KW,
            )
            async_add_external_statistics(self.hass, metadata, new_stats)
            _LOGGER.info(
                "Imported %d exact-day statistic point(s) for %s (running sum: %s %s)",
                len(new_stats),
                stat_id,
                running_sum,
                unit,
            )

    def schedule_initial_backfill(self) -> None:
        """Schedule the initial consumption backfill off the HA startup critical path."""
        if self._did_initial_backfill or self._backfill_task is not None:
            return
        meters = (self.data or {}).get("meters") or {}
        if not meters:
            return

        if self._entry is not None and hasattr(
            self._entry, "async_create_background_task"
        ):
            self._backfill_task = self._entry.async_create_background_task(
                self.hass,
                self._async_run_initial_backfill(),
                name=f"{DOMAIN}_backfill_{self._entry.entry_id}",
            )
        else:
            self._backfill_task = self.hass.async_create_background_task(
                self._async_run_initial_backfill(),
                name=f"{DOMAIN}_backfill",
            )

    async def async_cancel_backfill(self) -> None:
        """Cancel any in-flight background backfill task."""
        task = self._backfill_task
        if task is None or task.done():
            self._backfill_task = None
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        self._backfill_task = None

    async def _async_run_initial_backfill(self) -> None:
        """Fetch daily consumption history and import statistics in the background."""
        started = time_mod.monotonic()
        try:
            meters_snapshot = dict((self.data or {}).get("meters") or {})
            if not meters_snapshot:
                return

            async with self._stats_lock:
                last_stats_by_meter = await self._async_get_last_stats_map(
                    meters_snapshot
                )

            unit_days = compute_unit_backfill_days(
                meters_snapshot, last_stats_by_meter
            )
            daily_by_meter = await self.client.async_fetch_daily_consumption(
                meters_snapshot, consumption_days=unit_days
            )

            current_meters = (self.data or {}).get("meters") or meters_snapshot
            merged = apply_daily_values(current_meters, daily_by_meter)
            self.data = {"meters": merged}
            self.async_update_listeners()

            async with self._stats_lock:
                await self._async_import_meter_statistics(
                    merged, last_stats_by_meter=last_stats_by_meter
                )

            self._did_initial_backfill = True
            _LOGGER.debug(
                "Completed background Brunata backfill in %.2fs (windows days: %s)",
                time_mod.monotonic() - started,
                unit_days,
            )
        except asyncio.CancelledError:
            _LOGGER.debug("Background Brunata backfill cancelled")
            raise
        except BrunataAuthError as err:
            _LOGGER.warning(
                "Authentication failed during background Brunata backfill: %s", err
            )
            if self._entry is not None and hasattr(self._entry, "async_start_reauth"):
                self._entry.async_start_reauth(self.hass)
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.warning(
                "Background Brunata backfill failed (will retry on next refresh): %s",
                err,
            )
        finally:
            self._backfill_task = None

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch latest data from Brunata Online."""
        started = time_mod.monotonic()
        try:
            if not self._initial_refresh_done:
                meters = await self.client.async_get_meters()
                if not meters:
                    _LOGGER.warning("Brunata API returned zero active meters with readings")
                self._initial_refresh_done = True
                self._update_polling_interval(meters)
                _LOGGER.debug(
                    "Initial Brunata meter setup refresh completed in %.2fs (%d meter(s))",
                    time_mod.monotonic() - started,
                    len(meters),
                )
                return {"meters": meters}

            meters = await self.client.async_get_meters()
            last_stats_by_meter: dict[str, dict[str, Any] | None] | None = None
            if self._did_initial_backfill:
                consumption_days: int | dict[tuple[str, str], int] = BACKFILL_DAYS_REFRESH
            else:
                async with self._stats_lock:
                    last_stats_by_meter = await self._async_get_last_stats_map(meters)
                consumption_days = compute_unit_backfill_days(
                    meters, last_stats_by_meter
                )

            daily_by_meter = await self.client.async_fetch_daily_consumption(
                meters, consumption_days=consumption_days
            )
            data = {"meters": apply_daily_values(meters, daily_by_meter)}
        except BrunataAuthError as err:
            raise ConfigEntryAuthFailed(
                "Brunata Online authentication failed. Please reconfigure credentials."
            ) from err
        except Exception as exception:
            raise UpdateFailed(str(exception)) from exception

        updated_meters = data.get("meters") or {}
        if not updated_meters:
            _LOGGER.warning("Brunata API returned zero active meters with readings")

        try:
            async with self._stats_lock:
                await self._async_import_meter_statistics(
                    updated_meters, last_stats_by_meter=last_stats_by_meter
                )
            self._did_initial_backfill = True
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.warning("Failed to import Brunata external statistics: %s", err)

        self._update_polling_interval(updated_meters)
        return data
