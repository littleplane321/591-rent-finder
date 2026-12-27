from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.config import AppConfig, NotificationConfig, SearchConfig, SecretsConfig
from src.models import CommuteResult, EvaluatedListing, Listing, RunStats
from src.notifier import GmailNotifier, is_elevator_building


def test_render_report_sorts_and_escapes_html() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
    )
    notifier = GmailNotifier(cfg)
    slow = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="1",
            title="較遠但便宜<測試>",
            price=22000,
            layout="2房1廳",
            area_ping=16.0,
            floor="2F/5F",
            city="新北市",
            district="中和區",
            address="景平路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/1",
            tags=["近捷運"],
        ),
        commute=CommuteResult(45, 14000, "捷運中和新蘆線 → 板南線", "2026-12-07T23:00:00Z"),
    )
    fast_drop = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="2",
            title="車站旁兩房",
            price=28000,
            layout="2房1廳",
            area_ping=20.0,
            floor="5F/12F",
            city="台北市",
            district="中正區",
            address="館前路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/2",
            tags=["電梯", "可開伙"],
        ),
        commute=CommuteResult(12, 1800, "步行5分 → 公車", "2026-12-07T23:00:00Z"),
        is_price_drop=True,
        previous_price=29500,
    )
    stats = RunStats(scraped_count=20, matched_count=2, api_calls=2)

    html = notifier.render_report_html([slow, fast_drop], stats)
    assert "&lt;測試&gt;" in html
    assert "降價（原 $29,500）" in html
    assert html.index("車站旁兩房") < html.index("較遠但便宜")

    text = notifier.render_report_text([slow, fast_drop], stats)
    assert "[降價：原 $29,500]" in text
    assert "NT$ 28,000/月" in text


def test_priority_district_renders_first() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        notification=NotificationConfig(priority_districts=["中山區"]),
    )
    notifier = GmailNotifier(cfg)
    other_fast = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="10",
            title="中正快速兩房",
            price=29000,
            layout="2房1廳",
            area_ping=18.0,
            floor="3F/5F",
            city="台北市",
            district="中正區",
            address="忠孝西路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/10",
        ),
        commute=CommuteResult(12, 2000, "步行5分 → 公車", "2026-12-07T23:00:00Z"),
    )
    prio_slower = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="11",
            title="中山捷運兩房",
            price=25000,
            layout="2房1廳",
            area_ping=20.0,
            floor="4F/8F",
            city="台北市",
            district="中山區",
            address="南京東路二段",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/11",
            is_elevator=True,
        ),
        commute=CommuteResult(42, 16000, "淡水信義線", "2026-12-07T23:00:00Z"),
    )
    prio_faster = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="12",
            title="中山雙連兩房",
            price=26000,
            layout="2房1廳",
            area_ping=19.0,
            floor="6F/10F",
            city="台北市",
            district="中山區",
            address="民生西路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/12",
            is_elevator=True,
        ),
        commute=CommuteResult(25, 8000, "淡水信義線(雙連→台北車站)", "2026-12-07T23:00:00Z"),
    )
    stats = RunStats(scraped_count=30, matched_count=3, api_calls=3)

    html = notifier.render_report_html([other_fast, prio_slower, prio_faster], stats)
    assert "優先關注地區（中山區）" in html
    assert "優先地區" in html
    assert "其他符合條件物件" in html
    assert html.index("中山雙連兩房") < html.index("中山捷運兩房") < html.index("中正快速兩房")

    text = notifier.render_report_text([other_fast, prio_slower, prio_faster], stats)
    assert "【優先關注地區（中山區）】" in text
    assert "[優先地區] [電梯大廈] 中山雙連兩房" in text
    assert text.index("中山雙連兩房") < text.index("中山捷運兩房") < text.index("中正快速兩房")


