from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from src.config import AppConfig
from src.filters import haversine_km
from src.models import CommuteResult, Listing, RunStats
from src.storage import Storage

logger = logging.getLogger(__name__)

TAIPEI_TZ = timezone(timedelta(hours=8))
_ROUTES_API_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
_FIELD_MASK = (
    "routes.duration,"
    "routes.distanceMeters,"
    "routes.legs.steps.travelMode,"
    "routes.legs.steps.staticDuration,"
    "routes.legs.steps.transitDetails"
)


class CommuteError(RuntimeError):
    """Raised when Google Routes API returns an error or invalid response."""


class DailyQuotaExceededError(CommuteError):
    """Raised when the configured daily Google Routes API call budget is reached."""


def next_weekday_departure_utc(
    hour: int = 7,
    minute: int = 0,
    now: datetime | None = None,
) -> str:
    """Return the next future weekday (Mon-Fri) at HH:MM Asia/Taipei in UTC RFC 3339."""
    current = now or datetime.now(TAIPEI_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=TAIPEI_TZ)
    else:
        current = current.astimezone(TAIPEI_TZ)

    candidate_date = current.date()
    while True:
        candidate_dt = datetime(
            candidate_date.year,
            candidate_date.month,
            candidate_date.day,
            hour,
            minute,
            0,
            tzinfo=TAIPEI_TZ,
        )
        if candidate_dt > current + timedelta(minutes=5) and candidate_dt.weekday() < 5:
            return candidate_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        candidate_date += timedelta(days=1)


def parse_duration_seconds(duration_str: str) -> int:
    """Parse Google Routes duration string (e.g. '2040s') into integer seconds."""
    match = re.match(r"^\s*(\d+(?:\.\d+)?)s\s*$", str(duration_str))
    if not match:
        raise CommuteError(f"Unexpected duration format: {duration_str!r}")
    return int(round(float(match.group(1))))


def build_transit_summary(route: dict[str, Any], total_minutes: int) -> str:
    """Format route steps into a concise Traditional Chinese transit summary."""
    legs = route.get("legs") or []
    if not legs:
        return f"大眾運輸 {total_minutes} 分鐘"

    parts: list[str] = []
    for step in legs[0].get("steps") or []:
        mode = step.get("travelMode", "")
        if mode == "WALK":
            raw_dur = step.get("staticDuration") or "0s"
            try:
                mins = max(1, round(parse_duration_seconds(raw_dur) / 60))
            except CommuteError:
                mins = 0
            if mins >= 1:
                parts.append(f"步行{mins}分")
        elif mode == "TRANSIT":
            details = step.get("transitDetails") or {}
            line = details.get("transitLine") or {}
            vehicle = line.get("vehicle") or {}
            vehicle_name = (vehicle.get("name") or {}).get("text") or ""
            line_name = line.get("nameShort") or line.get("name") or vehicle_name or "大眾運輸"

            stops = details.get("stopDetails") or {}
            dep = (stops.get("departureStop") or {}).get("name") or ""
            arr = (stops.get("arrivalStop") or {}).get("name") or ""
            if dep and arr:
                parts.append(f"{line_name}({dep}→{arr})")
            else:
                parts.append(str(line_name))

    return " → ".join(parts) if parts else f"大眾運輸 {total_minutes} 分鐘"


def parse_routes_response(data: dict[str, Any], departure_iso: str) -> CommuteResult | None:
    """Parse Google Routes computeRoutes JSON payload into CommuteResult."""
    routes = data.get("routes") or []
    if not routes:
        return None

    route = routes[0]
    seconds = parse_duration_seconds(route.get("duration", "0s"))
    minutes = math.ceil(seconds / 60)
    distance_meters = int(route.get("distanceMeters") or 0)
    summary = build_transit_summary(route, minutes)
    return CommuteResult(
        duration_minutes=minutes,
        distance_meters=distance_meters,
        summary=summary,
        departure_iso=departure_iso,
        cached=False,
    )


def make_location_key(listing: Listing) -> str:
    """Build a deterministic spatial/address cache key for a listing."""
    if listing.lat is not None and listing.lng is not None:
        return f"geo:{listing.lat:.3f},{listing.lng:.3f}"
    normalized = re.sub(r"\s+", "", listing.full_address)
    return f"addr:{normalized}"


