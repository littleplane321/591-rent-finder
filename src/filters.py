from __future__ import annotations

import math
import re

from src.config import AppConfig
from src.models import Listing

_ROOFTOP_KEYWORDS = ("頂加", "頂樓加蓋", "加蓋")
_OTHER_ROOM_PATTERN = re.compile(r"(?:^|[^\d])([13-9]|\d{2,})\s*房")
_MULTI_ROOM_FOR_ONE_PATTERN = re.compile(r"(?:^|[^\d])([2-9]|\d{2,})\s*房")


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance between two coordinates in kilometers."""
    radius_km = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return 2 * radius_km * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _matches_expected_layout(
    layout_str: str, expected_rooms: int, allow_suite: bool = False
) -> bool:
    text = layout_str.strip()
    if not text:
        return True
    if "雅房" in text:
        return False
    if expected_rooms == 1:
        if _MULTI_ROOM_FOR_ONE_PATTERN.search(text):
            return False
        if allow_suite and "套房" in text:
            return True
        return bool(re.search(r"1\s*房", text))
    if expected_rooms == 2:
        if "套房" in text:
            return False
        if _OTHER_ROOM_PATTERN.search(text):
            return False
        return bool(re.search(r"2\s*房", text))
    return bool(re.search(rf"{expected_rooms}\s*房", text))


def _normalize_city(city: str) -> str:
    return city.replace("臺", "台").strip()


def _extract_district(raw: str) -> str:
    cleaned = raw.strip()
    if " " in cleaned:
        match = re.search(r"([^\s]+區)$", cleaned)
        if match:
            return match.group(1)
        return cleaned.split()[-1]
    return cleaned


def check_listing_exclusion(listing: Listing, config: AppConfig) -> tuple[bool, str | None]:
    """Return (True, reason) if the listing fails hard criteria, else (False, None)."""
    if listing.price < config.search.min_price or listing.price > config.search.max_price:
        return True, f"price_out_of_range:{listing.price}"

    allow_suite = any(k in (2, 3) for k in config.search.effective_kinds)
    if not _matches_expected_layout(
        listing.layout, config.search.layout, allow_suite=allow_suite
    ):
        return True, f"layout_mismatch:{listing.layout}"

    haystack = " ".join([listing.title, listing.floor, listing.address, *listing.tags]).lower()

    if config.filters.exclude_rooftop:
        for kw in _ROOFTOP_KEYWORDS:
            if kw.lower() in haystack:
                return True, f"rooftop:{kw}"

    for kw in config.filters.exclude_keywords:
        cleaned = kw.strip()
        if cleaned and cleaned.lower() in haystack:
            return True, f"keyword:{cleaned}"

    city_norm = _normalize_city(listing.city)
    matching_regions = [
        region for region in config.regions if _normalize_city(region.name) == city_norm
    ]
    if matching_regions and all(region.allowed_districts for region in matching_regions):
        allowed_union: set[str] = set()
        for region in matching_regions:
            allowed_union.update(region.allowed_districts)
        district_norm = _extract_district(listing.district)
        if district_norm and district_norm not in allowed_union:
            return True, f"district_excluded:{district_norm}"

    return False, None