def test_is_elevator_building_detection() -> None:
    def _lst(title: str, floor: str, is_elevator: bool = False) -> Listing:
        return Listing(
            source="591",
            external_id="1",
            title=title,
            price=25000,
            layout="2房1廳",
            area_ping=20.0,
            floor=floor,
            city="台北市",
            district="中山區",
            address="南京東路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/1",
            is_elevator=is_elevator,
        )

    assert is_elevator_building(_lst("公園旁全新大樓兩房", "7F/15F", is_elevator=True)) is True
    assert is_elevator_building(_lst("無電梯需爬樓梯兩房", "6F/6F", is_elevator=True)) is False
    # Walk-up apartment with 2F/7F must NOT be mislabeled when shape=2 is absent
    assert is_elevator_building(_lst("捷運站舒適平價2房", "2F/7F", is_elevator=False)) is False
    assert is_elevator_building(_lst("新裝潢採光兩房", "5F/5F", is_elevator=False)) is False


def test_elevator_priority_combined_with_priority_district() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        notification=NotificationConfig(priority_districts=["中山區"]),
    )
    notifier = GmailNotifier(cfg)

    prio_apt = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="1",
            title="中山公寓兩房",
            price=24800,
            layout="2房1廳",
            area_ping=20.0,
            floor="5F/5F",
            city="台北市",
            district="中山區",
            address="民權東路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/1",
        ),
        commute=CommuteResult(24, 9000, "公車", "2026-12-07T23:00:00Z"),
    )
    prio_elev = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="2",
            title="中山公園大樓兩房",
            price=28000,
            layout="2房1廳",
            area_ping=25.0,
            floor="7F/15F",
            city="台北市",
            district="中山區",
            address="松江路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/2",
            is_elevator=True,
        ),
        commute=CommuteResult(34, 11000, "捷運", "2026-12-07T23:00:00Z"),
    )
    other_apt = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="3",
            title="中正公寓兩房",
            price=25000,
            layout="2房1廳",
            area_ping=18.0,
            floor="4F/5F",
            city="台北市",
            district="中正區",
            address="羅斯福路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/3",
            is_elevator=False,
        ),
        commute=CommuteResult(10, 1500, "步行", "2026-12-07T23:00:00Z"),
    )
    other_elev = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="4",
            title="大安電梯兩房",
            price=28000,
            layout="2房1廳",
            area_ping=20.0,
            floor="2F/7F",
            city="台北市",
            district="大安區",
            address="復興南路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/4",
            is_elevator=True,
        ),
        commute=CommuteResult(26, 7000, "捷運", "2026-12-07T23:00:00Z"),
    )
    stats = RunStats(scraped_count=4, matched_count=4, api_calls=0)

    html = notifier.render_report_html([other_apt, prio_apt, other_elev, prio_elev], stats)
    assert "🏢 電梯大廈" in html
    assert (
        html.index("中山公園大樓兩房")
        < html.index("中山公寓兩房")
        < html.index("大安電梯兩房")
        < html.index("中正公寓兩房")
    )

    text = notifier.render_report_text([other_apt, prio_apt, other_elev, prio_elev], stats)
    assert "[電梯大廈]" in text
    assert (
        text.index("中山公園大樓兩房")
        < text.index("中山公寓兩房")
        < text.index("大安電梯兩房")
        < text.index("中正公寓兩房")
    )


def test_new_badge_rendered_only_for_new_listings() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
    )
    notifier = GmailNotifier(cfg)
    new_item = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="20",
            title="全新發現物件",
            price=26000,
            layout="2房1廳",
            area_ping=18.0,
            floor="3F/5F",
            city="台北市",
            district="中正區",
            address="開封街",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/20",
        ),
        commute=CommuteResult(15, 3000, "公車", "2026-12-08T23:00:00Z"),
        is_new=True,
    )
    drop_item = EvaluatedListing(
        listing=Listing(
            source="591",
            external_id="21",
            title="降價舊物件",
            price=25000,
            layout="2房1廳",
            area_ping=18.0,
            floor="4F/5F",
            city="台北市",
            district="中正區",
            address="漢口街",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/21",
        ),
        commute=CommuteResult(20, 4000, "公車", "2026-12-08T23:00:00Z"),
        is_price_drop=True,
        previous_price=27000,
        is_new=False,
    )
    stats = RunStats(scraped_count=2, matched_count=2, api_calls=0)

    html = notifier.render_report_html([new_item, drop_item], stats)
    assert html.count(">NEW<") == 1
    assert html.index(">NEW<") < html.index("全新發現物件")

    text = notifier.render_report_text([new_item, drop_item], stats)
    assert "[NEW] 全新發現物件" in text
    assert "[NEW] 降價舊物件" not in text


