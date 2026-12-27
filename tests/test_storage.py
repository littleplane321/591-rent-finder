from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from src.models import CommuteResult, Listing
from src.storage import TAIPEI_TZ, Storage


def _sample_listing(external_id: str = "999", price: int = 28000) -> Listing:
    return Listing(
        source="591",
        external_id=external_id,
        title="測試兩房",
        price=price,
        layout="2房1廳",
        area_ping=18.5,
        floor="4F/5F",
        city="台北市",
        district="內湖區",
        address="成功路四段",
        lat=None,
        lng=None,
        url=f"https://rent.591.com.tw/{external_id}",
    )


def test_listing_dedup_and_price_drop(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    with Storage(db) as store:
        lst = _sample_listing("12345", price=28000)
        existing = store.get_listing("591", "12345")
        need, is_drop, prev = store.should_notify(existing, lst.price)
        assert (need, is_drop, prev) == (True, False, None)

        store.upsert_listing(lst)
        # Unnotified & non-excluded (e.g. from --dry-run) should not stop incremental crawl
        assert "12345" not in store.known_ids("591")

        store.mark_notified("591", "12345", price=28000)
        assert "12345" in store.known_ids("591")

        # Same price -> do not notify again
        existing = store.get_listing("591", "12345")
        need, is_drop, prev = store.should_notify(existing, 28000)
        assert (need, is_drop, prev) == (False, False, 28000)

        # Price dropped -> notify with drop flag
        need, is_drop, prev = store.should_notify(existing, 26000)
        assert (need, is_drop, prev) == (True, True, 28000)


def test_commute_cache_hit_and_expiry(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    t0 = datetime(2026, 12, 1, 8, 0, tzinfo=TAIPEI_TZ)
    with Storage(db) as store:
        result = CommuteResult(
            duration_minutes=32,
            distance_meters=8500,
            summary="步行4分 → 板南線(忠孝復興→台北車站)",
            departure_iso="2026-12-01T23:00:00Z",
        )
        store.set_cached_commute("addr:台北市中正區", result, now=t0)

        hit = store.get_cached_commute(
            "addr:台北市中正區", ttl_days=30, now=t0 + timedelta(days=10)
        )
        assert hit is not None
        assert hit.cached is True
        assert hit.duration_minutes == 32

        expired = store.get_cached_commute(
            "addr:台北市中正區", ttl_days=30, now=t0 + timedelta(days=31)
        )
        assert expired is None


def test_daily_api_usage_tracks_per_day(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    day1 = datetime(2026, 12, 7, 8, 30, tzinfo=TAIPEI_TZ)
    day2 = datetime(2026, 12, 8, 8, 30, tzinfo=TAIPEI_TZ)
    with Storage(db) as store:
        assert store.get_daily_api_calls(now=day1) == 0
        assert store.increment_daily_api_calls(1, now=day1) == 1
        assert store.increment_daily_api_calls(2, now=day1) == 3
        assert store.get_daily_api_calls(now=day1) == 3
        assert store.get_daily_api_calls(now=day2) == 0
        assert store.increment_daily_api_calls(1, now=day2) == 1


def test_get_notified_listings_by_date(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    day1 = datetime(2026, 12, 8, 8, 30, tzinfo=TAIPEI_TZ)
    day_prev = datetime(2026, 12, 7, 8, 30, tzinfo=TAIPEI_TZ)
    with Storage(db) as store:
        ok_lst = _sample_listing("101", price=27000)
        ok_lst.is_elevator = True
        excl_lst = _sample_listing("102", price=25000)
        old_lst = _sample_listing("103", price=26000)

        store.upsert_listing(
            ok_lst,
            commute=CommuteResult(25, 6000, "板南線", "2026-12-08T23:00:00Z"),
            now=day1,
        )
        store.mark_notified("591", "101", 27000, now=day1)

        store.upsert_listing(excl_lst, excluded_reason="rooftop:頂加", now=day1)

        store.upsert_listing(
            old_lst,
            commute=CommuteResult(30, 7000, "公車", "2026-12-07T23:00:00Z"),
            now=day_prev,
        )
        store.mark_notified("591", "103", 26000, now=day_prev)

        # Price-dropped listing first seen yesterday, re-notified today -> is_new=False
        drop_lst = _sample_listing("104", price=28000)
        store.upsert_listing(
            drop_lst,
            commute=CommuteResult(28, 6500, "捷運", "2026-12-07T23:00:00Z"),
            now=day_prev,
        )
        store.mark_notified("591", "104", 28000, now=day_prev)
        drop_lst.price = 25000
        store.upsert_listing(drop_lst, now=day1)
        store.mark_notified("591", "104", 25000, now=day1)

        found = store.get_notified_listings_by_date("2026-12-08")
        by_id = {item.listing.external_id: item for item in found}
        assert set(by_id.keys()) == {"101", "104"}
        assert by_id["101"].listing.is_elevator is True
        assert by_id["101"].is_new is True
        assert by_id["101"].commute is not None
        assert by_id["101"].commute.duration_minutes == 25
        assert by_id["101"].commute.summary == "板南線"
        assert by_id["104"].is_new is False


def test_storage_migrates_legacy_db_without_is_elevator(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE listings (
            source TEXT NOT NULL,
            external_id TEXT NOT NULL,
            title TEXT NOT NULL,
            price INTEGER NOT NULL,
            layout TEXT NOT NULL DEFAULT '',
            area_ping REAL,
            floor TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL DEFAULT '',
            district TEXT NOT NULL DEFAULT '',
            address TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL,
            cover_image TEXT NOT NULL DEFAULT '',
            commute_minutes INTEGER,
            commute_summary TEXT,
            excluded_reason TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            notified_at TEXT,
            last_notified_price INTEGER,
            PRIMARY KEY (source, external_id)
        );
        """
    )
    conn.close()

    with Storage(db) as store:
        lst = _sample_listing("777", price=25000)
        lst.is_elevator = True
        store.upsert_listing(lst)
        row = store.get_listing("591", "777")
        assert row is not None
        assert row["is_elevator"] == 1


def test_get_notified_listings_by_date_isolates_sources(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    day1 = datetime(2026, 12, 9, 8, 30, tzinfo=TAIPEI_TZ)
    with Storage(db) as store:
        two_room = _sample_listing("201", price=26000)
        suite = _sample_listing("301", price=16000)
        suite.source = "591_suite"
        suite.layout = "獨立套房"

        store.upsert_listing(two_room, now=day1)
        store.mark_notified("591", "201", 26000, now=day1)
        store.upsert_listing(suite, now=day1)
        store.mark_notified("591_suite", "301", 16000, now=day1)

        main_rows = store.get_notified_listings_by_date("2026-12-09", source="591")
        suite_rows = store.get_notified_listings_by_date("2026-12-09", source="591_suite")
        assert [r.listing.external_id for r in main_rows] == ["201"]
        assert [r.listing.external_id for r in suite_rows] == ["301"]


def test_pacific_quota_day_boundary_and_priority_run_tracking(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "pt.db"
    # Pre-create legacy runs table without 'source' column to test migration
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL,
            scraped_count INTEGER NOT NULL DEFAULT 0,
            matched_count INTEGER NOT NULL DEFAULT 0,
            notified_count INTEGER NOT NULL DEFAULT 0,
            error_message TEXT
        );
        """
    )
    conn.close()

    before_reset = datetime(2026, 12, 10, 15, 59, tzinfo=TAIPEI_TZ)  # 2026-12-09 23:59 PT
    after_reset = datetime(2026, 12, 10, 16, 1, tzinfo=TAIPEI_TZ)   # 2026-12-10 00:01 PT

    with Storage(db) as store:
        assert store.increment_daily_api_calls(5, now=before_reset) == 5
        assert store.get_daily_api_calls(now=after_reset) == 0

        assert store.has_successful_run_in_quota_day("591", now=before_reset) is False
        store.record_run(
            started_at=before_reset.isoformat(timespec="seconds"),
            finished_at=before_reset.isoformat(timespec="seconds"),
            status="success",
            source="591",
        )
        assert store.has_successful_run_in_quota_day("591", now=before_reset) is True
        assert store.has_successful_run_in_quota_day("591", now=after_reset) is False


def test_get_all_active_listings_and_delete_listings(tmp_path: Path) -> None:
    db = tmp_path / "active.db"
    day_old = datetime(2026, 12, 10, 8, 30, tzinfo=TAIPEI_TZ)
    day_new = datetime(2026, 12, 14, 8, 30, tzinfo=TAIPEI_TZ)

    with Storage(db) as store:
        old_item = _sample_listing("10", price=25000)
        new_item = _sample_listing("11", price=26000)
        excl_item = _sample_listing("12", price=24000)
        unnotified_item = _sample_listing("13", price=27000)

        store.upsert_listing(old_item, now=day_old)
        store.mark_notified("591", "10", 25000, now=day_old)

        store.upsert_listing(new_item, now=day_new)
        store.mark_notified("591", "11", 26000, now=day_new)

        store.upsert_listing(excl_item, excluded_reason="rooftop:頂加", now=day_new)
        store.upsert_listing(unnotified_item, now=day_new)

        active = store.get_all_active_listings("591", today_prefix="2026-12-14")
        by_id = {item.listing.external_id: item for item in active}
        assert set(by_id.keys()) == {"10", "11"}
        assert by_id["10"].is_new is False
        assert by_id["11"].is_new is True

        deleted = store.delete_listings("591", ["10"])
        assert deleted == 1
        remaining = store.get_all_active_listings("591", today_prefix="2026-12-14")
        assert [item.listing.external_id for item in remaining] == ["11"]


def test_storage_migrates_lat_lng_and_updates_coords(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "legacy_coords.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE listings (
            source TEXT NOT NULL,
            external_id TEXT NOT NULL,
            title TEXT NOT NULL,
            price INTEGER NOT NULL,
            layout TEXT NOT NULL DEFAULT '',
            area_ping REAL,
            floor TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL DEFAULT '',
            district TEXT NOT NULL DEFAULT '',
            address TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL,
            cover_image TEXT NOT NULL DEFAULT '',
            is_elevator INTEGER NOT NULL DEFAULT 0,
            commute_minutes INTEGER,
            commute_summary TEXT,
            excluded_reason TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            notified_at TEXT,
            last_notified_price INTEGER,
            PRIMARY KEY (source, external_id)
        );
        """
    )
    conn.close()

    day1 = datetime(2026, 12, 16, 9, 0, tzinfo=TAIPEI_TZ)
    with Storage(db) as store:
        cols = {
            row["name"]
            for row in store.conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        assert {"lat", "lng"} <= cols

        lst = _sample_listing("701", price=26000)
        store.upsert_listing(lst, now=day1)
        store.mark_notified("591", "701", 26000, now=day1)

        updated = store.update_listing_coords("591", {"701": (25.056176, 121.603593)})
        assert updated == 1

        # Re-upserting without lat/lng must preserve existing coordinates via COALESCE
        lst_without_coords = _sample_listing("701", price=25500)
        store.upsert_listing(lst_without_coords, now=day1)

        active = store.get_all_active_listings("591")
        assert len(active) == 1
        assert active[0].listing.lat == 25.056176
        assert active[0].listing.lng == 121.603593
