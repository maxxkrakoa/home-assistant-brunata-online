"""Brunata Online API Client"""

import base64
import hashlib
import html
import logging
import os
import re
import urllib.parse
from datetime import datetime, timedelta
import copy

import asyncio
from socket import gaierror
from aiohttp import ClientResponse, ClientError
import aiohttp


from .const import (
    API_URL,
    CLIENT_ID,
    CONSUMPTION_URL,
    HEADERS,
    OAUTH2_URL,
    REDIRECT,
    Consumption,
    Interval,
)

# logging.basicConfig(level=logging.DEBUG)
_LOGGER: logging.Logger = logging.getLogger(__package__)
TIMEOUT = 10


def start_of_interval(interval: Interval, offset: timedelta | None) -> str:
    """Returns start of year if interval is 'M', otherwise 30 days ago"""
    date = datetime.now()
    if offset is not None:
        date += offset
    if interval is Interval.MONTH:
        date = date.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        # Fetch a rolling 30 day window to safely cross month boundaries
        date = date - timedelta(days=30)
        date = date.replace(hour=0, minute=0, second=0, microsecond=0)
    return f"{date.isoformat()}.000Z"


def end_of_interval(interval: Interval, offset: timedelta | None) -> str:
    """Returns end of year if interval is 'M', otherwise current day"""
    date = datetime.now()
    if offset is not None:
        date += offset
    if interval is Interval.MONTH:
        date = date.replace(month=12, day=31, hour=23, minute=59, second=59, microsecond=0)
    else:
        date = date.replace(hour=23, minute=59, second=59, microsecond=0)
    return f"{date.isoformat()}.999Z"


