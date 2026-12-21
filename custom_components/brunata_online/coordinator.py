"""DataUpdateCoordinator for Home Assistant Brunata Online."""
from __future__ import annotations

from datetime import datetime, time, timezone
import logging
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.const import UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .api import BrunataOnlineApiClient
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


class BrunataOnlineDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Manage fetching Brunata data, adaptive polling, and exact-day statistics."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: BrunataOnlineApiClient,
    ) -> None:
        """Initialize the coordinator."""
        self.client = client
        self._did_initial_backfill = False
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

    async def _async_import_meter_statistics(
        self, meters: dict[str, dict[str, Any]]
    ) -> None:
        """Import exact-day external statistics idempotently into HA Recorder."""
        for meter in meters.values():
            daily_values = meter.get("daily_values") or []
            if not daily_values:
                continue

            stat_id = statistic_id_for_meter(meter)
            unit, unit_class = _meter_unit_info(meter["kind"])

            last_stats = await get_instance(self.hass).async_add_executor_job(
                get_last_statistics, self.hass, 1, stat_id, True, {"sum", "state"}
            )
            last_start_ts: float | None = None
            running_sum = 0.0
            if stat_id in last_stats and last_stats[stat_id]:
                last_row = last_stats[stat_id][0]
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

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch latest data from Brunata Online."""
        days = BACKFILL_DAYS_REFRESH if self._did_initial_backfill else BACKFILL_DAYS_INITIAL
        try:
            data = await self.client.async_get_data(consumption_days=days)
        except BrunataAuthError as err:
            raise ConfigEntryAuthFailed(
                "Brunata Online authentication failed. Please reconfigure credentials."
            ) from err
        except Exception as exception:
            raise UpdateFailed(str(exception)) from exception

        meters = data.get("meters") or {}
        if not meters:
            _LOGGER.warning("Brunata API returned zero active meters with readings")

        try:
            await self._async_import_meter_statistics(meters)
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.warning("Failed to import Brunata external statistics: %s", err)

        self._did_initial_backfill = True
        self._update_polling_interval(meters)
        return data
