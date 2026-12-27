from __future__ import annotations

import logging
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup, Tag

from src.config import AppConfig, RegionConfig
from src.models import Listing
from src.scrapers.base import BaseScraper, ScraperError

logger = logging.getLogger(__name__)

_BASE_LIST_URL = "https://rent.591.com.tw/list"
_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}
_BLOCKED_MARKERS = ("Just a moment", "cf-browser-verification", "Attention Required!")


def _parse_int(text: str) -> int | None:
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits else None


def _parse_area(text: str) -> float | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*坪", text)
    return float(match.group(1)) if match else None


def _parse_place_row(row: Tag) -> tuple[str, str, str]:
    """Parse i.house-place row into (district, address, community)."""
    community = ""
    loc_text = ""

    for span in row.find_all("span", recursive=False):
        link = span.find("a")
        text = span.get_text(" ", strip=True)
        if not text:
            continue
        if link is not None:
            if not community:
                community = text
        elif "-" in text or not loc_text:
            loc_text = text

    if not loc_text:
        loc_text = row.get_text(" ", strip=True)

    if "-" in loc_text:
        raw_district, address = (seg.strip() for seg in loc_text.split("-", 1))
    else:
        raw_district, address = "", loc_text.strip()

    if " " in raw_district:
        dist_match = re.search(r"([^\s]+區)$", raw_district)
        if dist_match:
            prefix = raw_district[: dist_match.start()].strip()
            if prefix and not community:
                community = prefix
            raw_district = dist_match.group(1)

    return raw_district, address, community


def _extract_card_details(item: Tag) -> tuple[str, float | None, str, str, str, str, str]:
    """Extract (layout, area_ping, floor, district, address, community, posted_at) from a .item card."""
    layout = ""
    area_ping: float | None = None
    floor = ""
    district = ""
    address = ""
    community = ""
    posted_at = ""

    for row in item.select(".item-info-txt"):
        classes = row.get("class") or []
        if "role-name" in classes:
            for span in row.select("span"):
                txt = span.get_text(" ", strip=True)
                if "更新" in txt:
                    posted_at = txt
            continue

        if row.select_one("i.house-home"):
            parts = [el.get_text(" ", strip=True) for el in row.select("span")]
            for part in parts:
                if not part:
                    continue
                if "坪" in part and area_ping is None:
                    area_ping = _parse_area(part)
                elif any(tok in part for tok in ("房", "廳", "套房", "雅房")) and not layout:
                    layout = part
                elif any(tok in part for tok in ("F", "樓", "頂樓", "地下", "B1")) and not floor:
                    floor = part
            continue

        if row.select_one("i.house-place"):
            district, address, community = _parse_place_row(row)
            continue

    return layout, area_ping, floor, district, address, community, posted_at


def parse_591_list_html(
    html: str, city_name: str, source_name: str = "591"
) -> list[tuple[Listing, bool]]:
    """Parse 591 SSR list HTML into (Listing, is_pinned) tuples."""
    for marker in _BLOCKED_MARKERS:
        if marker in html:
            raise ScraperError(f"591 returned anti-bot challenge page ({marker})")

    soup = BeautifulSoup(html, "html.parser")
    results: list[tuple[Listing, bool]] = []

    for item in soup.select(".item"):
        title_link = item.select_one(".item-info-title a.link")
        if title_link is None:
            continue

        href = (title_link.get("href") or "").strip()
        external_id = (item.get("data-id") or "").strip()
        if not external_id and href:
            id_match = re.search(r"/(\d+)", href)
            if id_match:
                external_id = id_match.group(1)
        if not external_id:
            continue

        url = href or f"https://rent.591.com.tw/{external_id}"
        title = (title_link.get("title") or title_link.get_text(" ", strip=True)).strip()

        price_el = item.select_one(".item-info-price strong")
        price = _parse_int(price_el.get_text(strip=True)) if price_el else None
        if price is None:
            continue

        tags = [
            tag.get_text(" ", strip=True)
            for tag in item.select(".item-info-tag .tag")
            if tag.get_text(" ", strip=True)
        ]
        is_pinned = any("置頂" in el.get_text(strip=True) for el in item.select(".tag-item"))

        img_el = item.select_one(".item-img img.common-img")
        cover_image = ""
        if img_el:
            cover_image = (img_el.get("src") or img_el.get("data-src") or "").strip()

        layout, area_ping, floor, district, address, community, posted_at = _extract_card_details(item)
        if community:
            comm_tag = f"社區:{community}"
            if comm_tag not in tags:
                tags = [comm_tag, *tags]

        listing = Listing(
            source=source_name,
            external_id=external_id,
            title=title,
            price=price,
            layout=layout,
            area_ping=area_ping,
            floor=floor,
            city=city_name,
            district=district,
            address=address,
            lat=None,
            lng=None,
            url=url,
            cover_image=cover_image,
            tags=tags,
            posted_at=posted_at,
        )
        results.append((listing, is_pinned))

    return results


