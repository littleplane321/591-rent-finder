from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from src.commute import (
    TAIPEI_TZ,
    CommuteEvaluator,
    DailyQuotaExceededError,
    make_location_key,
    next_weekday_departure_utc,
    parse_routes_response,
)
from src.config import AppConfig, CommuteConfig, SecretsConfig
from src.models import CommuteResult, Listing, RunStats
from src.storage import Storage


def test_next_weekday_departure_before_0700_same_day() -> None:
    # Monday 2026-12-07 06:15 +08:00 -> Monday 2026-12-07 07:00 +08:00 -> 2026-12-06T23:00:00Z
    now = datetime(2026, 12, 7, 6, 15, tzinfo=TAIPEI_TZ)
    assert next_weekday_departure_utc(7, 0, now=now) == "2026-12-06T23:00:00Z"


def test_next_weekday_departure_after_0700_moves_to_next_day() -> None:
    # Monday 2026-12-07 23:10 +08:00 -> Tuesday 2026-12-08 07:00 +08:00 -> 2026-12-07T23:00:00Z
    now = datetime(2026, 12, 7, 23, 10, tzinfo=TAIPEI_TZ)
    assert next_weekday_departure_utc(7, 0, now=now) == "2026-12-07T23:00:00Z"


def test_next_weekday_departure_friday_afternoon_skips_weekend() -> None:
    # Friday 2026-12-11 15:00 +08:00 -> Monday 2026-12-14 07:00 +08:00 -> 2026-12-13T23:00:00Z
    now = datetime(2026, 12, 11, 15, 0, tzinfo=TAIPEI_TZ)
    assert next_weekday_departure_utc(7, 0, now=now) == "2026-12-13T23:00:00Z"


def test_next_weekday_departure_saturday_skips_to_monday() -> None:
    # Saturday 2026-12-12 10:00 +08:00 -> Monday 2026-12-14 07:00 +08:00 -> 2026-12-13T23:00:00Z
    now = datetime(2026, 12, 12, 10, 0, tzinfo=TAIPEI_TZ)
    assert next_weekday_departure_utc(7, 0, now=now) == "2026-12-13T23:00:00Z"


def test_parse_routes_response_builds_summary() -> None:
    payload = {
        "routes": [
            {
                "duration": "2040s",
                "distanceMeters": 9800,
                "legs": [
                    {
                        "steps": [
                            {"travelMode": "WALK", "staticDuration": "300s"},
                            {
                                "travelMode": "TRANSIT",
                                "transitDetails": {
                                    "stopDetails": {
                                        "departureStop": {"name": "忠孝復興"},
                                        "arrivalStop": {"name": "台北車站"},
                                    },
                                    "transitLine": {"nameShort": "板南線"},
                                },
                            },
                            {"travelMode": "WALK", "staticDuration": "180s"},
                        ]
                    }
                ],
            }
        ]
    }
    res = parse_routes_response(payload, departure_iso="2026-12-07T23:00:00Z")
    assert res is not None
    assert res.duration_minutes == 34
    assert res.distance_meters == 9800
    assert res.summary == "步行5分 → 板南線(忠孝復興→台北車站) → 步行3分"


def test_parse_routes_response_empty_returns_none() -> None:
    assert parse_routes_response({"routes": []}, "2026-12-07T23:00:00Z") is None


def test_make_location_key_prefers_geo_then_address() -> None:
    geo_listing = Listing(
        source="591",
        external_id="1",
        title="t",
        price=25000,
        layout="2房",
        area_ping=20.0,
        floor="3F",
        city="台北市",
        district="中正區",
        address="忠孝西路一段",
        lat=25.04781,
        lng=121.51708,
        url="https://rent.591.com.tw/1",
    )
    assert make_location_key(geo_listing) == "geo:25.048,121.517"

    addr_listing = Listing(
        source="591",
        external_id="2",
        title="t",
        price=25000,
        layout="2房",
        area_ping=20.0,
        floor="3F",
        city="台北市",
        district="中正區",
        address="忠孝西路 一段",
        lat=None,
        lng=None,
        url="https://rent.591.com.tw/2",
    )
    assert make_location_key(addr_listing) == "addr:台北市中正區忠孝西路一段"


