# 591 自動租屋搜尋、大眾運輸通勤篩選與互動地圖報表工具

本工具可在 Windows 本機每日自動抓取 **591 租屋網** 物件，結合 **Google Maps Routes API** 試算平日早晨搭乘大眾運輸（捷運、公車、台鐵等）前往指定目的地的真實通勤時間，自動過濾頂樓加蓋／地下室／下架舊物件，並透過 **Gmail** 寄送防截斷的每日摘要信與夾帶**行政區／租金篩選 + Google Maps 互動定位地圖**的完整 HTML 報表。

---

## 一、核心功能特色

1. **雙軌搜尋架構（整層兩房 + 一房套房支線）**
   - **主線（`config.yaml`）**：預設搜尋整層住家 2 房（月租金 NT\$ 20,000 ～ 30,000）。
   - **套房支線（`config.suite.yaml`）**：同時涵蓋獨立套房（`kind=2`）、整層 1 房（`kind=1, layout=1`）與分租套房（`kind=3`），月租金 NT\$ 20,000 以下，並自動排除雅房與共用衛浴物件。
2. **雙重排除頂樓加蓋與精準識別電梯大廈**
   - **排除頂加／地下室**：同時啟用 591 查詢參數 `other=not_cover` 與本地標題、樓層、標籤關鍵字過濾（`頂加`、`頂樓加蓋`、`加蓋`、`地下室`、`B1`）。
   - **官方電梯大廈識別**：採用兩階段抓取（先抓 591 官方 `shape=2` 電梯大樓分類並標記，再抓一般清單去重合併），避免將高樓層無電梯老公寓誤判為電梯大樓；若標題或標籤註明「無電梯／爬樓梯」亦自動降為非電梯物件。
3. **平日早晨大眾運輸通勤篩選 + 30 天本地快取**
   - 自動計算下一個平日（週一～週五）指定出發時間（預設 `07:00`）以 `TRANSIT` 模式抵達目標地點的預估通勤時間與轉乘摘要（例如：`步行4分 → 板南線(XX站→YY站) → 步行3分`）。
   - 內建直線距離預篩（Haversine）與 SQLite `commute_cache`（預設快取 30 天），相同路段／座標不重複消耗 API 額度。
4. **跨軌共用美西時間（PT）每日 API 配額與主線保留額度**
   - 對齊 Google Cloud 每日配額重置時區（美西太平洋時間 `UTC-8` 午夜，即台灣時間 `16:00`）統計當日呼叫量。
   - 支援 `reserve_for_priority_source` 與 `reserve_daily_api_calls`：在主線當日尚未成功完成前，為 2 房主線保留專屬配額；若遇 `HTTP 429` / `RESOURCE_EXHAUSTED` 會優雅停查未快取物件並照常寄出當日報表。
5. **舊物件自動下架清理、新物件 `NEW` 與降價追蹤**
   - 每次執行會以多執行緒 `HTTP HEAD` 巡檢資料庫中既有有效物件，若 591 回傳 `404` 或 `410`（已下架／成交）即自動自資料庫移除。
   - 當日新進榜物件自動標上醒目紅色 `NEW` 標籤；若曾通知過的物件調降租金，會重新標記「降價（原 \$XX,XXX）」提醒。
   - 排序優先順序：**優先關注行政區** → **電梯大廈** → **通勤時間由短至長** → **月租金由低至高**。
