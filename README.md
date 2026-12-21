# Home Assistant Brunata Online

Home Assistant custom integration for Brunata Online (`online.brunata.com` v2 REST API + Keycloak PKCE auth).

## Features
- **True cumulative meter sensors** from `/consumer/meters` (`TOTAL_INCREASING`, `kWh` for electricity, `m³` for water) — dynamically discovered per physical meter with `DeviceInfo` and rich metadata attributes.
- **Exact-day Energy Dashboard attribution** via idempotent external statistics import (`async_add_external_statistics`), backfilling the last 90 days on initial setup.
- **Adaptive cloud polling**: polls every 30 min during the daily publish window (`00:30–05:00` local time) until all transmitting meters have today's reading, then backs off to every 6 hours.
- **Diagnostic entities**: `Last reading` timestamp sensor per meter and a `Refresh data` button entity.
- **Native HA hygiene**: reuses HA's shared `aiohttp.ClientSession` without mutating its headers, raises `ConfigEntryAuthFailed` on invalid credentials, and declares `iot_class: cloud_polling`.

## Energy Dashboard Note
Because Brunata meters only transmit once per day (typically `01:00–03:00`), you can point the Energy Dashboard directly at either:
- The **exact-day external statistics** (`brunata_online:electricity_<meterId>`, `brunata_online:water_<meterId>`) — recommended for accurate day-by-day attribution and historical backfill.
- Or the cumulative meter entities (`sensor.brunata_electricity_meter`, `sensor.brunata_water_meter`).

## Manual Update Trigger
Use the **Refresh data** button on the Brunata device, standard `homeassistant.update_entity`, or the `brunata_online.update_data` action.

## Debugging
```yaml
logger:
  default: info
  logs:
    custom_components.brunata_online: debug
```