class CommuteEvaluator:
    """Evaluates weekday morning public transit commute time via Google Routes API."""

    def __init__(
        self,
        config: AppConfig,
        storage: Storage | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self._external_client = client

    def _build_origin(
        self,
        origin_address: str,
        origin_lat: float | None = None,
        origin_lng: float | None = None,
    ) -> dict[str, Any]:
        if origin_lat is not None and origin_lng is not None:
            return {"location": {"latLng": {"latitude": origin_lat, "longitude": origin_lng}}}
        cleaned = origin_address.strip()
        if "台灣" not in cleaned and "臺灣" not in cleaned:
            cleaned = f"{cleaned}, 台灣"
        return {"address": cleaned}

    def query_route(
        self,
        origin_address: str,
        origin_lat: float | None = None,
        origin_lng: float | None = None,
        departure_iso: str | None = None,
    ) -> CommuteResult | None:
        """Call Google Maps Routes API for a single origin to the configured destination."""
        api_key = self.config.secrets.google_maps_api_key
        if not api_key:
            raise CommuteError("Missing GOOGLE_MAPS_API_KEY in .env or environment")

        dep_iso = departure_iso or next_weekday_departure_utc(
            hour=self.config.commute.departure_hour,
            minute=self.config.commute.departure_minute,
        )

        payload: dict[str, Any] = {
            "origin": self._build_origin(origin_address, origin_lat, origin_lng),
            "destination": {
                "location": {
                    "latLng": {
                        "latitude": self.config.commute.destination_lat,
                        "longitude": self.config.commute.destination_lng,
                    }
                }
            },
            "travelMode": "TRANSIT",
            "departureTime": dep_iso,
            "languageCode": "zh-TW",
        }
        if self.config.commute.allowed_travel_modes:
            payload["transitPreferences"] = {
                "allowedTravelModes": self.config.commute.allowed_travel_modes
            }

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": _FIELD_MASK,
        }

        client = self._external_client or httpx.Client(timeout=20.0)
        owns_client = self._external_client is None
        try:
            resp = client.post(_ROUTES_API_URL, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise CommuteError(f"Network error calling Google Routes API: {exc}") from exc
        finally:
            if owns_client:
                client.close()

        if resp.status_code == 429 or (
            resp.status_code >= 400 and "RESOURCE_EXHAUSTED" in resp.text
        ):
            raise DailyQuotaExceededError(
                f"Google Routes API quota exhausted (HTTP {resp.status_code}): {resp.text[:200]}"
            )

        if resp.status_code >= 400:
            raise CommuteError(
                f"Google Routes API returned HTTP {resp.status_code}: {resp.text[:300]}"
            )

        return parse_routes_response(resp.json(), departure_iso=dep_iso)

    def evaluate_listing(
        self,
        listing: Listing,
        departure_iso: str,
        stats: RunStats | None = None,
    ) -> CommuteResult | None:
        """Evaluate transit commute for a listing, using straight-line pre-filter and SQLite cache."""
        if listing.lat is not None and listing.lng is not None:
            km = haversine_km(
                listing.lat,
                listing.lng,
                self.config.commute.destination_lat,
                self.config.commute.destination_lng,
            )
            if km > self.config.commute.max_straight_line_km:
                logger.debug(
                    "Listing %s straight-line %.1f km > limit %.1f km",
                    listing.external_id,
                    km,
                    self.config.commute.max_straight_line_km,
                )
                return None

        location_key = make_location_key(listing)
        if self.storage is not None:
            cached = self.storage.get_cached_commute(
                location_key, ttl_days=self.config.commute.cache_ttl_days
            )
            if cached is not None:
                if stats is not None:
                    stats.commute_cache_hits += 1
                return cached

        if stats is not None and stats.quota_reached:
            raise DailyQuotaExceededError("Daily quota already reached in this run")

        if self.storage is not None and self.config.commute.max_daily_api_calls > 0:
            effective_cap = self.config.commute.max_daily_api_calls
            prio_source = self.config.commute.reserve_for_priority_source.strip()
            reserve = self.config.commute.reserve_daily_api_calls
            if (
                prio_source
                and reserve > 0
                and not self.storage.has_successful_run_in_quota_day(prio_source)
            ):
                effective_cap = max(0, effective_cap - reserve)

            used = self.storage.get_daily_api_calls()
            if used >= effective_cap:
                raise DailyQuotaExceededError(
                    f"Daily Google Routes API quota reached ({used}/{effective_cap})"
                )
            self.storage.increment_daily_api_calls(1)

        if stats is not None:
            stats.api_calls += 1

        result = self.query_route(
            origin_address=listing.full_address,
            origin_lat=listing.lat,
            origin_lng=listing.lng,
            departure_iso=departure_iso,
        )
        if result is not None and self.storage is not None:
            self.storage.set_cached_commute(location_key, result)

        return result
