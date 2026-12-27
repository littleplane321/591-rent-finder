from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values

_NEW_TAIPEI_DISTRICT_SECTIONS: dict[str, int] = {
    "板橋區": 26,
    "汐止區": 27,
    "深坑區": 28,
    "新店區": 34,
    "永和區": 37,
    "中和區": 38,
    "土城區": 39,
    "三重區": 43,
    "新莊區": 44,
    "蘆洲區": 47,
}


@dataclass(slots=True)
class SearchConfig:
    profile: str = ""
    min_price: int = 20000
    max_price: int = 30000
    price_watch_buffer: int = 2000
    layout: int = 2
    kind: int = 1
    kinds: list[int] = field(default_factory=list)
    max_pages_per_region: int = 5
    request_delay_sec: tuple[float, float] = (1.5, 3.5)

    @property
    def effective_kinds(self) -> list[int]:
        return self.kinds if self.kinds else [self.kind]

    @property
    def source_name(self) -> str:
        cleaned = self.profile.strip()
        return f"591_{cleaned}" if cleaned else "591"


@dataclass(slots=True)
class RegionConfig:
    region_id: int
    name: str
    sections: list[int] = field(default_factory=list)
    allowed_districts: list[str] = field(default_factory=list)


@dataclass(slots=True)
class FilterConfig:
    exclude_rooftop: bool = True
    exclude_keywords: list[str] = field(
        default_factory=lambda: ["頂加", "頂樓加蓋", "加蓋", "地下室", "B1"]
    )


@dataclass(slots=True)
class CommuteConfig:
    destination_name: str = "台北車站"
    destination_lat: float = 25.0478
    destination_lng: float = 121.5170
    departure_hour: int = 7
    departure_minute: int = 0
    max_minutes: int = 50
    max_straight_line_km: float = 22.0
    cache_ttl_days: int = 30
    max_daily_api_calls: int = 285
    reserve_for_priority_source: str = ""
    reserve_daily_api_calls: int = 0
    allowed_travel_modes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class NotificationConfig:
    send_when_empty: bool = False
    send_on_error: bool = True
    prefer_elevator: bool = True
    min_elevator_floors: int = 6
    priority_districts: list[str] = field(default_factory=list)
    report_name: str = ""
    preview_filename: str = "last_report.html"
    inline_preview_limit: int = 20


@dataclass(slots=True)
class SecretsConfig:
    google_maps_api_key: str = ""
    google_maps_js_api_key: str = ""
    gmail_address: str = ""
    gmail_app_password: str = ""
    notify_email_to: str = ""

    @property
    def effective_maps_js_api_key(self) -> str:
        return self.google_maps_js_api_key or self.google_maps_api_key


@dataclass(slots=True)
class AppConfig:
    base_dir: Path
    db_path: Path
    log_dir: Path
    search: SearchConfig = field(default_factory=SearchConfig)
    regions: list[RegionConfig] = field(default_factory=list)
    filters: FilterConfig = field(default_factory=FilterConfig)
    commute: CommuteConfig = field(default_factory=CommuteConfig)
    notification: NotificationConfig = field(default_factory=NotificationConfig)
    secrets: SecretsConfig = field(default_factory=SecretsConfig)


def _parse_delay(raw: Any) -> tuple[float, float]:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        low, high = float(raw[0]), float(raw[1])
        if low < 0 or high < low:
            raise ValueError(f"Invalid request_delay_sec range: {raw}")
        return (low, high)
    raise ValueError(f"request_delay_sec must be a 2-element list, got: {raw}")


def _prioritize_region_sections(
    regions: list[RegionConfig], priority_districts: list[str]
) -> list[RegionConfig]:
    """Split priority New Taipei sections into a leading RegionConfig so they get dedicated page budgets."""
    if not priority_districts:
        return regions

    prio_full = {
        d.strip() if d.strip().endswith("區") else f"{d.strip()}區"
        for d in priority_districts
        if d.strip()
    }
    sec_to_dist = {
        sec: dist
        for dist, sec in _NEW_TAIPEI_DISTRICT_SECTIONS.items()
        if dist in prio_full
    }
    if not sec_to_dist:
        return regions

    leading: list[RegionConfig] = []
    rest: list[RegionConfig] = []
    for region in regions:
        if region.region_id == 3 and len(region.sections) > 1:
            matched_secs = [s for s in region.sections if s in sec_to_dist]
            if matched_secs:
                remaining_secs = [s for s in region.sections if s not in sec_to_dist]
                matched_dists = [sec_to_dist[s] for s in matched_secs]
                remaining_dists = [
                    d for d in region.allowed_districts if d not in matched_dists
                ]
                leading.append(
                    RegionConfig(
                        region_id=region.region_id,
                        name=region.name,
                        sections=matched_secs,
                        allowed_districts=matched_dists,
                    )
                )
                if remaining_secs:
                    rest.append(
                        RegionConfig(
                            region_id=region.region_id,
                            name=region.name,
                            sections=remaining_secs,
                            allowed_districts=remaining_dists,
                        )
                    )
                continue
        rest.append(region)
    return leading + rest


