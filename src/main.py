from __future__ import annotations

import argparse
import logging
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.commute import CommuteEvaluator, DailyQuotaExceededError, next_weekday_departure_utc
from src.config import AppConfig, load_config
from src.filters import check_listing_exclusion
from src.models import EvaluatedListing, RunStats
from src.notifier import GmailNotifier, _is_priority_listing, is_elevator_building
from src.scrapers.house591 import House591Scraper, check_delisted_ids, fetch_listing_coords
from src.storage import Storage

TAIPEI_TZ = timezone(timedelta(hours=8))
logger = logging.getLogger("rent_finder")


def _configure_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "rent_finder.log"
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)


def _ensure_active_coords(
    storage: Storage,
    source: str,
    items: list[EvaluatedListing],
    persist: bool = True,
) -> int:
    missing_ids = list(
        dict.fromkeys(
            item.listing.external_id
            for item in items
            if item.listing.lat is None or item.listing.lng is None
        )
    )
    if not missing_ids:
        return 0
    coords = fetch_listing_coords(missing_ids)
    for item in items:
        pair = coords.get(item.listing.external_id)
        if pair is not None:
            item.listing.lat, item.listing.lng = pair
    if persist and coords:
        storage.update_listing_coords(source, coords)
    return len(coords)


def run_pipeline(
    config: AppConfig,
    dry_run: bool = False,
    skip_commute: bool = False,
    max_pages_override: int | None = None,
    send_email: bool = True,
    skip_delist_check: bool = False,
) -> tuple[list[EvaluatedListing], RunStats]:
    """Execute one scrape -> filter -> commute -> delist cleanup -> notify cycle."""
    started_at = datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")
    stats = RunStats(commute_skipped=skip_commute)
    departure_iso = next_weekday_departure_utc(
        hour=config.commute.departure_hour,
        minute=config.commute.departure_minute,
    )
    stats.departure_iso = departure_iso

    with Storage(config.db_path) as storage:
        try:
            scraper = House591Scraper(config, max_pages_override=max_pages_override)
            known = set() if dry_run else storage.known_ids(scraper.source_name)
            listings = scraper.fetch_listings(known_ids=known)
            stats.scraped_count = len(listings)
            seen_live_ids = {lst.external_id for lst in listings}
            logger.info("Fetched %d unique listings from %s", len(listings), scraper.source_name)

            evaluator = None if skip_commute else CommuteEvaluator(config, storage=storage)
            today_matches_by_id: dict[str, EvaluatedListing] = {}

            for listing in listings:
                excluded, reason = check_listing_exclusion(listing, config)
                if excluded:
                    stats.filtered_out_count += 1
                    storage.upsert_listing(listing, excluded_reason=reason)
                    continue

                existing = storage.get_listing(listing.source, listing.external_id)
                need_notify, is_price_drop, prev_price = storage.should_notify(
                    existing, listing.price
                )
                if not need_notify:
                    storage.upsert_listing(listing)
                    continue

                commute_result = None
                if evaluator is not None:
                    try:
                        commute_result = evaluator.evaluate_listing(
                            listing, departure_iso=departure_iso, stats=stats
                        )
                    except DailyQuotaExceededError as q_err:
                        if not stats.quota_reached:
                            logger.warning("%s; skipping remaining uncached listings for today.", q_err)
                            stats.quota_reached = True
                        continue
                    stats.commute_checked_count += 1
                    if commute_result is None:
                        storage.upsert_listing(listing, excluded_reason="no_transit_route")
                        continue
                    if commute_result.duration_minutes > config.commute.max_minutes:
                        storage.upsert_listing(
                            listing,
                            commute=commute_result,
                            excluded_reason=f"commute_over_{config.commute.max_minutes}m",
                        )
                        continue

                storage.upsert_listing(listing, commute=commute_result, excluded_reason=None)
                today_matches_by_id[listing.external_id] = EvaluatedListing(
                    listing=listing,
                    commute=commute_result,
                    is_price_drop=is_price_drop,
                    previous_price=prev_price,
                    is_new=(not is_price_drop),
                )

            existing_active = storage.get_all_active_listings(scraper.source_name)
            delisted_set: set[str] = set()
            if not skip_delist_check:
                ids_to_check = [
                    item.listing.external_id
                    for item in existing_active
                    if item.listing.external_id not in seen_live_ids
                ]
                delisted_ids = check_delisted_ids(ids_to_check)
                delisted_set = set(delisted_ids)
                stats.removed_count = len(delisted_ids)
                if delisted_ids and not dry_run:
                    deleted = storage.delete_listings(scraper.source_name, delisted_ids)
                    logger.info(
                        "Removed %d delisted listings from %s.",
                        deleted,
                        scraper.source_name,
                    )

            all_active_matches: list[EvaluatedListing] = list(today_matches_by_id.values())
            for item in existing_active:
                eid = item.listing.external_id
                if eid in today_matches_by_id or eid in delisted_set:
                    continue
                all_active_matches.append(item)

            _ensure_active_coords(
                storage,
                scraper.source_name,
                all_active_matches,
                persist=not dry_run,
            )

            stats.new_count = sum(
                1 for item in today_matches_by_id.values() if item.is_new
            )
            stats.matched_count = len(today_matches_by_id)
            stats.active_total_count = len(all_active_matches)
            notifier = GmailNotifier(config)

            report_html = notifier.render_report_html(
                all_active_matches,
                stats,
                embed_map_key=config.secrets.effective_maps_js_api_key,
            )
            preview_path = config.base_dir / "data" / config.notification.preview_filename
            preview_path.parent.mkdir(parents=True, exist_ok=True)
            preview_path.write_text(report_html, encoding="utf-8")
            logger.info(
                "Saved complete active HTML report (%d listings) to %s",
                len(all_active_matches),
                preview_path,
            )

            if dry_run:
                logger.info("Dry-run mode: skipping email send and notified_at updates.")
            elif not send_email:
                for item in today_matches_by_id.values():
                    storage.mark_notified(
                        item.listing.source,
                        item.listing.external_id,
                        item.listing.price,
                    )
                stats.notified_count = len(today_matches_by_id)
                logger.info(
                    "No-email mode: marked %d matches in DB without sending email.",
                    len(today_matches_by_id),
                )
            else:
                sent = notifier.send_daily_report(all_active_matches, stats)
                if sent:
                    for item in today_matches_by_id.values():
                        storage.mark_notified(
                            item.listing.source,
                            item.listing.external_id,
                            item.listing.price,
                        )
                    stats.notified_count = len(today_matches_by_id)
                    logger.info(
                        "Sent Gmail digest: active=%d new=%d removed=%d.",
                        len(all_active_matches),
                        stats.new_count,
                        stats.removed_count,
                    )
                else:
                    logger.info("No active matches to send (send_when_empty=false).")

            finished_at = datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")
            storage.record_run(
                started_at=started_at,
                finished_at=finished_at,
                status="dry_run" if dry_run else "success",
                scraped_count=stats.scraped_count,
                matched_count=stats.matched_count,
                notified_count=stats.notified_count,
                source=config.search.source_name,
            )
            return all_active_matches, stats

        except Exception as exc:
            finished_at = datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")
            tb_text = traceback.format_exc()
            logger.exception("Pipeline execution failed: %s", exc)
            storage.record_run(
                started_at=started_at,
                finished_at=finished_at,
                status="error",
                scraped_count=stats.scraped_count,
                matched_count=stats.matched_count,
                notified_count=stats.notified_count,
                error_message=str(exc),
                source=config.search.source_name,
            )
            if not dry_run and config.notification.send_on_error:
                try:
                    GmailNotifier(config).send_error_alert(tb_text)
                except Exception as mail_exc:
                    logger.error("Failed to send error alert email: %s", mail_exc)
            raise


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="591 每日租屋自動搜尋與通勤篩選工具")
    parser.add_argument("--config", default="config.yaml", help="設定檔路徑（預設 config.yaml）")
    parser.add_argument("--dry-run", action="store_true", help="測試模式：不寄信也不標記已通知，僅輸出預覽")
    parser.add_argument("--skip-commute", action="store_true", help="跳過 Google Routes API 通勤試算")
    parser.add_argument("--max-pages", type=int, default=None, help="覆蓋每個縣市最多抓取頁數")
    parser.add_argument("--test-email", action="store_true", help="寄送一封 Gmail 測試信件")
    parser.add_argument("--test-commute", metavar="ADDRESS", help="測試單一地址平日出發時段至設定目的地的大眾運輸通勤時間")
    parser.add_argument("--resend-today", action="store_true", help="從本地資料庫重新排序並寄送今日已通知的物件")
    parser.add_argument("--no-email", action="store_true", help="執行抓取與寫入資料庫，但不寄送通知信")
    parser.add_argument("--skip-delist-check", action="store_true", help="跳過檢查舊物件是否已下架")
    parser.add_argument(
        "--backfill-coords",
        action="store_true",
        help="從 591 免費回補目前有效物件經緯度並重新產生本地預覽報表",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    config = load_config(args.config)
    _configure_logging(config.log_dir)

    if args.test_email:
        GmailNotifier(config).send_test_email()
        logger.info("Test email sent successfully.")
        return 0

    if args.test_commute:
        dep_iso = next_weekday_departure_utc(
            hour=config.commute.departure_hour,
            minute=config.commute.departure_minute,
        )
        evaluator = CommuteEvaluator(config)
        result = evaluator.query_route(origin_address=args.test_commute, departure_iso=dep_iso)
        with Storage(config.db_path) as storage:
            storage.increment_daily_api_calls(1)
        if result is None:
            print(f"查無大眾運輸路線：{args.test_commute} -> {config.commute.destination_name}")
            return 1
        print(
            f"出發時間 (UTC): {result.departure_iso}\n"
            f"起點: {args.test_commute}\n"
            f"終點: {config.commute.destination_name}\n"
            f"預估時間: {result.duration_minutes} 分鐘\n"
            f"路線摘要: {result.summary}"
        )
        return 0

    if args.backfill_coords:
        with Storage(config.db_path) as storage:
            matches = storage.get_all_active_listings(config.search.source_name)
            fetched = _ensure_active_coords(
                storage, config.search.source_name, matches, persist=True
            )
        stats = RunStats(
            scraped_count=len(matches),
            matched_count=0,
            active_total_count=len(matches),
            api_calls=0,
        )
        notifier = GmailNotifier(config)
        report_html = notifier.render_report_html(
            matches, stats, embed_map_key=config.secrets.effective_maps_js_api_key
        )
        preview_path = config.base_dir / "data" / config.notification.preview_filename
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        preview_path.write_text(report_html, encoding="utf-8")
        with_coords = sum(
            1
            for m in matches
            if m.listing.lat is not None and m.listing.lng is not None
        )
        logger.info(
            "Backfilled coords for %s: active=%d newly_fetched=%d total_with_coords=%d saved=%s",
            config.search.source_name,
            len(matches),
            fetched,
            with_coords,
            preview_path,
        )
        return 0

    if args.resend_today:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        with Storage(config.db_path) as storage:
            matches = storage.get_all_active_listings(
                config.search.source_name, today_prefix=today_str
            )
        if not matches:
            print(f"資料庫中無 {config.search.source_name} 的有效物件可寄送。")
            return 1
        new_cnt = sum(1 for item in matches if item.is_new)
        stats = RunStats(
            scraped_count=len(matches),
            matched_count=new_cnt,
            notified_count=len(matches),
            new_count=new_cnt,
            active_total_count=len(matches),
            api_calls=0,
        )
        notifier = GmailNotifier(config)
        report_html = notifier.render_report_html(
            matches, stats, embed_map_key=config.secrets.effective_maps_js_api_key
        )
        preview_path = config.base_dir / "data" / config.notification.preview_filename
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        preview_path.write_text(report_html, encoding="utf-8")
        notifier.send_daily_report(matches, stats)

        priorities = config.notification.priority_districts
        min_floors = config.notification.min_elevator_floors
        prio_items = [m for m in matches if _is_priority_listing(m, priorities)]
        other_items = [m for m in matches if not _is_priority_listing(m, priorities)]
        prio_elev = sum(1 for m in prio_items if is_elevator_building(m.listing, min_floors))
        other_elev = sum(1 for m in other_items if is_elevator_building(m.listing, min_floors))
        logger.info(
            "Resent today's %d listings (priority=%d [elevator=%d, other=%d], other_districts=%d [elevator=%d, other=%d], api_calls=0).",
            len(matches),
            len(prio_items),
            prio_elev,
            len(prio_items) - prio_elev,
            len(other_items),
            other_elev,
            len(other_items) - other_elev,
        )
        return 0

    matches, stats = run_pipeline(
        config=config,
        dry_run=args.dry_run,
        skip_commute=args.skip_commute,
        max_pages_override=args.max_pages,
        send_email=not args.no_email,
        skip_delist_check=args.skip_delist_check,
    )
    logger.info(
        "Done. scraped=%d filtered=%d matched=%d api_calls=%d cache_hits=%d",
        stats.scraped_count,
        stats.filtered_out_count,
        len(matches),
        stats.api_calls,
        stats.commute_cache_hits,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