def test_quota_guard_blocks_uncached_but_allows_cache_hit(tmp_path: Path) -> None:
    cfg = AppConfig(
        base_dir=tmp_path,
        db_path=tmp_path / "rentals.db",
        log_dir=tmp_path / "logs",
        commute=CommuteConfig(max_daily_api_calls=2),
        secrets=SecretsConfig(google_maps_api_key="TEMP_KEY"),
    )

    called_urls: list[str] = []

    def _fail_transport(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        raise AssertionError("HTTP transport should not be called when quota is exceeded")

    mock_client = httpx.Client(transport=httpx.MockTransport(_fail_transport))
    try:
        with Storage(cfg.db_path) as store:
            store.increment_daily_api_calls(2)
            cached_listing = Listing(
                source="591",
                external_id="cached-1",
                title="cached",
                price=25000,
                layout="2房",
                area_ping=18.0,
                floor="3F",
                city="台北市",
                district="中正區",
                address="館前路",
                lat=None,
                lng=None,
                url="https://rent.591.com.tw/1",
            )
            store.set_cached_commute(
                make_location_key(cached_listing),
                CommuteResult(15, 2000, "步行5分 → 公車", "2026-12-07T23:00:00Z"),
            )

            evaluator = CommuteEvaluator(cfg, storage=store, client=mock_client)
            stats = RunStats()

            # Cache hit still succeeds even at daily quota limit
            hit = evaluator.evaluate_listing(
                cached_listing, "2026-12-07T23:00:00Z", stats=stats
            )
            assert hit is not None
            assert hit.duration_minutes == 15
            assert stats.commute_cache_hits == 1
            assert stats.api_calls == 0

            # Cache miss raises DailyQuotaExceededError without HTTP call
            uncached_listing = Listing(
                source="591",
                external_id="uncached-2",
                title="uncached",
                price=25000,
                layout="2房",
                area_ping=18.0,
                floor="3F",
                city="台北市",
                district="信義區",
                address="松仁路",
                lat=None,
                lng=None,
                url="https://rent.591.com.tw/2",
            )
            with pytest.raises(DailyQuotaExceededError):
                evaluator.evaluate_listing(
                    uncached_listing, "2026-12-07T23:00:00Z", stats=stats
                )
            assert called_urls == []
    finally:
        mock_client.close()


def test_http_429_raises_daily_quota_exceeded_error(tmp_path: Path) -> None:
    cfg = AppConfig(
        base_dir=tmp_path,
        db_path=tmp_path / "rentals.db",
        log_dir=tmp_path / "logs",
        secrets=SecretsConfig(google_maps_api_key="TEMP_KEY"),
    )

    def _429_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}},
        )

    client = httpx.Client(transport=httpx.MockTransport(_429_transport))
    try:
        evaluator = CommuteEvaluator(cfg, client=client)
        with pytest.raises(DailyQuotaExceededError):
            evaluator.query_route("台北市中正區", departure_iso="2026-12-10T23:00:00Z")
    finally:
        client.close()


def test_priority_reserve_enforced_until_two_room_succeeds(tmp_path: Path) -> None:
    cfg = AppConfig(
        base_dir=tmp_path,
        db_path=tmp_path / "rentals.db",
        log_dir=tmp_path / "logs",
        commute=CommuteConfig(
            max_daily_api_calls=10,
            reserve_for_priority_source="591",
            reserve_daily_api_calls=4,
        ),
        secrets=SecretsConfig(google_maps_api_key="TEMP_KEY"),
    )

    def _ok_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"routes": [{"duration": "1200s", "distanceMeters": 5000, "legs": []}]},
        )

    client = httpx.Client(transport=httpx.MockTransport(_ok_transport))
    try:
        with Storage(cfg.db_path) as store:
            store.increment_daily_api_calls(6)  # effective cap before 2-room runs = 10 - 4 = 6
            evaluator = CommuteEvaluator(cfg, storage=store, client=client)
            lst = Listing(
                source="591_suite",
                external_id="99",
                title="suite",
                price=15000,
                layout="獨立套房",
                area_ping=8.0,
                floor="3F",
                city="新北市",
                district="中和區",
                address="景平路",
                lat=None,
                lng=None,
                url="https://rent.591.com.tw/99",
            )
            with pytest.raises(DailyQuotaExceededError):
                evaluator.evaluate_listing(lst, "2026-12-10T23:00:00Z")

            # Once 2-room ('591') succeeds in the same quota day, suite can use calls 7..10
            now_iso = datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")
            store.record_run(
                started_at=now_iso,
                finished_at=now_iso,
                status="success",
                source="591",
            )
            res = evaluator.evaluate_listing(lst, "2026-12-10T23:00:00Z")
            assert res is not None
            assert res.duration_minutes == 20
            assert store.get_daily_api_calls() == 7
    finally:
        client.close()
