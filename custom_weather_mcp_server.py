"""Weather MCP server (stdio) backed by the OpenWeather API.

Run by the MCP client as a subprocess; it can also be started by hand for testing:
    python custom_weather_mcp_server.py

Production notes
- Never print to stdout: stdout is the MCP protocol channel. All logging goes to stderr.
- The API key is read from the environment (OPENWEATHER_API_KEY) and is never logged.
- Every tool returns {"ok": True, ...} or {"ok": False, "error": "..."}; tools do not raise.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from collections import Counter, OrderedDict
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ---------------------------------------------------------------- configuration
load_dotenv(Path(__file__).resolve().parent / ".env")   # no-op when the file is absent (production)

logging.basicConfig(
    stream=sys.stderr,
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s weather-mcp: %(message)s",
)
log = logging.getLogger("weather-mcp")

API_KEY = (os.getenv("OPENWEATHER_API_KEY") or "").strip()
BASE_URL = os.getenv("OPENWEATHER_BASE_URL", "https://api.openweathermap.org/data/2.5").rstrip("/")
HTTP_TIMEOUT = float(os.getenv("WEATHER_HTTP_TIMEOUT", "10"))
CACHE_TTL = int(os.getenv("WEATHER_CACHE_TTL_SECONDS", "600"))   # 0 disables the cache
CACHE_MAX = 256

if not API_KEY:
    log.warning("OPENWEATHER_API_KEY is not set; weather tools will return an error until it is configured.")

mcp = FastMCP("Weather MCP Server")

# ------------------------------------------------------------------ http client
_session = requests.Session()
_session.mount(
    "https://",
    HTTPAdapter(max_retries=Retry(total=2, backoff_factor=0.5, status_forcelist=(502, 503, 504),
                                  allowed_methods=("GET",))),
)
_session.headers.update({"User-Agent": "travel-planner-weather-mcp/1.0"})

# ---------------------------------------------------------------- small TTL cache
_cache: "OrderedDict[tuple, tuple[float, Any]]" = OrderedDict()
_cache_lock = threading.Lock()


def _cache_get(key: tuple) -> Any | None:
    if CACHE_TTL <= 0:
        return None
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            _cache.move_to_end(key)
            return hit[1]
        _cache.pop(key, None)
    return None


def _cache_put(key: tuple, value: Any) -> None:
    if CACHE_TTL <= 0:
        return
    with _cache_lock:
        _cache[key] = (time.monotonic(), value)
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)


# ------------------------------------------------------------------- validation
_UNITS = {"metric": "°C", "imperial": "°F", "standard": "K"}
_CITY_RE = re.compile(r"[\x00-\x1f\x7f]")


def _clean_city(city: Any) -> str:
    text = _CITY_RE.sub(" ", str(city or "")).strip()
    text = re.sub(r"\s+", " ", text)
    if not text:
        raise ValueError("city is required, for example 'London' or 'London,GB'.")
    if len(text) > 100:
        raise ValueError("city is too long (max 100 characters).")
    return text


def _clean_units(units: Any) -> str:
    value = str(units or "metric").strip().lower()
    if value not in _UNITS:
        raise ValueError("units must be one of: metric, imperial, standard.")
    return value


# -------------------------------------------------------------------- api access
def _fetch(endpoint: str, city: str, units: str) -> dict[str, Any]:
    """Call OpenWeather and return parsed JSON, raising ValueError with a safe message."""
    if not API_KEY:
        raise ValueError("Weather service is not configured (missing OPENWEATHER_API_KEY).")

    key = (endpoint, city.lower(), units)
    cached = _cache_get(key)
    if cached is not None:
        return cached

    try:
        resp = _session.get(
            f"{BASE_URL}/{endpoint}",
            params={"q": city, "appid": API_KEY, "units": units},
            timeout=HTTP_TIMEOUT,
        )
    except requests.Timeout:
        raise ValueError("Weather service timed out. Please try again.") from None
    except requests.RequestException as exc:
        # Do not include str(exc): it can contain the request URL, which contains the API key.
        log.warning("OpenWeather request failed: %s", type(exc).__name__)
        raise ValueError("Weather service is unreachable right now.") from None

    if resp.status_code == 404:
        raise ValueError(f"City '{city}' was not found. Try 'City,CountryCode', e.g. 'Paris,FR'.")
    if resp.status_code == 401:
        log.error("OpenWeather rejected the API key (HTTP 401). New keys can take up to a few hours to activate.")
        raise ValueError("Weather service credentials were rejected.")
    if resp.status_code == 429:
        raise ValueError("Weather service rate limit reached. Please retry shortly.")
    if resp.status_code != 200:
        log.warning("OpenWeather returned HTTP %s", resp.status_code)
        raise ValueError(f"Weather service error (HTTP {resp.status_code}).")

    try:
        data = resp.json()
    except ValueError:
        raise ValueError("Weather service returned an invalid response.") from None
    if not isinstance(data, dict):
        raise ValueError("Weather service returned an unexpected response.")

    _cache_put(key, data)
    return data


def _round(value: Any, digits: int = 1) -> float | None:
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------------ tools
@mcp.tool()
def get_current_weather(city: str, units: str = "metric") -> dict[str, Any]:
    """Get the current weather for a city.

    Args:
        city: City name, optionally with a country code, e.g. "London" or "London,GB".
        units: "metric" (°C, m/s), "imperial" (°F, mph) or "standard" (K).
    """
    try:
        city = _clean_city(city)
        units = _clean_units(units)
        data = _fetch("weather", city, units)
        main = data.get("main") or {}
        weather = (data.get("weather") or [{}])[0]
        wind = data.get("wind") or {}
        return {
            "ok": True,
            "city": data.get("name") or city,
            "country": (data.get("sys") or {}).get("country"),
            "units": units,
            "temperature_unit": _UNITS[units],
            "temperature": _round(main.get("temp")),
            "feels_like": _round(main.get("feels_like")),
            "temp_min": _round(main.get("temp_min")),
            "temp_max": _round(main.get("temp_max")),
            "humidity": main.get("humidity"),
            "condition": weather.get("description"),
            "wind_speed": _round(wind.get("speed")),
            "cloudiness_percent": (data.get("clouds") or {}).get("all"),
        }
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception:  # last-resort guard: a tool must never crash the MCP server
        log.exception("Unexpected error in get_current_weather")
        return {"ok": False, "error": "Unexpected weather service error."}


@mcp.tool()
def get_forecast(city: str, days: int = 5, units: str = "metric") -> dict[str, Any]:
    """Get a daily weather forecast summary for a city (up to 5 days).

    Args:
        city: City name, optionally with a country code, e.g. "Tokyo" or "Paris,FR".
        days: Number of days to summarise, 1 to 5.
        units: "metric" (°C), "imperial" (°F) or "standard" (K).
    """
    try:
        city = _clean_city(city)
        units = _clean_units(units)
        try:
            days = max(1, min(int(days), 5))
        except (TypeError, ValueError):
            days = 5

        data = _fetch("forecast", city, units)
        entries = data.get("list")
        if not isinstance(entries, list) or not entries:
            raise ValueError("No forecast data is available for this city.")

        # Group the 3-hourly entries by calendar date and summarise each day.
        by_day: "OrderedDict[str, list[dict]]" = OrderedDict()
        for item in entries:
            stamp = str(item.get("dt_txt") or "")
            if len(stamp) >= 10:
                by_day.setdefault(stamp[:10], []).append(item)

        forecast = []
        for date, items in list(by_day.items())[:days]:
            temps = [i["main"]["temp"] for i in items if isinstance(i.get("main"), dict) and "temp" in i["main"]]
            conditions = Counter(
                (i.get("weather") or [{}])[0].get("description") for i in items if i.get("weather")
            )
            rain_chance = max((i.get("pop") or 0) for i in items)
            forecast.append({
                "date": date,
                "temp_min": _round(min(temps)) if temps else None,
                "temp_max": _round(max(temps)) if temps else None,
                "condition": conditions.most_common(1)[0][0] if conditions else None,
                "rain_chance_percent": int(round(float(rain_chance) * 100)),
            })

        city_info = data.get("city") or {}
        return {
            "ok": True,
            "city": city_info.get("name") or city,
            "country": city_info.get("country"),
            "units": units,
            "temperature_unit": _UNITS[units],
            "forecast": forecast,
        }
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception:
        log.exception("Unexpected error in get_forecast")
        return {"ok": False, "error": "Unexpected weather service error."}


if __name__ == "__main__":
    mcp.run(transport="stdio")
