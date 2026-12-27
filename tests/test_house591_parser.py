from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from src.config import AppConfig, RegionConfig, load_config
from src.scrapers.base import ScraperError
from src.scrapers.house591 import (
    House591Scraper,
    check_delisted_ids,
    fetch_listing_coords,
    parse_591_detail_coords,
    parse_591_list_html,
)

_SAMPLE_HTML = """
<html><body>
<div class="item" data-id="22477142">
  <div class="item-img">
    <img class="common-img" src="https://img1.591.com.tw/test1.jpg" />
    <div class="tag"><span class="top tag-item">置頂</span></div>
  </div>
  <div class="item-info">
    <div class="item-info-title">
      <a class="link v-middle" href="https://rent.591.com.tw/22477142" title="捷運站旁兩房電梯">捷運站旁兩房電梯</a>
    </div>
    <div class="item-info-tag">
      <span class="tag">新上架</span>
      <span class="tag">近捷運</span>
    </div>
    <div class="item-info-txt">
      <i class="ic-house house-home"></i>
      <span>整層住家</span>
      <span class="line">2房1廳</span>
      <span class="line"><div class="inline-flex-row">18.5坪</div></span>
      <span class="line"><div class="inline-flex-row">5F/10F</div></span>
    </div>
    <div class="item-info-txt">
      <i class="ic-house house-place"></i>
      <span><div class="inline-flex-row">中正區-忠孝西路一段</div></span>
    </div>
    <div class="item-info-txt role-name">
      <span>屋主陳先生</span>
      <span class="line">20分鐘內更新</span>
    </div>
    <div class="item-info-price">
      <strong><div class="inline-flex-row">27,500</div></strong>
    </div>
  </div>
</div>

<div class="item" data-id="22477999">
  <div class="item-img">
    <img class="common-img" data-src="https://img1.591.com.tw/test2.jpg" />
  </div>
  <div class="item-info">
    <div class="item-info-title">
      <a class="link v-middle" href="https://rent.591.com.tw/22477999" title="汐止高CP兩房">汐止高CP兩房</a>
    </div>
    <div class="item-info-txt">
      <i class="ic-house house-home"></i>
      <span>整層住家</span>
      <span class="line">2房2廳</span>
      <span class="line">22坪</span>
      <span class="line">頂樓加蓋</span>
    </div>
    <div class="item-info-txt">
      <i class="ic-house house-place"></i>
      <span>汐止區-大同路二段</span>
    </div>
    <div class="item-info-price">
      <strong>23,000</strong>
    </div>
  </div>
</div>
</body></html>
"""


def test_parse_591_list_html_extracts_fields_and_pinned() -> None:
    parsed = parse_591_list_html(_SAMPLE_HTML, city_name="台北市")
    assert len(parsed) == 2

    first, pinned1 = parsed[0]
    assert pinned1 is True
    assert first.external_id == "22477142"
    assert first.title == "捷運站旁兩房電梯"
    assert first.price == 27500
    assert first.layout == "2房1廳"
    assert first.area_ping == 18.5
    assert first.floor == "5F/10F"
    assert first.city == "台北市"
    assert first.district == "中正區"
    assert first.address == "忠孝西路一段"
    assert first.full_address == "台北市中正區忠孝西路一段"
    assert first.tags == ["新上架", "近捷運"]
    assert first.posted_at == "20分鐘內更新"

    second, pinned2 = parsed[1]
    assert pinned2 is False
    assert second.external_id == "22477999"
    assert second.floor == "頂樓加蓋"
    assert second.cover_image == "https://img1.591.com.tw/test2.jpg"


def test_parse_591_list_html_detects_cloudflare_block() -> None:
    with pytest.raises(ScraperError):
        parse_591_list_html("<html><title>Just a moment...</title></html>", city_name="台北市")


def test_parse_591_list_html_extracts_community_without_polluting_district() -> None:
    html = """
    <html><body>
    <div class="item" data-id="22431472">
      <div class="item-info">
        <div class="item-info-title">
          <a class="link v-middle" href="https://rent.591.com.tw/22431472" title="全新質感住宅兩房兩廳">全新質感住宅兩房兩廳</a>
        </div>
        <div class="item-info-tag">
          <span class="tag">近捷運</span>
        </div>
        <div class="item-info-txt">
          <i class="ic-house house-home"></i>
          <span>整層住家</span>
          <span class="line">2房2廳</span>
          <span class="line">13.69坪</span>
          <span class="line">8F/13F</span>
        </div>
        <div class="item-info-txt">
          <i class="ic-house house-place"></i>
          <span><a class="text-underline" href="https://market.591.com.tw/5885462">捷運名邸</a></span>
          <span><div class="inline-flex-row">中和區-景平路</div></span>
        </div>
        <div class="item-info-price">
          <strong>26,000</strong>
        </div>
      </div>
    </div>
    </body></html>
    """
    parsed = parse_591_list_html(html, city_name="新北市")
    assert len(parsed) == 1
    lst, _ = parsed[0]
    assert lst.district == "中和區"
    assert lst.address == "景平路"
    assert lst.full_address == "新北市中和區景平路"
    assert "社區:捷運名邸" in lst.tags
    assert "近捷運" in lst.tags