def test_suite_report_formatting_and_subject_tag() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        search=SearchConfig(
            profile="suite", min_price=0, max_price=20000, layout=1, kind=2, kinds=[2, 1, 3]
        ),
        notification=NotificationConfig(report_name="1房套房"),
    )
    notifier = GmailNotifier(cfg)
    item = EvaluatedListing(
        listing=Listing(
            source="591_suite",
            external_id="50",
            title="捷運獨立套房",
            price=16500,
            layout="獨立套房",
            area_ping=9.0,
            floor="5F/10F",
            city="台北市",
            district="中山區",
            address="南京東路",
            lat=None,
            lng=None,
            url="https://rent.591.com.tw/50",
            is_elevator=True,
        ),
        commute=CommuteResult(20, 6000, "捷運", "2026-12-09T23:00:00Z"),
        is_new=True,
    )
    stats = RunStats(scraped_count=10, matched_count=1, api_calls=1)

    html = notifier.render_report_html([item], stats)
    assert "[1房套房]" in html
    assert "1 房／套房（排除雅房）" in html
    assert "NT$ 20,000 以下" in html

    text = notifier.render_report_text([item], stats)
    assert "[1房套房]" in text
    assert "1 房／套房（排除雅房）" in text
    assert "NT$ 20,000 以下" in text
    assert notifier._report_tag() == "[1房套房]"


def test_email_summary_caps_inline_cards_and_attaches_full_html() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        notification=NotificationConfig(report_name="2房整層", inline_preview_limit=2),
        secrets=SecretsConfig(
            gmail_address="sender@example.com",
            gmail_app_password="TEMP_KEY",
            notify_email_to="to@example.com",
        ),
    )
    notifier = GmailNotifier(cfg)
    items = [
        EvaluatedListing(
            listing=Listing(
                source="591",
                external_id=str(i),
                title=f"物件-{i}",
                price=24000 + i * 100,
                layout="2房1廳",
                area_ping=18.0,
                floor="3F/5F",
                city="台北市",
                district="中正區",
                address="館前路",
                lat=None,
                lng=None,
                url=f"https://rent.591.com.tw/{i}",
            ),
            commute=CommuteResult(15 + i, 3000, "公車", "2026-12-14T23:00:00Z"),
            is_new=(i < 3),
        )
        for i in range(5)
    ]
    stats = RunStats(
        scraped_count=50,
        matched_count=3,
        new_count=3,
        removed_count=4,
        active_total_count=5,
        api_calls=1,
    )

    summary_html = notifier.render_email_summary_html(items, stats)
    assert "物件-0" in summary_html
    assert "物件-1" in summary_html
    assert "物件-4" not in summary_html
    assert "📎 完整清單" in summary_html

    sent_msgs: list[EmailMessage] = []
    mock_smtp = MagicMock()
    mock_smtp.send_message.side_effect = lambda msg: sent_msgs.append(msg)
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_smtp

    with patch("src.notifier.smtplib.SMTP_SSL", return_value=mock_cm):
        assert notifier.send_daily_report(items, stats) is True

    assert len(sent_msgs) == 1
    msg = sent_msgs[0]
    assert "共 5 間有效物件" in msg["Subject"]
    assert "下架移除 4" in msg["Subject"]

    attachments = list(msg.iter_attachments())
    assert len(attachments) == 1
    att = attachments[0]
    assert att.get_filename().endswith(".html")
    att_html = att.get_content()
    assert "物件-4" in att_html
    assert "物件-0" in att_html