class House591Scraper(BaseScraper):
    """Scraper for rent.591.com.tw SSR listing pages sorted by newest."""

    source_name = "591"

    def __init__(
        self,
        config: AppConfig,
        max_pages_override: int | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.config = config
        self.source_name = config.search.source_name
        self.max_pages = max_pages_override or config.search.max_pages_per_region
        self._external_client = client

    def _build_page_url(
        self,
        region: RegionConfig,
        page: int,
        kind: int | None = None,
        shape: int | None = None,
    ) -> str:
        effective_kind = kind if kind is not None else self.config.search.kind
        params: dict[str, str | int] = {
            "region": region.region_id,
            "kind": effective_kind,
            "price": f"{self.config.search.min_price}_{self.config.search.max_price}",
            "sort": "posttime_desc",
            "page": page,
        }
        if effective_kind == 1:
            params["layout"] = self.config.search.layout
        if self.config.filters.exclude_rooftop:
            params["other"] = "not_cover"
        if region.sections:
            params["section"] = ",".join(str(s) for s in region.sections)
        if shape is not None:
            params["shape"] = shape
        return f"{_BASE_LIST_URL}?{urlencode(params)}"

    def _sleep_between_requests(self) -> None:
        low, high = self.config.search.request_delay_sec
        if high > 0:
            time.sleep(random.uniform(low, high))

    def fetch_listings(self, known_ids: set[str] | None = None) -> list[Listing]:
        known = known_ids or set()
        seen_in_run: set[str] = set()
        collected: list[Listing] = []

        client = self._external_client or httpx.Client(
            headers=_DEFAULT_HEADERS,
            follow_redirects=True,
            timeout=20.0,
        )
        owns_client = self._external_client is None

        passes: list[tuple[int | None, bool]] = (
            [(2, True), (None, False)]
            if self.config.notification.prefer_elevator
            else [(None, False)]
        )

        kinds = self.config.search.effective_kinds

        try:
            req_count = 0
            for region in self.config.regions:
                for shape_val, is_elev in passes:
                    for kind_val in kinds:
                        for page in range(1, self.max_pages + 1):
                            if req_count > 0:
                                self._sleep_between_requests()
                            req_count += 1

                            url = self._build_page_url(
                                region, page, kind=kind_val, shape=shape_val
                            )
                            logger.info(
                                "Fetching %s %s page %d (kind=%s, shape=%s): %s",
                                self.source_name,
                                region.name,
                                page,
                                kind_val,
                                shape_val,
                                url,
                            )
                            try:
                                resp = client.get(url)
                            except httpx.HTTPError as exc:
                                raise ScraperError(
                                    f"Network error fetching 591 ({region.name} k{kind_val} p{page}): {exc}"
                                ) from exc

                            if resp.status_code >= 400:
                                raise ScraperError(
                                    f"591 returned HTTP {resp.status_code} for {region.name} kind {kind_val} page {page}"
                                )

                            parsed = parse_591_list_html(
                                resp.text,
                                city_name=region.name,
                                source_name=self.source_name,
                            )
                            if not parsed:
                                if page == 1:
                                    logger.warning(
                                        "591 returned 0 cards on page 1 for %s (kind=%s, shape=%s)",
                                        region.name,
                                        kind_val,
                                        shape_val,
                                    )
                                break

                            non_pinned_ids: list[str] = []
                            for listing, is_pinned in parsed:
                                if not is_pinned:
                                    non_pinned_ids.append(listing.external_id)
                                if listing.external_id in seen_in_run:
                                    continue
                                listing.is_elevator = is_elev
                                seen_in_run.add(listing.external_id)
                                collected.append(listing)

                            if known and non_pinned_ids and all(pid in known for pid in non_pinned_ids):
                                logger.info(
                                    "All %d non-pinned listings on %s page %d (kind=%s, shape=%s) are already known; stopping early.",
                                    len(non_pinned_ids),
                                    region.name,
                                    page,
                                    kind_val,
                                    shape_val,
                                )
                                break
        finally:
            if owns_client:
                client.close()

        return collected


def check_delisted_ids(
    external_ids: list[str],
    client: httpx.Client | None = None,
    max_workers: int = 6,
    delay_sec: float = 0.05,
) -> list[str]:
    """Return subset of external_ids that respond HTTP 404/410 on 591 (fail-safe on errors)."""
    if not external_ids:
        return []

    owns_client = client is None
    http = client or httpx.Client(
        headers=_DEFAULT_HEADERS,
        follow_redirects=False,
        timeout=15.0,
        limits=httpx.Limits(
            max_connections=max_workers + 2,
            max_keepalive_connections=max_workers + 2,
        ),
    )
    lock = threading.Lock()
    stop_event = threading.Event()
    consecutive_errors = 0

    def _probe(eid: str) -> str | None:
        nonlocal consecutive_errors
        if stop_event.is_set():
            return None
        if delay_sec > 0:
            time.sleep(delay_sec)
        try:
            resp = http.head(f"https://rent.591.com.tw/{eid}")
        except httpx.HTTPError as exc:
            with lock:
                consecutive_errors += 1
                if consecutive_errors >= 5 and not stop_event.is_set():
                    stop_event.set()
                    logger.warning("Aborting delist check after 5 consecutive HTTP errors: %s", exc)
            return None

        if resp.status_code in (404, 410):
            with lock:
                consecutive_errors = 0
            return eid
        if resp.status_code < 400:
            with lock:
                consecutive_errors = 0
            return None

        with lock:
            consecutive_errors += 1
            if consecutive_errors >= 5 and not stop_event.is_set():
                stop_event.set()
                logger.warning(
                    "Aborting delist check after 5 consecutive unexpected status codes (last=%s)",
                    resp.status_code,
                )
        return None

    delisted: list[str] = []
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for result in pool.map(_probe, external_ids):
                if result is not None:
                    delisted.append(result)
    finally:
        if owns_client:
            http.close()

    logger.info(
        "Delist check completed: checked=%d delisted=%d aborted=%s",
        len(external_ids),
        len(delisted),
        stop_event.is_set(),
    )
    return delisted


_HOUSE_COORD_NEAR_DIST_RE = re.compile(
    r'"(2[1-6]\.\d{4,})"\s*,\s*"(11[89]\.\d{4,}|12[0-2]\.\d{4,})"\s*,\s*"距房屋'
)
_HOUSE_COORD_FALLBACK_RE = re.compile(
    r'"(2[1-6]\.\d{4,})"\s*,\s*"(11[89]\.\d{4,}|12[0-2]\.\d{4,})"'
)


def parse_591_detail_coords(html: str) -> tuple[float, float] | None:
    """Extract (lat, lng) coordinates from a 591 detail page HTML."""
    match = _HOUSE_COORD_NEAR_DIST_RE.search(html) or _HOUSE_COORD_FALLBACK_RE.search(html)
    if match is None:
        return None
    lat = float(match.group(1))
    lng = float(match.group(2))
    if 21.5 <= lat <= 26.5 and 118.0 <= lng <= 122.5:
        return lat, lng
    return None


def fetch_listing_coords(
    external_ids: list[str],
    client: httpx.Client | None = None,
    max_workers: int = 8,
    delay_sec: float = 0.05,
) -> dict[str, tuple[float, float]]:
    """Fetch (lat, lng) from 591 detail pages concurrently (fail-safe on errors)."""
    unique_ids = list(dict.fromkeys(str(eid) for eid in external_ids if eid))
    if not unique_ids:
        return {}

    owns_client = client is None
    http = client or httpx.Client(
        headers=_DEFAULT_HEADERS,
        follow_redirects=True,
        timeout=15.0,
        limits=httpx.Limits(
            max_connections=max_workers + 2,
            max_keepalive_connections=max_workers + 2,
        ),
    )
    lock = threading.Lock()
    stop_event = threading.Event()
    consecutive_errors = 0

    def _fetch(eid: str) -> tuple[str, tuple[float, float]] | None:
        nonlocal consecutive_errors
        if stop_event.is_set():
            return None
        if delay_sec > 0:
            time.sleep(delay_sec)
        try:
            resp = http.get(f"https://rent.591.com.tw/{eid}")
        except httpx.HTTPError as exc:
            with lock:
                consecutive_errors += 1
                if consecutive_errors >= 5 and not stop_event.is_set():
                    stop_event.set()
                    logger.warning("Aborting coord fetch after 5 consecutive HTTP errors: %s", exc)
            return None

        if resp.status_code in (404, 410):
            with lock:
                consecutive_errors = 0
            return None
        if resp.status_code == 200:
            with lock:
                consecutive_errors = 0
            coords = parse_591_detail_coords(resp.text)
            return (eid, coords) if coords is not None else None

        with lock:
            consecutive_errors += 1
            if consecutive_errors >= 5 and not stop_event.is_set():
                stop_event.set()
                logger.warning(
                    "Aborting coord fetch after 5 consecutive unexpected status codes (last=%s)",
                    resp.status_code,
                )
        return None

    coords_by_id: dict[str, tuple[float, float]] = {}
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for item in pool.map(_fetch, unique_ids):
                if item is not None:
                    eid, coords = item
                    coords_by_id[eid] = coords
    finally:
        if owns_client:
            http.close()

    logger.info(
        "Fetched coords: requested=%d found=%d aborted=%s",
        len(unique_ids),
        len(coords_by_id),
        stop_event.is_set(),
    )
    return coords_by_id
