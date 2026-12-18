"""Optional live integration test against Brunata Online.

Skipped unless BRUNATA_USERNAME and BRUNATA_PASSWORD are set in the environment.
"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import aiohttp
import pytest


def _load_dotenv() -> None:
    """Load key=value pairs from repo-root .env if present (without overriding env)."""
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


_load_dotenv()
_USERNAME = os.environ.get("BRUNATA_USERNAME")
_PASSWORD = os.environ.get("BRUNATA_PASSWORD")

pytestmark = pytest.mark.skipif(
    not (_USERNAME and _PASSWORD),
    reason="Set BRUNATA_USERNAME and BRUNATA_PASSWORD to run live Brunata tests",
)


def _import_client():
    """Import BrunataOnlineApiClient with Home Assistant helpers mocked."""
    mock_hass = SimpleNamespace()
    mock_hass.helpers = SimpleNamespace()
    mock_hass.helpers.aiohttp_client = SimpleNamespace()
    mock_hass.helpers.aiohttp_client.async_get_clientsession = MagicMock()

    with patch.dict(
        sys.modules,
        {
            "homeassistant": mock_hass,
            "homeassistant.helpers": mock_hass.helpers,
            "homeassistant.helpers.aiohttp_client": mock_hass.helpers.aiohttp_client,
        },
    ):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if repo_root not in sys.path:
            sys.path.append(repo_root)
        from custom_components.brunata_online.brunata.api import BrunataOnlineApiClient

        return BrunataOnlineApiClient


@pytest.mark.anyio
async def test_live_auth_and_meters():
    """Verify live authentication and meter fetching with real credentials."""
    BrunataOnlineApiClient = _import_client()

    async with aiohttp.ClientSession() as session:
        client = BrunataOnlineApiClient(_USERNAME, _PASSWORD, session)
        assert await client._get_tokens() is True
        await client.fetch_meters()