def test_report_html_includes_district_and_price_filter_controls() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        notification=NotificationConfig(priority_districts=["中山區"]),
    )
    notifier = GmailNotifier(cfg)
    items = [
        EvaluatedListing(
            listing=Listing(
                source="591",
                external_id="101",
                title="中山電梯兩房",
                price=25000,
                layout="2房1廳",
                area_ping=20.0,
                floor="5F/12F",
                city="台北市",
                district="中山區",
                address="南京東路",
                lat=None,
                lng=None,
                url="https://rent.591.com.tw/101",
                is_elevator=True,
            ),
            commute=CommuteResult(25, 8000, "捷運", "2026-12-15T23:00:00Z"),
        ),
        EvaluatedListing(
            listing=Listing(
                source="591",
                external_id="102",
                title="中正測試兩房",
                price=28000,
                layout="2房1廳",
                area_ping=19.0,
                floor="3F/5F",
                city="台北市",
                district="中正區",
                address="館前路",
                lat=None,
                lng=None,
                url="https://rent.591.com.tw/102",
            ),
            commute=CommuteResult(12, 1800, "公車", "2026-12-15T23:00:00Z"),
        ),
        EvaluatedListing(
            listing=Listing(
                source="591",
                external_id="103",
                title="汐止跳脫測試兩房",
                price=21500,
                layout="2房1廳",
                area_ping=18.0,
                floor="4F/8F",
                city="新北市",
                district='汐止<區>"x',
                address="大同路",
                lat=None,
                lng=None,
                url="https://rent.591.com.tw/103",
            ),
            commute=CommuteResult(20, 4000, "台鐵", "2026-12-15T23:00:00Z"),
        ),
    ]
    stats = RunStats(scraped_count=3, matched_count=3, active_total_count=3)

    report_html = notifier.render_report_html(items, stats)
    assert 'id="filter-bar"' in report_html
    assert 'data-district="中山區"' in report_html
    assert 'data-price="25000"' in report_html
    assert 'data-district="中正區"' in report_html
    assert 'data-price="28000"' in report_html
    assert "全部區域 (3)" in report_html
    assert "中山區 (1)" in report_html
    assert "中正區 (1)" in report_html
    assert report_html.index('data-district="中山區"') < report_html.index('data-district="中正區"')
    assert 'id="filter-min-price"' in report_html
    assert 'id="filter-max-price"' in report_html
    assert 'id="filter-reset"' in report_html
    assert "<script>" in report_html
    assert 'data-district="汐止<區>"x"' not in report_html
    assert "&lt;區&gt;&quot;x區" in report_html

    summary_html = notifier.render_email_summary_html(items, stats)
    assert 'id="filter-bar"' not in summary_html
    assert "<script>" not in summary_html


def test_empty_report_html_omits_filter_bar() -> None:
    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
    )
    notifier = GmailNotifier(cfg)
    empty_html = notifier.render_report_html([], RunStats())
    assert 'id="filter-bar"' not in empty_html
    assert "<script>" not in empty_html
    assert "今日沒有新的符合條件物件。" in empty_html


