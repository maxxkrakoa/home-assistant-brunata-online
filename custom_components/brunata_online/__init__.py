"""The Home Assistant Brunata Online integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import BrunataOnlineApiClient
from .const import CONF_PASSWORD, CONF_USERNAME, DOMAIN
from .coordinator import BrunataOnlineDataUpdateCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BUTTON]
SERVICE_UPDATE_DATA = "update_data"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Home Assistant Brunata Online from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    session = async_get_clientsession(hass)
    client = BrunataOnlineApiClient(
        username=entry.data[CONF_USERNAME],
        password=entry.data[CONF_PASSWORD],
        session=session,
    )
    coordinator = BrunataOnlineDataUpdateCoordinator(hass, client, entry=entry)

    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator

    if not hass.services.has_service(DOMAIN, SERVICE_UPDATE_DATA):

        async def handle_update_data(call: ServiceCall) -> None:
            """Refresh all active Brunata Online config entries."""
            for coord in list(hass.data.get(DOMAIN, {}).values()):
                await coord.async_request_refresh()

        hass.services.async_register(DOMAIN, SERVICE_UPDATE_DATA, handle_update_data)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    coordinator.schedule_initial_backfill()

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        coordinator = hass.data[DOMAIN].pop(entry.entry_id, None)
        if coordinator is not None:
            await coordinator.async_cancel_backfill()
        if not hass.data.get(DOMAIN) and hass.services.has_service(
            DOMAIN, SERVICE_UPDATE_DATA
        ):
            hass.services.async_remove(DOMAIN, SERVICE_UPDATE_DATA)

    return unload_ok
