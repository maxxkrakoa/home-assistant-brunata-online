"""Constants used by the Brunata API."""

from enum import Enum

# API Constants
BASE_URL = "https://online.brunata.com"
API_URL = f"{BASE_URL}/online-webservice/v2/rest"

OAUTH2_URL = f"{BASE_URL}/online-auth-webservice/v1/rest"
CLIENT_ID = "82770188-c92e-4d16-927d-a15c472eda55"
REDIRECT = f"{BASE_URL}/auth-redirect"

CONSUMPTION_URL = f"{BASE_URL}/consumption-overview"

# Default headers
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0"
    ),
    "Sec-Ch-Ua": '"Not/A)Brand";v="8", "Chromium";v="126", "Microsoft Edge";v="126"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "Accept-Language": "en",
    "Connection": "keep-alive",
}


class Consumption(Enum):
    """Enum for the different types of consumption."""

    HEATING = 1
    WATER = 2
    ELECTRICITY = 3
    OTHER = 6


class Interval(Enum):
    """Enum for the different types of intervals."""

    HOUR = "H"
    DAY = "D"
    WEEK = "W"
    MONTH = "M"
    YEAR = "Y"