class BrunataOnlineApiClient:
    """Brunata Online API Client"""

    def __init__(self, username: str, password: str, session: aiohttp.ClientSession) -> None:
        self._username = username
        self._password = password
        self._session = session
        self._power = {}
        self._water = {}
        self._heating = {}
        self._other = {}
        self._tokens = {}
        self._session.headers.update(HEADERS)

    def _is_token_valid(self, token: str) -> bool:
        if not self._tokens:
            return False
        match token:
            case "access_token" | "access":
                ts = self._tokens.get("expires_on")
                if not ts or datetime.fromtimestamp(ts) < datetime.now() + timedelta(minutes=5):
                    return False
            case "refresh_token" | "refresh":
                ts = self._tokens.get("refresh_token_expires_on")
                if not ts or datetime.fromtimestamp(ts) < datetime.now() + timedelta(minutes=5):
                    return False
        return True

    async def _renew_tokens(self) -> dict:
        if self._is_token_valid("access_token"):
            _LOGGER.debug(
                "Token is not expired, expires in %d seconds",
                self._tokens.get("expires_on") - int(datetime.now().timestamp()),
            )
            return self._tokens
        # Get OAuth 2.0 token object
        try:
            tokens = await self.api_wrapper(
                method="POST",
                url=f"{OAUTH2_URL}/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self._tokens.get("refresh_token"),
                    "client_id": CLIENT_ID,
                },
            )
        except Exception as error:  # pylint: disable=broad-except
            _LOGGER.error("An error occurred while trying to renew tokens: %s", error)
            return {}
        if not tokens:
            return {}
        return await tokens.json()

    async def _b2c_auth(self) -> dict:
        # Initialize challenge values
        code_verifier = base64.urlsafe_b64encode(os.urandom(40)).decode("utf-8")
        code_verifier = re.sub("[^a-zA-Z0-9]+", "", code_verifier)
        code_challenge = hashlib.sha256(code_verifier.encode("utf-8")).digest()
        code_challenge = (
            base64.urlsafe_b64encode(code_challenge).decode("utf-8").replace("=", "")
        )
        
        jar = aiohttp.CookieJar(unsafe=True, quote_cookie=False)
        async with aiohttp.ClientSession(cookie_jar=jar, headers=HEADERS) as auth_session:
            # Initial authorization call (redirects to Keycloak login form)
            async with auth_session.request(
                method="GET",
                url=f"{OAUTH2_URL}/authorize",
                params={
                    "client_id": CLIENT_ID,
                    "redirect_uri": REDIRECT,
                    "scope": "openid profile email",
                    "response_type": "code",
                    "code_challenge": code_challenge,
                    "code_challenge_method": "S256",
                },
            ) as req_code:
                _LOGGER.debug("Initial authorization response status: %s", req_code.status)
                req_code_text = await req_code.text()
                match = re.search(
                    r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"',
                    req_code_text,
                )
                if not match:
                    _LOGGER.error(
                        "Failed to find Keycloak login form. Content excerpt: %s",
                        req_code_text[:500],
                    )
                    return {}
                action_url = html.unescape(match.group(1))

            # Post credentials to Keycloak login action
            _LOGGER.debug("Attempting Keycloak login for user: %s", self._username)
            async with auth_session.request(
                method="POST",
                url=action_url,
                data={
                    "username": self._username,
                    "password": self._password,
                    "credentialId": "",
                },
                allow_redirects=False,
            ) as req_confirm:
                redirect = req_confirm.headers.get("Location")
                _LOGGER.debug("Confirmation response status: %d, redirect location: %s", req_confirm.status, redirect)
                if not redirect or not redirect.startswith(REDIRECT):
                    _LOGGER.error("Invalid redirect location: %s", redirect)
                    return {}
                try:
                    auth_code = urllib.parse.parse_qs(
                        urllib.parse.urlparse(redirect).query
                    )["code"][0]
                except KeyError:
                    _LOGGER.error(
                        "An error has occurred while attempting to authenticate. \
                            Please ensure your credentials are correct"
                    )
                    return {}

            # Get OAuth 2.0 token object
            _LOGGER.debug("Exchanging auth code for tokens")
            async with auth_session.request(
                method="POST",
                url=f"{OAUTH2_URL}/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": CLIENT_ID,
                    "redirect_uri": REDIRECT,
                    "code": auth_code,
                    "code_verifier": code_verifier,
                },
            ) as tokens:
                _LOGGER.debug("Token exchange status: %s", tokens.status)
                return await tokens.json()

    async def _get_tokens(self) -> bool:
        """
        Get access/refresh tokens using credentials or refresh token
        Returns True if tokens are valid
        """
        # Check values
        if self._is_token_valid("refresh_token"):
            _LOGGER.debug("Refreshing tokens using refresh_token")
            tokens = await self._renew_tokens()
        else:
            _LOGGER.debug("Starting new B2C authentication flow")
            tokens = await self._b2c_auth()
        # Ensure validity of tokens
        if tokens.get("access_token"):
            # Add access token to session headers
            self._session.headers.update(
                {
                    "Authorization": f"{tokens.get('token_type')} {tokens.get('access_token')}",
                }
            )
            now_ts = int(datetime.now().timestamp())
            if not tokens.get("expires_on") and tokens.get("expires_in"):
                tokens["expires_on"] = now_ts + int(tokens["expires_in"])
            # Calculate refresh expiry
            refresh_ttl = tokens.get("refresh_expires_in") or tokens.get("refresh_token_expires_in")
            if tokens.get("refresh_token") != self._tokens.get("refresh_token") and refresh_ttl:
                tokens["refresh_token_expires_on"] = now_ts + int(refresh_ttl)
            self._tokens.update(tokens)
        else:
            self._tokens = {}
            _LOGGER.error("Failed to get tokens")
        return bool(self._tokens)

    async def fetch_meters(self) -> None:
        """Get all meters associated with the account."""
        if not await self._get_tokens():
            return
        meters_req = await self.api_wrapper(
            method="GET",
            url=f"{API_URL}/consumer/superallocationunits",
            headers={
                "Referer": CONSUMPTION_URL,
            },
        )
        if not meters_req:
            return
        meters = await meters_req.json()
        water_units = []
        heating_units = []
        power_units = []
        other_units = []
        for meter in meters:
            # convert meter superAllocationUnit to Consumption enum
            try:
                type = Consumption(meter.get("superAllocationUnit"))
            except ValueError as e:
                _LOGGER.error("Unknown meter type: %s", e)
                continue

            match type:
                case Consumption.HEATING:  # Heating
                    heating_units += meter.get("allocationUnits")
                case Consumption.WATER:  # Water
                    water_units += meter.get("allocationUnits")
                case Consumption.ELECTRICITY:  # Electricity
                    power_units += meter.get("allocationUnits")
                case Consumption.OTHER:  # Other
                    other_units += meter.get("allocationUnits")
        _LOGGER.info("Meter info: %s", str(meters))
        init = {"Meters": {"Day": {}, "Month": {}}}
        if heating_units:
            _LOGGER.debug("🔥 Heating meter(s) found")
            self._heating.update(copy.deepcopy(init))
            self._heating.update({"Units": heating_units})
        if water_units:
            _LOGGER.debug("💧 Water meter(s) found")
            self._water.update(copy.deepcopy(init))
            self._water.update({"Units": water_units})
        if power_units:
            _LOGGER.debug("⚡ Energy meter(s) found")
            self._power.update(copy.deepcopy(init))
            self._power.update({"Units": power_units})
        if other_units:
            _LOGGER.debug("🔌 Other meter(s) found")
            self._other.update(copy.deepcopy(init))
            self._other.update({"Units": other_units})

    async def fetch_consumption(self, _type: Consumption, interval: Interval) -> None:
        """Get consumption data for a specific meter type."""
        if not await self._get_tokens():
            return
        match _type:
            case Consumption.ELECTRICITY:
                usage = self._power
            case Consumption.WATER:
                usage = self._water
            case Consumption.HEATING:
                usage = self._heating
            case Consumption.OTHER:
                usage = self._other
        if not usage:
            _LOGGER.debug("No %s meter was found", _type.name.lower())
            return
        consumption = []
        for unit in usage["Units"]:
            req = await self.api_wrapper(
                method="GET",
                url=f"{API_URL}/consumer/consumption",
                params={
                    "startdate": start_of_interval(
                        interval, offset=timedelta(seconds=0)
                    ),
                    "enddate": end_of_interval(
                        interval, offset=timedelta(seconds=0)
                    ),
                    "interval": interval.value,
                    "allocationunit": unit,
                },
                headers={
                    "Referer": f"{CONSUMPTION_URL}/{_type.name.lower()}",
                },
            )
            if req:
                consumption.append(await req.json())
        # Add all metrics that are not None
        mapped_data = {
            meter.get("meter").get("meterId")
            or index: {
                "Name": meter.get("meter").get("placement") or index,
                "Values": {
                    entry.get("fromDate")[
                        : 10 if interval is Interval.DAY else 7
                    ]: entry.get("consumption")
                    for entry in meter["consumptionValues"]
                    if entry.get("consumption") is not None
                },
            }
            for lines in consumption
            for index, meter in enumerate(lines["consumptionLines"])
        }
        
        _LOGGER.debug(
            "Parsed %s %s meter values: %s",
            interval.name.capitalize(),
            _type.name.capitalize(),
            mapped_data
        )

        usage["Meters"][interval.name.capitalize()].update(mapped_data)

    def get_consumption(self) -> dict:
        """Return consumption data."""
        return {
            "Heating": self._heating,
            "Water": self._water,
            "Electricity": self._power,
            "Other": self._other
        }

    async def api_wrapper(self, **args) -> ClientResponse:
        """Get information from the API."""
        async with asyncio.timeout(TIMEOUT):
            try:
                async with self._session.request(**args) as response:
                    body = await response.read()
                    if response.status >= 400:
                        _LOGGER.error("API error %s from %s: %s", response.status, args["url"], body.decode("utf-8", errors="replace"))
                    else:
                        _LOGGER.debug("API Response from %s: %s", args["url"], body.decode("utf-8", errors="replace")[:1000])
                    response.raise_for_status()
                    return response
            except asyncio.TimeoutError as exception:
                _LOGGER.error(
                    "Timeout error fetching information from %s - %s",
                    args["url"],
                    exception,
                )

            except (KeyError, TypeError) as exception:
                _LOGGER.error(
                    "Error parsing information from %s - %s",
                    args["url"],
                    exception,
                )
            except (ClientError, gaierror) as exception:
                _LOGGER.error(
                    "Error fetching information from %s - %s",
                    args["url"],
                    exception,
                )
            except Exception as exception:  # pylint: disable=broad-except
                _LOGGER.error("Something really wrong happened! - %s", exception)
