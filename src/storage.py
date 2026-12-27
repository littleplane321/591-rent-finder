from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.models import CommuteResult, EvaluatedListing, Listing

TAIPEI_TZ = timezone(timedelta(hours=8))
PACIFIC_TZ = timezone(timedelta(hours=-8))


def _now_iso(now: datetime | None = None) -> str:
    dt = now or datetime.now(TAIPEI_TZ)
    return dt.isoformat(timespec="seconds")


def _quota_day_str(now: datetime | None = None) -> str:
    """Return quota day key in US Pacific Time (UTC-8), matching Google Cloud daily reset."""
    dt = now or datetime.now(TAIPEI_TZ)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TAIPEI_TZ)
    dt_pt = dt.astimezone(PACIFIC_TZ)
    return f"pt:{dt_pt.strftime('%Y-%m-%d')}"


class Storage:
    """SQLite persistence for seen listings, commute cache, and run logs."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS listings (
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
                lat REAL,
                lng REAL,
                commute_minutes INTEGER,
                commute_summary TEXT,
                excluded_reason TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                notified_at TEXT,
                last_notified_price INTEGER,
                PRIMARY KEY (source, external_id)
            );

            CREATE TABLE IF NOT EXISTS commute_cache (
                location_key TEXT PRIMARY KEY,
                duration_minutes INTEGER NOT NULL,
                distance_meters INTEGER NOT NULL,
                summary TEXT NOT NULL,
                departure_iso TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL DEFAULT '',
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                scraped_count INTEGER NOT NULL DEFAULT 0,
                matched_count INTEGER NOT NULL DEFAULT 0,
                notified_count INTEGER NOT NULL DEFAULT 0,
                error_message TEXT
            );

            CREATE TABLE IF NOT EXISTS api_usage (
                usage_date TEXT PRIMARY KEY,
                call_count INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        self.conn.commit()
        cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        if "is_elevator" not in cols:
            self.conn.execute(
                "ALTER TABLE listings ADD COLUMN is_elevator INTEGER NOT NULL DEFAULT 0"
            )
            self.conn.commit()
        if "lat" not in cols:
            self.conn.execute("ALTER TABLE listings ADD COLUMN lat REAL")
            self.conn.commit()
        if "lng" not in cols:
            self.conn.execute("ALTER TABLE listings ADD COLUMN lng REAL")
            self.conn.commit()
        run_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(runs)").fetchall()
        }
        if "source" not in run_cols:
            self.conn.execute(
                "ALTER TABLE runs ADD COLUMN source TEXT NOT NULL DEFAULT ''"
            )
            self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Storage:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def known_ids(self, source: str) -> set[str]:
        rows = self.conn.execute(
            """
            SELECT external_id FROM listings
            WHERE source = ? AND (notified_at IS NOT NULL OR excluded_reason IS NOT NULL)
            """,
            (source,),
        ).fetchall()
        return {str(row["external_id"]) for row in rows}

    def get_listing(self, source: str, external_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM listings WHERE source = ? AND external_id = ?",
            (source, external_id),
        ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def should_notify(
        existing_row: dict[str, Any] | None, current_price: int
    ) -> tuple[bool, bool, int | None]:
        """Return (need_notify, is_price_drop, previous_notified_price)."""
        if existing_row is None or existing_row.get("notified_at") is None:
            return True, False, None
        prev_price = existing_row.get("last_notified_price")
        if prev_price is not None and current_price < int(prev_price):
            return True, True, int(prev_price)
        return False, False, int(prev_price) if prev_price is not None else None

    def upsert_listing(
        self,
        listing: Listing,
        commute: CommuteResult | None = None,
        excluded_reason: str | None = None,
        now: datetime | None = None,
    ) -> None:
        ts = _now_iso(now)
        commute_minutes = commute.duration_minutes if commute is not None else None
        commute_summary = commute.summary if commute is not None else None
        self.conn.execute(
            """
            INSERT INTO listings (
                source, external_id, title, price, layout, area_ping, floor,
                city, district, address, url, cover_image, is_elevator,
                lat, lng,
                commute_minutes, commute_summary, excluded_reason,
                first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, external_id) DO UPDATE SET
                title = excluded.title,
                price = excluded.price,
                layout = excluded.layout,
                area_ping = excluded.area_ping,
                floor = excluded.floor,
                city = excluded.city,
                district = excluded.district,
                address = excluded.address,
                url = excluded.url,
                cover_image = excluded.cover_image,
                is_elevator = excluded.is_elevator,
                lat = COALESCE(excluded.lat, listings.lat),
                lng = COALESCE(excluded.lng, listings.lng),
                commute_minutes = COALESCE(excluded.commute_minutes, listings.commute_minutes),
                commute_summary = COALESCE(excluded.commute_summary, listings.commute_summary),
                excluded_reason = excluded.excluded_reason,
                last_seen_at = excluded.last_seen_at
            """,
            (
                listing.source,
                listing.external_id,
                listing.title,
                listing.price,
                listing.layout,
                listing.area_ping,
                listing.floor,
                listing.city,
                listing.district,
                listing.address,
                listing.url,
                listing.cover_image,
                int(listing.is_elevator),
                listing.lat,
                listing.lng,
                commute_minutes,
                commute_summary,
                excluded_reason,
                ts,
                ts,
            ),
        )
        self.conn.commit()
        cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        if "is_elevator" not in cols:
            self.conn.execute(
                "ALTER TABLE listings ADD COLUMN is_elevator INTEGER NOT NULL DEFAULT 0"
            )
            self.conn.commit()
        if "lat" not in cols:
            self.conn.execute("ALTER TABLE listings ADD COLUMN lat REAL")
            self.conn.commit()
        if "lng" not in cols:
            self.conn.execute("ALTER TABLE listings ADD COLUMN lng REAL")
            self.conn.commit()

    def mark_notified(
        self,
        source: str,
        external_id: str,
        price: int,
        now: datetime | None = None,
    ) -> None:
        ts = _now_iso(now)
        self.conn.execute(
            """
            UPDATE listings
            SET notified_at = ?, last_notified_price = ?
            WHERE source = ? AND external_id = ?
            """,
            (ts, price, source, external_id),
        )
        self.conn.commit()
        cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        if "is_elevator" not in cols:
            self.conn.execute(
                "ALTER TABLE listings ADD COLUMN is_elevator INTEGER NOT NULL DEFAULT 0"
            )
            self.conn.commit()
        if "lat" not in cols:
            self.conn.execute("ALTER TABLE listings ADD COLUMN lat REAL")
            self.conn.commit()
        if "lng" not in cols:
            self.conn.execute("ALTER TABLE listings ADD COLUMN lng REAL")
            self.conn.commit()

    def get_cached_commute(
        self,
        location_key: str,
        ttl_days: int,
        now: datetime | None = None,
    ) -> CommuteResult | None:
        row = self.conn.execute(
            "SELECT * FROM commute_cache WHERE location_key = ?", (location_key,)
        ).fetchone()
        if row is None:
            return None
        updated = datetime.fromisoformat(row["updated_at"])
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=TAIPEI_TZ)
        current = now or datetime.now(TAIPEI_TZ)
        if current - updated > timedelta(days=ttl_days):
            return None
        return CommuteResult(
            duration_minutes=int(row["duration_minutes"]),
            distance_meters=int(row["distance_meters"]),
            summary=str(row["summary"]),
            departure_iso=str(row["departure_iso"]),
            cached=True,
        )

    def set_cached_commute(
        self,
        location_key: str,
        result: CommuteResult,
        now: datetime | None = None,
    ) -> None:
        ts = _now_iso(now)
        self.conn.execute(
            """
            INSERT INTO commute_cache (
                location_key, duration_minutes, distance_meters, summary, departure_iso, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(location_key) DO UPDATE SET
                duration_minutes = excluded.duration_minutes,
                distance_meters = excluded.distance_meters,
                summary = excluded.summary,
                departure_iso = excluded.departure_iso,
                updated_at = excluded.updated_at
            """,
            (
                location_key,
                result.duration_minutes,
                result.distance_meters,
                result.summary,
                result.departure_iso,
                ts,
            ),
        )
        self.conn.commit()

    def record_run(
        self,
        started_at: str,
        finished_at: str,
        status: str,
        scraped_count: int = 0,
        matched_count: int = 0,
        notified_count: int = 0,
        error_message: str | None = None,
        source: str = "",
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO runs (
                source, started_at, finished_at, status, scraped_count, matched_count, notified_count, error_message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source,
                started_at,
                finished_at,
                status,
                scraped_count,
                matched_count,
                notified_count,
                error_message,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def has_successful_run_in_quota_day(
        self, source: str, now: datetime | None = None
    ) -> bool:
        """Return True if `source` completed with status='success' in the current PT quota day."""
        target_day = _quota_day_str(now)
        rows = self.conn.execute(
            """
            SELECT started_at FROM runs
            WHERE source = ? AND status = 'success'
            ORDER BY id DESC LIMIT 20
            """,
            (source,),
        ).fetchall()
        for row in rows:
            try:
                started_dt = datetime.fromisoformat(str(row["started_at"]))
            except ValueError:
                continue
            if _quota_day_str(started_dt) == target_day:
                return True
        return False

    def get_daily_api_calls(self, now: datetime | None = None) -> int:
        day = _quota_day_str(now)
        row = self.conn.execute(
            "SELECT call_count FROM api_usage WHERE usage_date = ?", (day,)
        ).fetchone()
        return int(row["call_count"]) if row is not None else 0

    def increment_daily_api_calls(
        self, delta: int = 1, now: datetime | None = None
    ) -> int:
        day = _quota_day_str(now)
        self.conn.execute(
            """
            INSERT INTO api_usage (usage_date, call_count) VALUES (?, ?)
            ON CONFLICT(usage_date) DO UPDATE SET
                call_count = api_usage.call_count + excluded.call_count
            """,
            (day, delta),
        )
        self.conn.commit()
        return self.get_daily_api_calls(now=now)

    @staticmethod
    def _row_to_evaluated(
        row: sqlite3.Row, today_prefix: str | None = None
    ) -> EvaluatedListing:
        listing = Listing(
            source=str(row["source"]),
            external_id=str(row["external_id"]),
            title=str(row["title"]),
            price=int(row["price"]),
            layout=str(row["layout"] or ""),
            area_ping=float(row["area_ping"]) if row["area_ping"] is not None else None,
            floor=str(row["floor"] or ""),
            city=str(row["city"] or ""),
            district=str(row["district"] or ""),
            address=str(row["address"] or ""),
            lat=float(row["lat"]) if row["lat"] is not None else None,
            lng=float(row["lng"]) if row["lng"] is not None else None,
            url=str(row["url"]),
            cover_image=str(row["cover_image"] or ""),
            is_elevator=bool(row["is_elevator"]),
        )
        commute = None
        if row["commute_minutes"] is not None:
            commute = CommuteResult(
                duration_minutes=int(row["commute_minutes"]),
                distance_meters=0,
                summary=str(row["commute_summary"] or ""),
                departure_iso="",
                cached=True,
            )
        is_new = bool(
            today_prefix and str(row["first_seen_at"] or "").startswith(today_prefix)
        )
        return EvaluatedListing(listing=listing, commute=commute, is_new=is_new)

    def get_notified_listings_by_date(
        self, date_prefix: str, source: str | None = None
    ) -> list[EvaluatedListing]:
        """Reconstruct EvaluatedListing objects notified on a given YYYY-MM-DD date."""
        if source:
            rows = self.conn.execute(
                """
                SELECT * FROM listings
                WHERE notified_at LIKE ? AND source = ? AND excluded_reason IS NULL
                """,
                (f"{date_prefix}%", source),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT * FROM listings
                WHERE notified_at LIKE ? AND excluded_reason IS NULL
                """,
                (f"{date_prefix}%",),
            ).fetchall()
        return [self._row_to_evaluated(row, today_prefix=date_prefix) for row in rows]

    def get_all_active_listings(
        self, source: str, today_prefix: str | None = None
    ) -> list[EvaluatedListing]:
        """Return all active (non-excluded, previously notified) listings for a source."""
        rows = self.conn.execute(
            """
            SELECT * FROM listings
            WHERE source = ? AND excluded_reason IS NULL AND notified_at IS NOT NULL
            """,
            (source,),
        ).fetchall()
        return [self._row_to_evaluated(row, today_prefix=today_prefix) for row in rows]

    def delete_listings(self, source: str, external_ids: list[str]) -> int:
        """Delete listings by (source, external_id) in batches and return deleted count."""
        if not external_ids:
            return 0
        deleted = 0
        chunk_size = 200
        for idx in range(0, len(external_ids), chunk_size):
            chunk = external_ids[idx : idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            cur = self.conn.execute(
                f"DELETE FROM listings WHERE source = ? AND external_id IN ({placeholders})",
                [source, *chunk],
            )
            deleted += cur.rowcount
        self.conn.commit()
        return deleted

    def update_listing_coords(
        self, source: str, coords_by_id: dict[str, tuple[float, float]]
    ) -> int:
        """Batch-update lat/lng for existing listings and return updated row count."""
        if not coords_by_id:
            return 0
        params = [
            (float(lat), float(lng), source, str(eid))
            for eid, (lat, lng) in coords_by_id.items()
        ]
        cur = self.conn.executemany(
            "UPDATE listings SET lat = ?, lng = ? WHERE source = ? AND external_id = ?",
            params,
        )
        self.conn.commit()
        return cur.rowcount if cur.rowcount >= 0 else len(params)
