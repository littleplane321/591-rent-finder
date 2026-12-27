from __future__ import annotations

from pathlib import Path

from src.config import AppConfig, FilterConfig, RegionConfig, SearchConfig
from src.filters import check_listing_exclusion, haversine_km
from src.models import Listing


def _make_config() -> AppConfig:
    return AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        search=SearchConfig(min_price=20000, max_price=30000, layout=2),
        regions=[
            RegionConfig(region_id=1, name="台北市"),
            RegionConfig(
                region_id=3,
                name="新北市",
                allowed_districts=["汐止區", "永和區", "中和區"],
            ),
        ],
        filters=FilterConfig(
            exclude_rooftop=True,
            exclude_keywords=["頂加", "頂樓加蓋", "加蓋", "地下室", "B1"],
        ),
    )


def _make_listing(**overrides) -> Listing:
    defaults = dict(
        source="591",
        external_id="1001",
        title="捷運站旁溫馨兩房",
        price=26000,
        layout="2房1廳",
        area_ping=20.0,
        floor="3F/5F",
        city="台北市",
        district="中正區",
        address="忠孝東路一段",
        lat=None,
        lng=None,
        url="https://rent.591.com.tw/1001",
        tags=["近捷運", "可開伙"],
    )
    defaults.update(overrides)
    return Listing(**defaults)


def test_valid_listing_passes() -> None:
    cfg = _make_config()
    excluded, reason = check_listing_exclusion(_make_listing(), cfg)
    assert excluded is False
    assert reason is None


def test_price_boundaries() -> None:
    cfg = _make_config()
    assert check_listing_exclusion(_make_listing(price=19999), cfg)[0] is True
    assert check_listing_exclusion(_make_listing(price=20000), cfg)[0] is False
    assert check_listing_exclusion(_make_listing(price=30000), cfg)[0] is False
    assert check_listing_exclusion(_make_listing(price=30001), cfg)[0] is True


def test_rooftop_addition_excluded_in_title_floor_and_tags() -> None:
    cfg = _make_config()
    for field in (
        {"title": "近捷運採光頂加兩房"},
        {"floor": "頂樓加蓋"},
        {"tags": ["頂樓加蓋", "近捷運"]},
        {"title": "合法加蓋大空間兩房"},
    ):
        excluded, reason = check_listing_exclusion(_make_listing(**field), cfg)
        assert excluded is True
        assert reason is not None and reason.startswith("rooftop:")


def test_basement_and_layout_excluded() -> None:
    cfg = _make_config()
    assert check_listing_exclusion(_make_listing(floor="B1/5F"), cfg)[0] is True
    assert check_listing_exclusion(_make_listing(title="溫馨地下室兩房"), cfg)[0] is True
    assert check_listing_exclusion(_make_listing(layout="3房2廳"), cfg)[0] is True
    assert check_listing_exclusion(_make_listing(layout="1房1廳"), cfg)[0] is True
    assert check_listing_exclusion(_make_listing(layout="獨立套房"), cfg)[0] is True


def test_new_taipei_allowed_districts() -> None:
    cfg = _make_config()
    assert (
        check_listing_exclusion(
            _make_listing(city="新北市", district="汐止區", address="大同路二段"), cfg
        )[0]
        is False
    )
    excluded, reason = check_listing_exclusion(
        _make_listing(city="新北市", district="淡水區", address="中正東路"), cfg
    )
    assert excluded is True
    assert reason == "district_excluded:淡水區"


def test_haversine_distance() -> None:
    # Taipei 101 to Taipei Main Station is roughly ~5 km
    dist = haversine_km(25.0339, 121.5645, 25.0478, 121.5170)
    assert 4.0 < dist < 6.5


def test_split_regions_same_city_union_and_dirty_district() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        search=SearchConfig(min_price=20000, max_price=30000, layout=2),
        regions=[
            RegionConfig(region_id=3, name="新北市", sections=[38], allowed_districts=["中和區"]),
            RegionConfig(region_id=1, name="台北市"),
            RegionConfig(region_id=3, name="新北市", sections=[27], allowed_districts=["汐止區"]),
        ],
    )
    assert check_listing_exclusion(_make_listing(city="新北市", district="中和區"), cfg)[0] is False
    assert check_listing_exclusion(_make_listing(city="新北市", district="汐止區"), cfg)[0] is False
    assert check_listing_exclusion(_make_listing(city="新北市", district="捷運社區 中和區"), cfg)[0] is False
    excluded, reason = check_listing_exclusion(_make_listing(city="新北市", district="淡水區"), cfg)
    assert excluded is True
    assert reason == "district_excluded:淡水區"


def test_suite_profile_allows_1room_and_suites_excludes_yaroom() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        search=SearchConfig(
            profile="suite", min_price=0, max_price=20000, layout=1, kind=2, kinds=[2, 1, 3]
        ),
        filters=FilterConfig(
            exclude_rooftop=True,
            exclude_keywords=["頂加", "頂樓加蓋", "加蓋", "地下室", "B1", "雅房", "分租雅房", "共用衛浴"],
        ),
    )
    assert check_listing_exclusion(_make_listing(layout="獨立套房", price=16000), cfg)[0] is False
    assert check_listing_exclusion(_make_listing(layout="分租套房", price=12000), cfg)[0] is False
    assert check_listing_exclusion(_make_listing(layout="1房1廳", price=20000), cfg)[0] is False
    assert check_listing_exclusion(_make_listing(layout="雅房", price=9000), cfg)[0] is True
    assert check_listing_exclusion(_make_listing(layout="獨立套房", title="近捷運共用衛浴小套房", price=12000), cfg)[0] is True
    assert check_listing_exclusion(_make_listing(layout="2房1廳", price=19000), cfg)[0] is True
    assert check_listing_exclusion(_make_listing(layout="獨立套房", price=20001), cfg)[0] is True
    assert check_listing_exclusion(_make_listing(layout="獨立套房", title="頂加套房", price=15000), cfg)[0] is True