6. **防截斷 Gmail 摘要信 + 互動式完整 HTML 報表附件**
   - **信件內文**：僅保留統計摘要與最新精選前 N 筆預覽（體積 `< 35 KB`，避免觸發 Gmail 單封信內文 `102 KB` 裁切機制）。
   - **完整 HTML 附件（與本機預覽檔）**：列出目前資料庫中所有有效物件，內建純前端互動功能：
     - **行政區複選按鈕**：依各區物件數自動排序並即時顯示筆數，支援單選或多區同時比較。
     - **月租金區間即時過濾**：輸入最低／最高租金即時篩選並自動隱藏空白分區。
     - **Google Maps 互動地圖**：點擊「🗺️ 在 Google 地圖顯示篩選物件」才延遲載入地圖（不看地圖零耗量），使用 `AdvancedMarkerElement` 標記所有篩選結果與通勤目的地、同地址多筆物件自動聚合顯示、點擊標記彈出資訊卡與外部 Google 地圖連結，每張卡片亦提供「📍 地圖定位」一鍵跳轉。
     - **金鑰安全隔離**：Gmail 寄出的 HTML 附件**絕不內嵌**後端 API Key（可於瀏覽器輸入一次存在 `localStorage`）；本機預覽檔則可自動帶入 `.env` 金鑰免重複輸入。

---

## 二、專案目錄結構

```text
591-rent-finder/
├── config.yaml                  # 主線設定檔（預設：2 房整層住家）
├── config.suite.yaml            # 支線設定檔（預設：1 房／獨立與分租套房，排除雅房）
├── .env.example                 # 環境變數與金鑰範本（API Key 皆為 "TEMP_KEY"）
├── .gitignore                   # 排除 .env、.venv、data/、logs/ 與本地 HTML 報表
├── requirements.txt             # Python 套件相依清單
├── scripts/
│   ├── run_daily.bat            # Windows 排程批次檔（依序執行主線與套房支線）
│   └── setup_task.ps1           # 一鍵註冊／移除 Windows 工作排程器 PowerShell 腳本
├── src/
│   ├── main.py                  # CLI 入口與完整抓取 → 篩選 → 通勤 → 下架清理 → 寄信流程
│   ├── config.py                # YAML 與 .env 載入驗證、個人偏好覆寫與優先行政區自動分頁
│   ├── models.py                # Listing / CommuteResult / EvaluatedListing / RunStats 資料模型
│   ├── filters.py               # 租金、房型、頂加／關鍵字、行政區與直線距離過濾邏輯
│   ├── commute.py               # Google Routes API (TRANSIT) 呼叫、路線摘要解析與配額守門員
│   ├── storage.py               # SQLite 儲存層（物件狀態、通勤快取、PT 配額統計、執行紀錄）
│   ├── notifier.py              # Gmail SMTP 寄信（含逾時重試）與互動篩選／Google Maps HTML 報表產生器
│   └── scrapers/
│       ├── base.py              # 爬蟲抽象介面
│       └── house591.py          # 591 SSR 列表解析、shape=2 電梯標記、下架巡檢與物件頁經緯度擷取
└── tests/                       # pytest 單元測試套件（通勤、過濾、591 解析、報表與地圖、資料庫遷移）
```

> 執行期產生的 `data/`（SQLite 資料庫與本地預覽 HTML）及 `logs/`（執行日誌）皆已列入 `.gitignore`，不會上傳至版控。

---

## 三、環境需求與安裝

1. **系統需求**：Windows 10 / 11（排程腳本針對 Windows Task Scheduler 設計；核心 Python 程式本身跨平台），Python **3.11 以上**。
2. **建立虛擬環境並安裝相依套件**：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

---

## 四、金鑰準備與 `.env` 個人化設定

所有 API 金鑰、個人信箱、通勤終點、優先行政區與本機自訂路徑皆集中管理於專案根目錄的 **`.env`** 檔案（不進 Git 版控）。

### 1. 建立 `.env`

將 `.env.example` 複製為 `.env`：

```powershell
Copy-Item .env.example .env
```

`.env` 設定範例（請將 `"TEMP_KEY"` 替換為你自己的實際金鑰）：

