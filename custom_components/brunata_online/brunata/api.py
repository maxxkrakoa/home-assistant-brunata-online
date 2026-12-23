"""Brunata Online API Client."""

import asyncio
import base64
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import html
import logging
import os
import re
from socket import gaierror
import time
import urllib.parse

import aiohttp
from aiohttp import ClientError, ClientResponse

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

_LOGGER: logging.Logger = logging.getLogger(__package__)
TIMEOUT = 15


class BrunataAuthError(Exception):
    """Raised when authentication with Brunata Online fails."""


def start_of_interval(
    interval: Interval,
    offset: timedelta | None = None,
    days: int = 30,
) -> str:
    """Return UTC ISO-8601 start timestamp for the requested interval."""
    date = datetime.now(timezone.utc)
    if offset is not None:
        date += offset
    if interval is Interval.MONTH:
        date = date.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    elif interval is Interval.YEAR:
        date = date.replace(
            year=date.year - 1, month=1, day=1, hour=0, minute=0, second=0, microsecond=0
        )
    else:
        date = (date - timedelta(days=days)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    return date.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def end_of_interval(
    interval: Interval,
    offset: timedelta | None = None,
) -> str:
    """Return UTC ISO-8601 end timestamp for the requested interval."""
    date = datetime.now(timezone.utc)
    if offset is not None:
        date += offset
    if interval is Interval.MONTH:
        date = date.replace(
            month=12, day=31, hour=23, minute=59, second=59, microsecond=0
        )
    else:
        date = date.replace(hour=23, minute=59, second=59, microsecond=0)
    return date.strftime("%Y-%m-%dT%H:%M:%S.999Z")


class BrunataOnlineApiClient:
    """Low-level Brunata Online API Client.

    Does NOT mutate headers on the supplied shared aiohttp.ClientSession.
    """

    def __init__(
        self, username: str, password: str, session: aiohttp.ClientSession
    ) -> None:
        self._username = username
        self._password = password
        self._session = session
        self._power: dict = {}
        self._water: dict = {}
        self._heating: dict = {}
        self._other: dict = {}
        self._tokens: dict = {}
        self._auth_header: str | None = None
        self._token_lock = asyncio.Lock()
        self.last_auth_failed: bool = False

    def _build_headers(self, extra: dict | None = None) -> dict:
        """Build per-request headers without mutating shared session headers."""
        headers = dict(HEADERS)
        if self._auth_header:
            headers["Authorization"] = self._auth_header
        if extra:
            headers.update(extra)
        return headers

    def _is_token_valid(self, token: str) -> bool:
        if not self._tokens:
            return False
        now = datetime.now(timezone.utc)
        match token:
            case "access_token" | "access":
                ts = self._tokens.get("expires_on")
                if (
                    not ts
                    or datetime.fromtimestamp(ts, tz=timezone.utc)
                    < now + timedelta(minutes=5)
                ):
                    return False
            case "refresh_token" | "refresh":
                ts = self._tokens.get("refresh_token_expires_on")
                if (
                    not ts
                    or datetime.fromtimestamp(ts, tz=timezone.utc)
                    < now + timedelta(minutes=5)
                ):
                    return False
        return True

    async def _renew_tokens(self) -> dict:
        if self._is_token_valid("access_token"):
            _LOGGER.debug(
                "Token is still valid for %d seconds",
                self._tokens.get("expires_on") - int(datetime.now(timezone.utc).timestamp()),
            )
            return self._tokens
        try:
            payload = await self.api_wrapper_json(
                method="POST",
                url=f"{OAUTH2_URL}/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self._tokens.get("refresh_token"),
                    "client_id": CLIENT_ID,
                },
                include_auth=False,
            )
        except Exception as error:  # pylint: disable=broad-except
            _LOGGER.error("Error renewing tokens: %s", error)
            return {}
        return payload if isinstance(payload, dict) else {}

    async def _b2c_auth(self) -> dict:
        """Authenticate via Keycloak authorization code + PKCE flow."""
        started = time.monotonic()
        code_verifier = base64.urlsafe_b64encode(os.urandom(40)).decode("utf-8")
        code_verifier = re.sub("[^a-zA-Z0-9]+", "", code_verifier)
        code_challenge = hashlib.sha256(code_verifier.encode("utf-8")).digest()
        code_challenge = (
            base64.urlsafe_b64encode(code_challenge).decode("utf-8").replace("=", "")
        )

        # Isolated session/cookie jar ONLY for the short-lived login redirect chain
        jar = aiohttp.CookieJar(unsafe=True, quote_cookie=False)
        timeout = aiohttp.ClientTimeout(total=TIMEOUT)
        async with asyncio.timeout(TIMEOUT):
            async with aiohttp.ClientSession(
                cookie_jar=jar, headers=HEADERS, timeout=timeout
            ) as auth_session:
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
                    _LOGGER.debug("Initial authorization status: %s", req_code.status)
                    req_code_text = await req_code.text()
                    match = re.search(
                        r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"',
                        req_code_text,
                    )
                    if not match:
                        _LOGGER.error(
                            "Failed to find Keycloak login form. Excerpt: %s",
                            req_code_text[:500],
                        )
                        return {}
                    action_url = html.unescape(match.group(1))

                _LOGGER.debug("Posting Keycloak credentials for user: %s", self._username)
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
                    _LOGGER.debug(
                        "Confirmation status: %d, redirect: %s",
                        req_confirm.status,
                        redirect,
                    )
                    if not redirect or not redirect.startswith(REDIRECT):
                        _LOGGER.error("Invalid redirect location after login")
                        return {}
                    try:
                        auth_code = urllib.parse.parse_qs(
                            urllib.parse.urlparse(redirect).query
                        )["code"][0]
                    except KeyError:
                        _LOGGER.error("Authentication failed: missing authorization code")
                        return {}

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
                    _LOGGER.debug(
                        "Token exchange status: %s (elapsed: %.2fs)",
                        tokens.status,
                        time.monotonic() - started,
                    )
                    if tokens.status >= 400:
                        return {}
                    return await tokens.json()

    async def _get_tokens(self) -> bool:
        """Ensure valid access/refresh tokens exist (serialized across concurrent callers)."""
        if self._is_token_valid("access_token") and self._auth_header:
            return True

        async with self._token_lock:
            self.last_auth_failed = False
            if self._is_token_valid("access_token") and self._auth_header:
                return True

            if self._is_token_valid("refresh_token"):
                _LOGGER.debug("Refreshing tokens using refresh_token")
                tokens = await self._renew_tokens()
                if not tokens.get("access_token"):
                    _LOGGER.debug("Refresh failed, falling back to full login")
                    tokens = await self._b2c_auth()
            else:
                _LOGGER.debug("Starting new Keycloak authentication flow")
                tokens = await self._b2c_auth()

            if tokens and tokens.get("access_token"):
                token_type = tokens.get("token_type", "Bearer")
                self._auth_header = f"{token_type} {tokens['access_token']}"
                now_ts = int(datetime.now(timezone.utc).timestamp())
                if not tokens.get("expires_on") and tokens.get("expires_in"):
                    tokens["expires_on"] = now_ts + int(tokens["expires_in"])
                refresh_ttl = tokens.get("refresh_expires_in") or tokens.get(
                    "refresh_token_expires_in"
                )
                if (
                    tokens.get("refresh_token") != self._tokens.get("refresh_token")
                    and refresh_ttl
                ):
                    tokens["refresh_token_expires_on"] = now_ts + int(refresh_ttl)
                self._tokens.update(tokens)
                return True

            self._tokens = {}
            self._auth_header = None
            self.last_auth_failed = True
            _LOGGER.error("Failed to acquire Brunata access tokens")
            return False

    async def fetch_meter_readings(self) -> list[dict]:
        """Fetch all meters and their latest cumulative readings from /consumer/meters."""
        started = time.monotonic()
        if not await self._get_tokens():
            raise BrunataAuthError("Invalid credentials or failed to obtain token")
        data = await self.api_wrapper_json(
            method="GET",
            url=f"{API_URL}/consumer/meters",
            headers={"Referer": CONSUMPTION_URL},
        )
        _LOGGER.debug(
            "Fetched /consumer/meters in %.2fs (%d item(s))",
            time.monotonic() - started,
            len(data) if isinstance(data, list) else 0,
        )
        if not isinstance(data, list):
            return []
        return data

    async def fetch_meters(self) -> None:
        """Fetch super allocation units associated with the account."""
        if not await self._get_tokens():
            raise BrunataAuthError("Invalid credentials or failed to obtain token")
        meters = await self.api_wrapper_json(
            method="GET",
            url=f"{API_URL}/consumer/superallocationunits",
            headers={"Referer": CONSUMPTION_URL},
        )
        if not isinstance(meters, list):
            return
        water_units: list[str] = []
        heating_units: list[str] = []
        power_units: list[str] = []
        other_units: list[str] = []
        for meter in meters:
            try:
                meter_type = Consumption(meter.get("superAllocationUnit"))
            except ValueError as err:
                _LOGGER.error("Unknown meter type: %s", err)
                continue

            match meter_type:
                case Consumption.HEATING:
                    heating_units += meter.get("allocationUnits", [])
                case Consumption.WATER:
                    water_units += meter.get("allocationUnits", [])
                case Consumption.ELECTRICITY:
                    power_units += meter.get("allocationUnits", [])
                case Consumption.OTHER:
                    other_units += meter.get("allocationUnits", [])

        init = {"Meters": {"Day": {}, "Month": {}}}
        if heating_units:
            self._heating.update(copy.deepcopy(init))
            self._heating["Units"] = heating_units
        if water_units:
            self._water.update(copy.deepcopy(init))
            self._water["Units"] = water_units
        if power_units:
            self._power.update(copy.deepcopy(init))
            self._power["Units"] = power_units
        if other_units:
            self._other.update(copy.deepcopy(init))
            self._other["Units"] = other_units

    async def fetch_consumption_for_unit(
        self,
        allocation_unit: str,
        interval: Interval = Interval.DAY,
        days: int = 30,
        referer_suffix: str = "",
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict | None:
        """Fetch raw consumption payload for a single allocation unit."""
        if not await self._get_tokens():
            raise BrunataAuthError("Invalid credentials or failed to obtain token")
        referer = (
            f"{CONSUMPTION_URL}/{referer_suffix}" if referer_suffix else CONSUMPTION_URL
        )
        payload = await self.api_wrapper_json(
            method="GET",
            url=f"{API_URL}/consumer/consumption",
            params={
                "startdate": start_date or start_of_interval(interval, days=days),
                "enddate": end_date or end_of_interval(interval),
                "interval": interval.value,
                "allocationunit": allocation_unit,
            },
            headers={"Referer": referer},
        )
        return payload if isinstance(payload, dict) else None

    async def fetch_consumption(
        self, _type: Consumption, interval: Interval, days: int = 30
    ) -> None:
        """Get consumption data for a specific meter category."""
        if not await self._get_tokens():
            raise BrunataAuthError("Invalid credentials or failed to obtain token")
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
            payload = await self.fetch_consumption_for_unit(
                allocation_unit=unit,
                interval=interval,
                days=days,
                referer_suffix=_type.name.lower(),
            )
            if payload:
                consumption.append(payload)
        mapped_data = {
            meter.get("meter").get("meterId")
            or index: {
                "Name": meter.get("meter").get("placement") or index,
                "Values": {
                    entry.get("fromDate")[: 10 if interval is Interval.DAY else 7]: entry.get("consumption")
                    for entry in meter.get("consumptionValues", [])
                    if entry.get("consumption") is not None
                },
            }
            for lines in consumption
            for index, meter in enumerate(lines.get("consumptionLines", []))
        }
        usage["Meters"][interval.name.capitalize()].update(mapped_data)

    def get_consumption(self) -> dict:
        """Return legacy consumption data mapping."""
        return {
            "Heating": self._heating,
            "Water": self._water,
            "Electricity": self._power,
            "Other": self._other,
        }

    async def api_wrapper_json(
        self, *, include_auth: bool = True, **args
    ) -> dict | list | None:
        """Perform an HTTP request and decode JSON inside the response context."""
        extra_headers = args.pop("headers", None)
        headers = (
            self._build_headers(extra_headers)
            if include_auth
            else {**HEADERS, **(extra_headers or {})}
        )
        async with asyncio.timeout(TIMEOUT):
            try:
                async with self._session.request(headers=headers, **args) as response:
                    body = await response.read()
                    if response.status >= 400:
                        _LOGGER.error(
                            "API error %s from %s: %s",
                            response.status,
                            args.get("url"),
                            body.decode("utf-8", errors="replace")[:500],
                        )
                        if response.status == 401 and include_auth:
                            if headers.get("Authorization") == self._auth_header:
                                self._tokens = {}
                                self._auth_header = None
                            raise BrunataAuthError("Unauthorized (401) from Brunata API")
                    else:
                        _LOGGER.debug(
                            "API response from %s: %s",
                            args.get("url"),
                            body.decode("utf-8", errors="replace")[:500],
                        )
                    response.raise_for_status()
                    return await response.json()
            except BrunataAuthError:
                raise
            except asyncio.TimeoutError as exception:
                _LOGGER.error(
                    "Timeout error fetching %s - %s", args.get("url"), exception
                )
            except (KeyError, TypeError, ValueError) as exception:
                _LOGGER.error(
                    "Error parsing response from %s - %s", args.get("url"), exception
                )
            except (ClientError, gaierror) as exception:
                _LOGGER.error(
                    "Error fetching %s - %s", args.get("url"), exception
                )
            except Exception as exception:  # pylint: disable=broad-except
                _LOGGER.error("Unexpected error fetching %s - %s", args.get("url"), exception)
        return None
