from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class Listing:
    """Normalized rental listing returned by any scraper."""

    source: str
    external_id: str
    title: str
    price: int
    layout: str
    area_ping: float | None
    floor: str
    city: str
    district: str
    address: str
    lat: float | None
    lng: float | None
    url: str
    cover_image: str = ""
    tags: list[str] = field(default_factory=list)
    posted_at: str = ""
    is_elevator: bool = False

    @property
    def full_address(self) -> str:
        parts = [self.city.strip(), self.district.strip(), self.address.strip()]
        seen: list[str] = []
        for part in parts:
            if not part:
                continue
            if seen and part.startswith(seen[-1]):
                seen[-1] = part
            elif not any(part in existing for existing in seen):
                seen.append(part)
        return "".join(seen)


@dataclass(slots=True)
class CommuteResult:
    """Public transit commute evaluation to the configured destination."""

    duration_minutes: int
    distance_meters: int
    summary: str
    departure_iso: str
    cached: bool = False


@dataclass(slots=True)
class EvaluatedListing:
    """Listing paired with its commute evaluation and price-change metadata."""

    listing: Listing
    commute: CommuteResult | None = None
    is_price_drop: bool = False
    previous_price: int | None = None
    is_new: bool = False


@dataclass(slots=True)
class RunStats:
    """Summary counters for a single pipeline execution."""

    scraped_count: int = 0
    filtered_out_count: int = 0
    commute_checked_count: int = 0
    commute_cache_hits: int = 0
    api_calls: int = 0
    matched_count: int = 0
    notified_count: int = 0
    departure_iso: str = ""
    commute_skipped: bool = False
    quota_reached: bool = False
    new_count: int = 0
    removed_count: int = 0
    active_total_count: int = 0