def test_report_html_includes_google_map_and_never_leaks_routes_key() -> None:
    import json
    import re

    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        secrets=SecretsConfig(google_maps_api_key="TEMP_KEY"),
    )
    notifier = GmailNotifier(cfg)
    items = [
        EvaluatedListing(
            listing=Listing(
                source="591",
                external_id="801",
                title="中山定位物件</script>測試",
                price=25000,
                layout="2房1廳",
                area_ping=20.0,
                floor="5F/12F",
                city="台北市",
                district="中山區",
                address="南京東路二段",
                lat=25.052112,
                lng=121.533111,
                url="https://rent.591.com.tw/801",
                is_elevator=True,
            ),
            commute=CommuteResult(20, 6000, "捷運", "2026-12-16T23:00:00Z"),
        ),
        EvaluatedListing(
            listing=Listing(
                source="591",
                external_id="802",
                title="無座標物件",
                price=24000,
                layout="2房1廳",
                area_ping=18.0,
                floor="3F/5F",
                city="台北市",
                district="中正區",
                address="館前路",
                lat=None,
                lng=None,
                url="https://rent.591.com.tw/802",
            ),
            commute=CommuteResult(15, 2000, "公車", "2026-12-16T23:00:00Z"),
        ),
    ]
    stats = RunStats(scraped_count=2, matched_count=2, active_total_count=2)

    default_html = notifier.render_report_html(items, stats)
    assert 'id="toggle-map-btn"' in default_html
    assert 'id="map-panel"' in default_html
    assert 'id="report-map"' in default_html
    assert 'id="report-map-data"' in default_html
    assert "gmp_git_agentskills_v1" in default_html
    assert "DEMO_MAP_ID" in default_html
    assert "AdvancedMarkerElement" in default_html
    assert "LatLngBounds" in default_html
    assert 'data-id="801"' in default_html
    assert 'class="listing-card lc' in default_html
    assert 'style="border:1px solid #e2e8f0;border-radius:10px;padding:16px;' not in default_html
    assert 'data-locate-id="801"' in default_html
    assert 'data-locate-id="802"' not in default_html
    assert "TEMP_KEY" not in default_html

    m = re.search(
        r'<script id="report-map-data" type="application/json">(.*?)</script>',
        default_html,
        re.S,
    )
    assert m is not None
    payload = json.loads(m.group(1).replace("<\\/", "</"))
    assert payload["embedKey"] == ""
    assert payload["listings"]["801"]["lat"] == 25.052112
    assert payload["listings"]["802"]["lat"] is None

    local_html = notifier.render_report_html(items, stats, embed_map_key="TEMP_KEY")
    assert '"embedKey":"TEMP_KEY"' in local_html

    summary_html = notifier.render_email_summary_html(items, stats)
    assert 'id="map-panel"' not in summary_html
    assert "report-map-data" not in summary_html
    assert "TEMP_KEY" not in summary_html
    assert "border-radius:10px;padding:16px;" in summary_html

    fallback_secrets = SecretsConfig(google_maps_api_key="TEMP_KEY")
    assert fallback_secrets.effective_maps_js_api_key == "TEMP_KEY"
    override_secrets = SecretsConfig(
        google_maps_api_key="",
        google_maps_js_api_key="TEMP_KEY",
    )
    assert override_secrets.effective_maps_js_api_key == "TEMP_KEY"


def test_send_email_retries_transient_disconnect_and_uses_extended_timeout() -> None:
    import smtplib

    import pytest

    cfg = AppConfig(
        base_dir=Path("."),
        db_path=Path("data/rentals.db"),
        log_dir=Path("logs"),
        secrets=SecretsConfig(
            gmail_address="sender@example.com",
            gmail_app_password="TEMP_KEY",
            notify_email_to="to@example.com",
        ),
    )
    notifier = GmailNotifier(cfg)

    mock_smtp = MagicMock()
    mock_smtp.send_message.side_effect = [
        smtplib.SMTPServerDisconnected("Server not connected"),
        None,
    ]
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_smtp

    with (
        patch("src.notifier.smtplib.SMTP_SSL", return_value=mock_cm) as mock_ssl,
        patch("src.notifier.time.sleep") as mock_sleep,
    ):
        notifier._send_email(subject="Test", text_body="Body")

    assert mock_ssl.call_count == 2
    assert all(call.kwargs.get("timeout") == 180 for call in mock_ssl.call_args_list)
    mock_sleep.assert_called_once_with(3)

    mock_smtp_auth = MagicMock()
    mock_smtp_auth.login.side_effect = smtplib.SMTPAuthenticationError(535, b"Bad credentials")
    mock_cm_auth = MagicMock()
    mock_cm_auth.__enter__.return_value = mock_smtp_auth

    with (
        patch("src.notifier.smtplib.SMTP_SSL", return_value=mock_cm_auth) as mock_ssl_auth,
        patch("src.notifier.time.sleep") as mock_sleep_auth,
    ):
        with pytest.raises(smtplib.SMTPAuthenticationError):
            notifier._send_email(subject="Test", text_body="Body")

    assert mock_ssl_auth.call_count == 1
    mock_sleep_auth.assert_not_called()
