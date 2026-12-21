"""Test BrunataOnlineApiClient internal logic."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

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
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from custom_components.brunata_online.brunata.api import (
        BrunataOnlineApiClient,
        end_of_interval,
        start_of_interval,
    )
    from custom_components.brunata_online.brunata.const import Interval


def test_init_does_not_modify_session_headers():
    """Ensure __init__ never mutates headers on HA's shared ClientSession."""
    mock_session = MagicMock()
    mock_session.headers = MagicMock()

    client = BrunataOnlineApiClient("u", "p", mock_session)
    mock_session.headers.update.assert_not_called()

    client._auth_header = "Bearer test"
    built = client._build_headers({"Referer": "https://online.brunata.com"})
    assert built["Authorization"] == "Bearer test"
    assert built["Referer"] == "https://online.brunata.com"


def test_interval_timestamps_are_utc():
    start = start_of_interval(Interval.DAY, days=14)
    end = end_of_interval(Interval.DAY)
    assert start.endswith("T00:00:00.000Z")
    assert end.endswith("T23:59:59.999Z")


@pytest.mark.anyio
async def test_auth_flow_is_async():
    """Test that Keycloak PKCE auth flow uses an isolated async aiohttp session."""
    mock_session = MagicMock()
    mock_client_session_class = MagicMock()
    mock_auth_session = MagicMock()
    mock_client_session_class.return_value.__aenter__.return_value = mock_auth_session

    mock_request_ctx = AsyncMock()
    mock_response = AsyncMock()
    mock_request_ctx.__aenter__.return_value = mock_response
    mock_request_ctx.__aexit__.return_value = None

    mock_response.status = 200
    mock_response.text.return_value = (
        '<form id="kc-form-login" '
        'action="https://online.brunata.com/iam/realms/online-prod/login-actions/authenticate?session_code=123" '
        'method="post">'
    )
    mock_response.json.return_value = {"access_token": "fake"}
    mock_response.headers = MagicMock()
    mock_response.headers.get.return_value = "https://online.brunata.com/auth-redirect?code=123"

    mock_auth_session.request.return_value = mock_request_ctx

    mock_aiohttp = MagicMock()
    mock_aiohttp.ClientSession = mock_client_session_class

    with patch.dict(BrunataOnlineApiClient._b2c_auth.__globals__, {"aiohttp": mock_aiohttp}):
        client = BrunataOnlineApiClient("u", "p", mock_session)
        tokens = await client._b2c_auth()
        assert tokens == {"access_token": "fake"}
        assert mock_auth_session.request.called