```ini
# Google Maps API Keys
GOOGLE_MAPS_API_KEY="TEMP_KEY"
GOOGLE_MAPS_JS_API_KEY="TEMP_KEY"

# Gmail SMTP Notification
GMAIL_ADDRESS="your_email@gmail.com"
GMAIL_APP_PASSWORD="TEMP_KEY"
NOTIFY_EMAIL_TO="your_email@gmail.com"

# Personal Commute & Priority District Overrides (覆寫 config.yaml 預設值)
COMMUTE_DESTINATION_NAME="台北車站"
COMMUTE_DESTINATION_LAT="25.0478"
COMMUTE_DESTINATION_LNG="121.5170"
PRIORITY_DISTRICTS="中山區"

# Optional Local Path Overrides for scripts/run_daily.bat
# PROJECT_DIR="C:\path\to\591-rent-finder"
# PYTHON_EXE="C:\path\to\591-rent-finder\.venv\Scripts\python.exe"
```

### 2. 各欄位說明與金鑰取得方式

| 變數名稱 | 必填 | 說明 |
| :--- | :---: | :--- |
| `GOOGLE_MAPS_API_KEY` | 是 | 供後端呼叫 **Google Routes API** 試算大眾運輸通勤時間；若未另填 `GOOGLE_MAPS_JS_API_KEY`，本機預覽 HTML 地圖也會自動沿用此組 Key。請於 Google Cloud Console 啟用 **Routes API**（及 **Maps JavaScript API**）。 |
| `GOOGLE_MAPS_JS_API_KEY` | 選填 | 專供本機 HTML 報表載入互動式 Google 地圖的前端 Key（也可填入免綁卡的 Google Maps Demo Key）；留空時自動回退使用 `GOOGLE_MAPS_API_KEY`。 |
| `GMAIL_ADDRESS` | 是 | 寄件使用的 Gmail 信箱帳號。 |
| `GMAIL_APP_PASSWORD` | 是 | Google 帳號開啟「兩步驟驗證」後，於「Google 帳戶 → 安全性 → 應用程式密碼」產生的 16 位應用程式密碼（去掉空格）。 |
| `NOTIFY_EMAIL_TO` | 選填 | 接收每日報表的信箱（可填多個或與寄件信箱相同；留空預設寄給 `GMAIL_ADDRESS`）。 |
| `COMMUTE_DESTINATION_NAME` | 選填 | 個人通勤目的地顯示名稱（覆寫 YAML 中的 `commute.destination_name`）。 |
| `COMMUTE_DESTINATION_LAT` / `LNG` | 選填 | 個人通勤目的地之緯度與經度（覆寫 YAML 中的 `destination_lat` / `destination_lng`）。 |
| `PRIORITY_DISTRICTS` | 選填 | 優先置頂顯示的行政區（多區可用逗號分隔，如 `"中山區,大安區"`）；若包含新北市行政區，程式會自動將該區 591 section 獨立排至最前面抓取，避免被大區分頁上限截斷。 |
| `PROJECT_DIR` / `PYTHON_EXE` | 選填 | 供 `scripts/run_daily.bat` 覆寫專案目錄與 Python 執行檔路徑；未設定時自動以批次檔所在專案根目錄與 `.venv\Scripts\python.exe` 執行。 |

---

## 五、YAML 設定檔說明（`config.yaml` / `config.suite.yaml`）

- **`search`**：
  - `profile`：資料來源識別後綴（主線留空為 `"591"`；套房設 `"suite"` 為 `"591_suite"`，兩者在同一個 SQLite 內獨立追蹤物件狀態、共用路線快取與 API 配額）。
  - `min_price` / `max_price`：月租金上下限（NT\$）。
  - `layout` / `kind` / `kinds`：房數與 591 租屋類型（`1`=整層住家、`2`=獨立套房、`3`=分租套房）。
  - `max_pages_per_region`：每個地區／類型每次最多往後抓取的頁數（遇到整頁非置頂物件皆已處理過時會自動提前停抓）。