def test_house591_build_page_url_supports_shape_2() -> None:
    cfg = AppConfig(base_dir=Path("."), db_path=Path("data/rentals.db"), log_dir=Path("logs"))
    scraper = House591Scraper(cfg)
    region = RegionConfig(region_id=3, name="新北市", sections=[26])
    url_shape2 = scraper._build_page_url(region, page=1, shape=2)
    url_all = scraper._build_page_url(region, page=1, shape=None)
    assert "shape=2" in url_shape2
    assert "section=26" in url_shape2
    assert "shape=" not in url_all


def test_suite_config_and_kind_url_building() -> None:
    cfg = load_config(Path(__file__).resolve().parent.parent / "config.suite.yaml")
    assert cfg.search.source_name == "591_suite"
    assert cfg.search.effective_kinds == [2, 1, 3]
    assert cfg.notification.report_name == "1房套房"

    scraper = House591Scraper(cfg)
    assert scraper.source_name == "591_suite"
    region = RegionConfig(region_id=3, name="新北市", sections=[26])

    url_suite = scraper._build_page_url(region, page=1, kind=2)
    url_1room = scraper._build_page_url(region, page=1, kind=1)
    assert "kind=2" in url_suite
    assert "layout=" not in url_suite
    assert "price=0_20000" in url_suite
    assert "kind=1" in url_1room
    assert "layout=1" in url_1room


def test_check_delisted_ids_classifies_404_410_and_keeps_errors() -> None:
    status_map = {
        "101": 200,
        "102": 302,
        "103": 404,
        "104": 410,
        "105": 429,
        "106": 500,
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "HEAD"
        eid = request.url.path.strip("/")
        return httpx.Response(status_map[eid])

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        delisted = check_delisted_ids(
            ["101", "102", "103", "104", "105", "106"],
            client=client,
            max_workers=2,
            delay_sec=0.0,
        )
        assert set(delisted) == {"103", "104"}
    finally:
        client.close()


def test_parse_591_detail_coords_extracts_and_validates() -> None:
    nuxt_html = (
        '<script>["龍山寺站",25.035101,"萬華區東園街66巷","25.0257350","121.4956810",'
        '"距房屋約107公尺"]</script>'
    )
    assert parse_591_detail_coords(nuxt_html) == (25.0257350, 121.4956810)

    fallback_html = '<script>["25.056176", "121.603593"]</script>'
    assert parse_591_detail_coords(fallback_html) == (25.056176, 121.603593)

    out_of_taiwan_html = '<script>["35.6895", "139.6917", "距房屋約10公尺"]</script>'
    assert parse_591_detail_coords(out_of_taiwan_html) is None


def test_fetch_listing_coords_handles_200_and_404() -> None:
    pages = {
        "201": httpx.Response(
            200,
            text='["中和區景平路","25.013812","121.464911","距房屋約50公尺"]',
        ),
        "202": httpx.Response(404, text="Not Found"),
        "203": httpx.Response(200, text="<html>no coords</html>"),
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        eid = request.url.path.strip("/")
        return pages[eid]

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        coords = fetch_listing_coords(
            ["201", "202", "203", "201"],
            client=client,
            max_workers=2,
            delay_sec=0.0,
        )
        assert coords == {"201": (25.013812, 121.464911)}
    finally:
        client.close()


def test_load_config_applies_env_overrides_and_splits_priority_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "COMMUTE_DESTINATION_NAME",
        "COMMUTE_DESTINATION_LAT",
        "COMMUTE_DESTINATION_LNG",
        "PRIORITY_DISTRICTS",
        "GOOGLE_MAPS_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
search:
  min_price: 20000
  max_price: 30000
  layout: 2
regions:
  - region_id: 1
    name: "台北市"
    sections: []
  - region_id: 3
    name: "新北市"
    sections: [27, 38, 43]
    allowed_districts: ["汐止區", "中和區", "三重區"]
""",
        encoding="utf-8",
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        'GOOGLE_MAPS_API_KEY="TEMP_KEY"\n'
        'COMMUTE_DESTINATION_NAME="松江南京站"\n'
        'COMMUTE_DESTINATION_LAT="25.0520"\n'
        'COMMUTE_DESTINATION_LNG="121.5330"\n'
        'PRIORITY_DISTRICTS="中和區"\n',
        encoding="utf-8",
    )

    cfg = load_config(cfg_file, env_path=env_file)
    assert cfg.secrets.google_maps_api_key == "TEMP_KEY"
    assert cfg.commute.destination_name == "松江南京站"
    assert cfg.commute.destination_lat == 25.0520
    assert cfg.commute.destination_lng == 121.5330
    assert cfg.notification.priority_districts == ["中和區"]
    assert cfg.regions[0].sections == [38]
    assert cfg.regions[0].allowed_districts == ["中和區"]
    assert cfg.regions[2].sections == [27, 43]