def load_config(
    config_path: str | Path = "config.yaml",
    env_path: str | Path | None = None,
) -> AppConfig:
    """Load YAML settings and .env overrides/secrets into validated AppConfig."""
    cfg_file = Path(config_path).resolve()
    if not cfg_file.exists():
        raise FileNotFoundError(f"Config file not found: {cfg_file}")

    base_dir = cfg_file.parent
    dotenv_file = Path(env_path).resolve() if env_path else (base_dir / ".env")
    file_env = dotenv_values(dotenv_file) if dotenv_file.exists() else {}

    def _env(key: str) -> str:
        val = os.environ.get(key)
        if val is None:
            val = file_env.get(key)
        return (val or "").strip()

    with cfg_file.open("r", encoding="utf-8") as fh:
        raw: dict[str, Any] = yaml.safe_load(fh) or {}

    search_raw = raw.get("search") or {}
    delay = _parse_delay(search_raw.get("request_delay_sec", [1.5, 3.5]))
    raw_kinds = search_raw.get("kinds") or []
    search_cfg = SearchConfig(
        profile=str(search_raw.get("profile", "") or ""),
        min_price=int(search_raw.get("min_price", 20000)),
        max_price=int(search_raw.get("max_price", 30000)),
        price_watch_buffer=int(search_raw.get("price_watch_buffer", 2000)),
        layout=int(search_raw.get("layout", 2)),
        kind=int(search_raw.get("kind", 1)),
        kinds=[int(k) for k in raw_kinds],
        max_pages_per_region=int(search_raw.get("max_pages_per_region", 5)),
        request_delay_sec=delay,
    )
    if search_cfg.min_price < 0 or search_cfg.max_price < search_cfg.min_price:
        raise ValueError("Invalid search price range in config.yaml")

    regions_raw = raw.get("regions")
    if regions_raw is None:
        regions = [
            RegionConfig(region_id=1, name="台北市"),
            RegionConfig(
                region_id=3,
                name="新北市",
                sections=list(_NEW_TAIPEI_DISTRICT_SECTIONS.values()),
                allowed_districts=list(_NEW_TAIPEI_DISTRICT_SECTIONS.keys()),
            ),
        ]
    else:
        regions = [
            RegionConfig(
                region_id=int(item["region_id"]),
                name=str(item["name"]),
                sections=[int(s) for s in (item.get("sections") or [])],
                allowed_districts=[str(d) for d in (item.get("allowed_districts") or [])],
            )
            for item in regions_raw
        ]

    filters_raw = raw.get("filters") or {}
    filters_cfg = FilterConfig(
        exclude_rooftop=bool(filters_raw.get("exclude_rooftop", True)),
        exclude_keywords=[
            str(kw)
            for kw in filters_raw.get(
                "exclude_keywords", ["頂加", "頂樓加蓋", "加蓋", "地下室", "B1"]
            )
        ],
    )

    commute_raw = raw.get("commute") or {}
    dest_name = _env("COMMUTE_DESTINATION_NAME") or str(
        commute_raw.get("destination_name", "台北車站")
    )
    dest_lat_env = _env("COMMUTE_DESTINATION_LAT")
    dest_lng_env = _env("COMMUTE_DESTINATION_LNG")
    commute_cfg = CommuteConfig(
        destination_name=dest_name,
        destination_lat=(
            float(dest_lat_env)
            if dest_lat_env
            else float(commute_raw.get("destination_lat", 25.0478))
        ),
        destination_lng=(
            float(dest_lng_env)
            if dest_lng_env
            else float(commute_raw.get("destination_lng", 121.5170))
        ),
        departure_hour=int(commute_raw.get("departure_hour", 7)),
        departure_minute=int(commute_raw.get("departure_minute", 0)),
        max_minutes=int(commute_raw.get("max_minutes", 50)),
        max_straight_line_km=float(commute_raw.get("max_straight_line_km", 22.0)),
        cache_ttl_days=int(commute_raw.get("cache_ttl_days", 30)),
        max_daily_api_calls=int(commute_raw.get("max_daily_api_calls", 285)),
        reserve_for_priority_source=str(
            commute_raw.get("reserve_for_priority_source", "") or ""
        ),
        reserve_daily_api_calls=int(commute_raw.get("reserve_daily_api_calls", 0)),
        allowed_travel_modes=[
            str(m) for m in (commute_raw.get("allowed_travel_modes") or [])
        ],
    )

    notif_raw = raw.get("notification") or {}
    prio_env = _env("PRIORITY_DISTRICTS")
    if prio_env:
        priority_districts = [
            p.strip() for p in re.split(r"[,，、;]+", prio_env) if p.strip()
        ]
    else:
        raw_priority = notif_raw.get("priority_districts", [])
        priority_districts = [
            str(d).strip() for d in (raw_priority or []) if str(d).strip()
        ]

    notif_cfg = NotificationConfig(
        send_when_empty=bool(notif_raw.get("send_when_empty", False)),
        send_on_error=bool(notif_raw.get("send_on_error", True)),
        prefer_elevator=bool(notif_raw.get("prefer_elevator", True)),
        min_elevator_floors=int(notif_raw.get("min_elevator_floors", 6)),
        priority_districts=priority_districts,
        report_name=str(notif_raw.get("report_name", "") or ""),
        preview_filename=str(
            notif_raw.get("preview_filename", "last_report.html") or "last_report.html"
        ),
        inline_preview_limit=int(notif_raw.get("inline_preview_limit", 20)),
    )

    regions = _prioritize_region_sections(regions, notif_cfg.priority_districts)

    gmail_addr = _env("GMAIL_ADDRESS")
    secrets_cfg = SecretsConfig(
        google_maps_api_key=_env("GOOGLE_MAPS_API_KEY"),
        google_maps_js_api_key=_env("GOOGLE_MAPS_JS_API_KEY"),
        gmail_address=gmail_addr,
        gmail_app_password=_env("GMAIL_APP_PASSWORD"),
        notify_email_to=(_env("NOTIFY_EMAIL_TO") or gmail_addr),
    )

    return AppConfig(
        base_dir=base_dir,
        db_path=base_dir / "data" / "rentals.db",
        log_dir=base_dir / "logs",
        search=search_cfg,
        regions=regions,
        filters=filters_cfg,
        commute=commute_cfg,
        notification=notif_cfg,
        secrets=secrets_cfg,
    )