- **`regions`**：設定搜尋縣市（`region_id: 1` 台北市、`region_id: 3` 新北市）、591 `sections` 代碼與 `allowed_districts` 白名單。
- **`filters`**：`exclude_rooftop` 與自訂排除關鍵字清單 `exclude_keywords`。
- **`commute`**：平日出發時間（`departure_hour` / `departure_minute`）、最大可接受通勤分鐘數 `max_minutes`、直線距離上限 `max_straight_line_km`、快取天數 `cache_ttl_days`、每日共用 API 上限 `max_daily_api_calls` 與主線保留額度 `reserve_daily_api_calls`。
- **`notification`**：`prefer_elevator`（電梯大廈優先排序）、`report_name`（信件主旨標籤如 `[2房整層]`）、`preview_filename`（本機預覽 HTML 檔名）與 `inline_preview_limit`（信件內文摘要筆數上限）。

---

## 六、CLI 指令參考與手動測試

在專案根目錄下執行：

```powershell
# 1. 測試 Gmail SMTP 應用程式密碼是否可正常寄信
.\.venv\Scripts\python.exe -m src.main --test-email

# 2. 測試單一地址在平日出發時段至設定目的地的大眾運輸通勤時間
.\.venv\Scripts\python.exe -m src.main --test-commute "台北市信義區忠孝東路五段"

# 3. Dry-Run 試跑（每個區域抓 1 頁、不寄信、不寫入已通知狀態，僅產出 data/last_report.html 預覽）
.\.venv\Scripts\python.exe -m src.main --dry-run --max-pages 1

# 4. 正式執行主線（2 房整層）或套房支線（1 房套房）
.\.venv\Scripts\python.exe -m src.main --config config.yaml
.\.venv\Scripts\python.exe -m src.main --config config.suite.yaml

# 5. 從 591 免費回補資料庫既有有效物件的經緯度，並重新產生本地互動地圖 HTML（不耗 Google API、不寄信）
.\.venv\Scripts\python.exe -m src.main --config config.yaml --backfill-coords
.\.venv\Scripts\python.exe -m src.main --config config.suite.yaml --backfill-coords

# 6. 不重抓網頁，直接從本地資料庫重新排序並重寄一次完整報表
.\.venv\Scripts\python.exe -m src.main --config config.yaml --resend-today
```

其他常用旗標：
- `--skip-commute`：跳過 Google Routes API 通勤試算（適合尚未設定 API Key 時測試爬蟲與過濾器）。
- `--no-email`：正常抓取、試算通勤並寫入資料庫，但本次不寄出信件。
- `--skip-delist-check`：跳過舊物件 `HTTP HEAD` 下架巡檢以加快單次重跑速度。

---

## 七、設定 Windows 每日自動排程

確認手動測試正常後，可透過 PowerShell 一鍵註冊 Windows 工作排程器（預設每日 `08:30` 自動呼叫 `scripts\run_daily.bat`，依序執行 `config.yaml` 與 `config.suite.yaml`；若排程時間電腦關機，下次開機登入後會自動補跑）：

```powershell
# 註冊每日 08:30 自動排程
powershell -ExecutionPolicy Bypass -File .\scripts\setup_task.ps1 -Time "08:30"

# 檢查排程狀態
Get-ScheduledTask -TaskName "RentFinderDaily"

# 移除排程
powershell -ExecutionPolicy Bypass -File .\scripts\setup_task.ps1 -Remove
```

排程輸出與執行日誌會記錄於本機 `logs\rent_finder.log` 與 `logs\task_scheduler.log`。

---

## 八、執行單元測試

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

## 九、安全與隱私注意事項

- **切勿提交 `.env` 或本地報表**：`.env` 內含真實 API 金鑰、Gmail 應用程式密碼與個人通勤地點；本機產生的 `data/last_report*.html` 亦會內嵌地圖 JS Key 方便本機瀏覽，請勿將這兩類檔案公開分享或強制加入 Git。
- **Google Cloud API Key 權限控管**：建議於 Google Cloud Console 將 API Key 限制為僅允許呼叫 **Routes API** 與 **Maps JavaScript API**，並設定每月預算快訊以防額度異常消耗。
