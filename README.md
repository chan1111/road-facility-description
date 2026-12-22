# 路口街景描述系統（intersection_describer）

輸入台灣的岔路口名稱，自動取得該路口各進場方向的 Google 街景，交由 Gemini 多模態模型判讀，輸出結構化資料（`result.json`）與繁體中文現況描述報告（`report.md`），供交通工程與道安審查人員快速掌握路口現況。

報告性質為**現況描述**：只記錄影像中可見的事實，不評判缺失、不提改善建議。

## 安裝

需要 Python 3.11 以上。

```powershell
pip install -e .            # 執行
pip install -e ".[mcp]"     # 加上 MCP server
pip install -e ".[dev]"     # 含測試套件（含 MCP SDK 2.x）
```

## 環境變數

| 變數 | 必要 | 說明 |
|---|---|---|
| `GEMINI_API_KEY` | 是 | Gemini API 金鑰 |
| `GOOGLE_MAPS_API_KEY` | 是 | Google Maps Platform 金鑰，需啟用 Geocoding API、Street View Static API |
| `GEMINI_MODEL` | 否 | 預設 `gemini-3.5-flash` |
| `TDX_CLIENT_ID`、`TDX_CLIENT_SECRET` | 否 | TDX 運輸資料流通服務金鑰；未設定時略過車輛偵測器（VD）與 CCTV 查詢 |
| `INTERSECTION_DESCRIBER_DATA_DIR` | 否 | 本機資料目錄（事故資料庫、快取、MCP 執行結果），預設 `./data` |

缺少必要變數時，程式啟動即報錯，並說明缺少哪一個。

### 申請 TDX 金鑰

1. 到 [TDX 運輸資料流通服務](https://tdx.transportdata.tw/) 註冊會員，完成 Email 驗證，並等待管理員審核。
2. 登入後，在「會員中心 → 資料服務 → API 金鑰」取得 Client Id 與 Client Secret（最多可建立 3 組）。
3. 設定環境變數：`[Environment]::SetEnvironmentVariable("TDX_CLIENT_ID", "...", "User")`，Secret 同理。設定後要重新啟動終端機或 Cursor 才會生效。

Access token 會快取在記憶體與 `data/cache/tdx/`，過期前 60 秒才換新，因為 token endpoint 每個 IP 每分鐘最多只能呼叫 20 次。

## 使用方式

```powershell
python -m intersection_describer "高雄市四維三路與林森二路路口" [--headings auto|4|8] [--pick N] [--out ./output] [--save-images]
```

| 參數 | 說明 |
|---|---|
| `--headings auto` | 預設值。從 OpenStreetMap 取得路口各路段的方位作為拍攝方向，可正確處理 T 字、五岔、斜交路口；查不到時退回 0/90/180/270 |
| `--headings 4` / `8` | 固定 4 或 8 個方位，並盡量對應 OSM 道路名稱 |
| `--pick N` | Geocoding 有多個候選時，指定採用第 N 筆。程式不會自行猜測，會列出前 3 筆候選讓你選。若唯一結果不是路口（例如公車站、地標）或只是概略位置（`APPROXIMATE`），也會停下來，需加 `--pick 1` 明確確認 |
| `--out DIR` | 輸出目錄，產出 `result.json`、`report.md`、`run.log`（同一目錄會被覆寫） |
| `--views full` | 預設值。每個方向用 3 張影像：路口中心朝外、上游進場視角、進場號誌特寫 |
| `--views center` | 每個方向只用路口中心朝外 1 張（較省配額，但號誌與進場車道多半無法判讀） |
| `--views detail` | full 再加 2 張號誌細部特寫（fov 25°、pitch +12°，偏左／偏右各 10°），用來辨識燈頭、倒數計時器與行人號誌；每個方向多送 2 張影像，Gemini token 用量較高 |
| `--save-images` | 另存街景影像到 `DIR/images/`（請先閱讀下方「內容快取限制」） |
| `--no-opendata` | 不查詢公開資料（事故、號誌、科技執法、VD／CCTV） |
| `--no-cache` | 不使用 Geocoding／Overpass／開放資料的磁碟快取 |
| `-v` | 輸出除錯 log |

Exit code：`0` 成功；`1` 可預期的錯誤（查無地點、名稱模糊、查無街景、API 錯誤）；`2` 缺少環境變數；`3` 部分方向判讀失敗（報告仍會產出）。

## 處理流程

```mermaid
flowchart LR
  geo[Geocoding] --> osm[Overpass 路段方位]
  osm --> meta[Street View Metadata]
  meta --> img[Street View Static 各方向影像]
  meta --> od["公開資料（事故／號誌／科技執法／VD／CCTV）"]
  img --> gem["Gemini 各方向判讀（並行）"]
  gem --> agg[Gemini 彙整]
  agg --> cmp[與公開資料比對]
  od --> cmp
  cmp --> out["result.json + report.md"]
```

主流程在 `pipeline.run_pipeline()`，CLI 與 MCP server 共用，以 `progress(step, total, message)` 回呼回報 7 個步驟的進度。

1. **路口解析**（`region=tw`、`language=zh-TW`），依序嘗試，取第一個得到「路口」的結果：
   1. 原始名稱送 Geocoding。Google 對「XX路與YY路口」常回傳同名的捷運站、公車站或學校，這類結果不採用。
   2. 把名稱拆成「縣市＋行政區＋A路＋B路」，改以 Google 的路口格式「A路 & B路」查詢。
   3. 仍找不到時，用 OSM 在該縣市（有寫行政區則限該區）內找名稱為 A、B（可接「X段」，不含巷弄，「台／臺」視為相同）的道路實際交會點；同一路口的多個交會節點會合併。找到多處時列出候選，用 `--pick` 指定。
   
   驗證座標位於台灣範圍內，並記錄精確度（`location_type`；OSM 結果記為 `OSM_NODE`）。名稱沒有縣市時無法做第 3 步，錯誤訊息會提示加上縣市。
2. **OSM 路口方位**：從 Overpass API 取得附近道路，找出最接近查詢座標的路口節點群（可處理雙向分離道路的多個交會點）。以路口中心為圓心，計算各道路與圓周的交點，得到每個路段的方位；同名且方向相近的路段會合併為一個方向。
3. **街景**：先呼叫 Metadata API（不計費）查詢 30m 半徑，查無時改用 50m，取得 `pano_id`、拍攝日期與實際座標；之後以固定的 `pano_id` 取得各方向影像（640x640、fov 90、pitch 0，參數集中在 `config.py`）。只採用 Google 官方街景（版權為「© Google」）：捷運站等路口最近的 pano 常是使用者上傳的室內環景，`source=outdoor` 也擋不掉，此時會在周圍 12 m、25 m 的 8 個方位改找官方街景。
4. **Gemini 判讀**：每個方向呼叫一次（該方向的 1–5 張影像加上 metadata），使用 Pydantic `response_schema` 取得結構化輸出。全部方向完成後，再做一次「只根據 JSON」的彙整呼叫，並列出各方向間不一致之處。
5. **輸出**：產出 `result.json` 與 `report.md`。

### 每個方向的影像（視角）

| 視角 | 位置與方向 | 主要用途 |
|---|---|---|
| 路口中心朝外 | 路口中央的 pano，朝該路段看（heading 依 OSM 路段方位，並依 pano 實際位置校正） | 出口車道、中央分隔島、快慢分隔島、人行道、轉角 |
| 進場視角 | 該路段上游約 35 m 的另一個 pano，面向路口（駕駛人視角） | 進場車道、導向箭頭、停止線、機車待轉區、面向本方向的號誌與標誌 |
| 進場號誌特寫 | 同上 pano，fov 45°、pitch +8° | 號誌燈面、倒數計時、左轉箭頭燈、行人號誌、標誌文字 |

只用路口中心一張影像時，面向該方向車流的號誌在鏡頭背後（路口對角），進場車道也在鏡頭後方，畫面遠處的號誌通常是下一個路口的。這是早期版本「無法判讀」偏多的主因，因此預設加上進場視角。找不到合適的上游 pano（距路口不足 15 m、偏離路段超過 35°、或與路口中心同一個 pano）時，該方向只用路口中心影像，報告會註明。

### 車道與寬度

- 每個方向逐條列出進場車道（駕駛人面向路口由左至右）：車道類型、依導向箭頭的動線、寬度推估。
- 另有出口車道數、快慢車道分隔方式與分隔島寬度、中央分隔島寬度、路段總寬。
- 寬度由 Gemini 依畫面中的參考物（車道線段長約 4 m、小客車寬約 1.8 m）比例推估，報告一律標「推估」，不是實測值。
- OpenStreetMap 的車道標籤（`lanes`、`turn:lanes`、`width`、`oneway` 等）另列為「OSM 車道標籤（參考）」，不提供給 Gemini，避免影像判讀被外部資料影響。

## 報告內容（report.md）

1. 路口基本資料：名稱、座標、Geocoding 精確度、街景拍攝日期，並註明街景可能與現況有落差
2. 路口整體概述
3. 各方向詳述（依方位排序）
4. 無法判讀與需現地確認事項：各方向間的不一致、影像判讀與公開資料不一致、無法判讀項目的公開資料參照
5. 資料來源與參數：`pano_id`、heading、fov、pitch、模型名稱、產生時間、可重現的街景連結

附錄「公開資料參照」：路口周邊事故統計、號誌位置與科技執法設備、鄰近車輛偵測器與 CCTV，並列出各資料集的提供機關、資料時間與授權。

## 台灣公開交通資料

| 資料 | 來源 | 取得方式 | 更新頻率 |
|---|---|---|---|
| A1 類交通事故（當年度） | 警政署，[data.gov.tw 12818](https://data.gov.tw/dataset/12818) | `sync accidents` 匯入本機 SQLite | 不定期 |
| A2 類交通事故（當年度，每月 ZIP） | 警政署，[data.gov.tw 13139](https://data.gov.tw/dataset/13139) | 同上 | 每半個月 |
| 114 年傷亡道路交通事故 | 警政署，[data.gov.tw 177136](https://data.gov.tw/dataset/177136) | 同上 | 年度 |
| 臺北市號誌位置 | 臺北市交工處，[data.gov.tw 121890](https://data.gov.tw/dataset/121890) | 查詢時自動下載，快取 7 天 | 不定期 |
| 臺北市科技執法設備 | 臺北市警察局交通警察大隊，[data.gov.tw 135957](https://data.gov.tw/dataset/135957) | 同上 | 不定期 |
| 高雄市路口科技執法設備 | 高雄市警察局，[data.gov.tw 166873](https://data.gov.tw/dataset/166873) | 同上 | 不定期 |
| 車輛偵測器（VD）與即時路況、CCTV | 交通部 [TDX](https://tdx.transportdata.tw/) | 需 TDX 金鑰；全市清單快取 1 天，即時資料每次查詢 | 即時 |

上列 data.gov.tw 資料皆依「政府資料開放授權條款-第1版」提供；TDX 資料依 TDX 服務條款。下載網址透過 data.gov.tw 資料集 API 動態取得，資料集更換檔案時不需修改程式。

```powershell
python -m intersection_describer.opendata sync accidents             # 預設 a1、a2、114，約 2–3 分鐘、72 萬件
python -m intersection_describer.opendata sync accidents --datasets a1,a2
python -m intersection_describer.opendata sync accidents --dataset-id <其他年度資料集 ID>
python -m intersection_describer.opendata sync city                  # 預先下載縣市號誌／科技執法
python -m intersection_describer.opendata status
python -m intersection_describer.opendata query 25.0418 121.5437 --radius 50
```

- **事故統計**：原始資料一列是一位當事者，匯入時以「日期＋時間＋經緯度＋地點」合併為一筆案件。查詢路口中心半徑 50 m 內的案件，依年度、所在路段（依事故點相對路口中心的方位對應到最近的路段，15 m 內歸為路口範圍內）、事故類型、車種、時段、光線、主要肇因統計。
- **事故統計僅為公開資料彙整，不是評估結論**：報告只列件數與人數，不評論路口安全與否。事故座標是警方紀錄位置，可能有誤差。
- **號誌與科技執法**：目前登錄臺北市（號誌、科技執法）與高雄市（科技執法）。各縣市格式不一，要擴充其他縣市時，在 `opendata/city_signals.py` 的 `SOURCES` 加一筆並設定欄位對應即可。
- **與影像比對**：影像判讀為「無號誌」，但市府資料在路口 40 m 內有號誌點；或影像未見執法設備，但資料在 60 m 內列有設備時，會列在第 4 章「影像判讀與公開資料不一致」。影像判讀為「無法判讀」的號誌與科技執法項目，會在「無法判讀項目的公開資料參照」列出對應紀錄，但影像判讀結果維持不變。
- 公開資料**不會提供給 Gemini**，避免影像判讀被外部資料影響。
- TDX 的縣市 VD／CCTV API 不支援空間過濾，因此先取全市清單，再在本機依距離（預設 300 m）篩選。各縣市涵蓋範圍不同（例如新北市沒有縣市 VD），涵蓋情形會列在報告中。

## MCP Server

共有 4 個 stdio MCP server（MCP Python SDK 2.x 的 `MCPServer`，也相容 1.x 的 `FastMCP`），都是同一個函式庫的薄包裝，每個 server 只會讀取自己需要的金鑰：

| Server | 啟動模組 | 需要的金鑰 | 工具 |
|---|---|---|---|
| `tw-road-geo` | `intersection_describer.mcp.geo` | Maps | `resolve_intersection`、`get_intersection_legs`、`search_osm_intersections` |
| `tw-streetview` | `intersection_describer.mcp.streetview` | Maps | `get_pano_metadata`、`find_approach_pano`、`get_streetview_image`（影像只在記憶體中回傳，不寫入磁碟） |
| `tw-traffic-opendata` | `intersection_describer.mcp.opendata` | TDX（選用） | `query_accidents`、`get_city_signal_info`、`get_enforcement_devices`、`get_nearby_vd`、`get_nearby_cctv`、`opendata_status` |
| `intersection-describer` | `intersection_describer.mcp.describer` | Gemini、Maps（TDX 選用） | `describe_intersection`（以 MCP progress 回報 7 個步驟）、`render_report`；resource `result://latest` |

- 專案內的 [.cursor/mcp.json](.cursor/mcp.json) 已設定好這 4 個 server，金鑰以 `${env:...}` 從環境變數讀取，不寫在檔案中。在 Cursor 的 MCP 設定頁啟用即可使用。
- 路口名稱有多個候選時，`resolve_intersection` 與 `describe_intersection` 會回傳 `status: ambiguous` 和候選清單，由使用者指定 `pick`，不會自行猜測。
- 缺少金鑰時 server 仍會啟動並列出工具，呼叫時才回報缺少哪個變數。所有錯誤訊息都會遮蔽金鑰，log 一律寫到 stderr，不會干擾 stdio 協定。
- `describe_intersection` 的結果存在 `data/runs/<路口>_<時間>/`，也可以用 `out_dir` 指定。一次約需 1.5–4 分鐘。

## Google Maps Platform 內容快取限制

依 [Google Maps Platform 服務條款](https://cloud.google.com/maps-platform/terms)，Street View 影像等「Google Maps 內容」原則上不得預先擷取、快取或儲存（條款中另有允許的例外）。因此本工具**預設不儲存街景圖檔**，`result.json` 只保存 `pano_id`、heading、fov、pitch、影像尺寸與拍攝日期，可隨時以相同參數重新取得同一張影像（報告中也附有不含金鑰的 Google 地圖街景連結）。

`--save-images` 只適合短期檢視或除錯用途；存下的圖檔請勿長期保存或再散布，使用前請自行確認符合條款。

## OpenStreetMap / Overpass

- 路段方位資料來自 © OpenStreetMap contributors，授權為 ODbL。
- 本工具使用公共 Overpass 端點（`config.OVERPASS_URLS`），每次執行只查詢一次，並帶有 User-Agent。請勿大量批次執行；如有大量需求，請自架 Overpass。
- 兩個 Overpass 端點都失敗時，方向會退回固定的 0/90/180/270，報告中會註明。

## 可靠性與安全

- 外部 API（Geocoding、Street View、Overpass、Gemini）遇到連線錯誤、429 或 5xx 時，以指數退避重試，最多 3 次；Gemini 輸出不符 schema 時重試 1 次。
- Gemini 呼叫以 `asyncio` 並行，並以 Semaphore 限制同時請求數（`config.GEMINI_CONCURRENCY`）。
- HTTPS 驗證使用作業系統憑證庫（`truststore`），在有 TLS 檢查的企業網路中也能連線。
- log 會同時輸出到 stderr 與 `run.log`，所有 `key=...` 參數與已知金鑰值都會遮蔽為 `***`。
- 模型標為「無法判讀」但未列入 `uncertainties` 的欄位，程式會依欄位代碼自動補列，確保報告第 4 章完整。
- 影像以 Gemini `media_resolution=HIGH` 送出，以利辨識遠處號誌與標誌文字。
- 閃光號誌運作狀態無法由靜態影像判斷，填「不適用（靜態影像）」，統一列在需現地確認事項，不逐方向計入無法判讀。

## 快取

快取存放在 `data/cache/`，可用 `--no-cache` 關閉。快取鍵不含任何金鑰。

| 項目 | 期限 | 說明 |
|---|---|---|
| Geocoding 結果 | 30 天 | Google Maps Platform 條款允許座標最多暫存 30 天 |
| Overpass 回應 | 7 天 | 減輕公共 Overpass 伺服器負擔；同一路口再次查詢時不必再等 30–40 秒 |
| 縣市號誌／科技執法 | 7 天 | |
| TDX VD／CCTV 清單 | 1 天 | 即時路況每次重新查詢 |
| 街景影像 | 不快取 | 只保存 `pano_id` 等參數 |

## 評測

`scripts/eval.py` 會統計各路口的無法判讀件數（含各欄位分布）、各方向間的不一致、與公開資料的不一致、事故件數、耗時與 Gemini token 用量，輸出到 `eval/<label>/summary.csv` 與 `fields.csv`，方便比較修改 prompt 或視角前後的差異：

```powershell
python scripts/eval.py --label baseline                   # 重跑預設 6 個路口
python scripts/eval.py --label detail --views detail
python scripts/eval.py --label old --from-results runs    # 只讀既有 result.json，不呼叫 API
```

## 測試

```powershell
python -m pytest
```

所有外部 API 都已 mock（`respx`、假的 genai client、MCP 記憶體內 client），不會消耗任何配額。

## 專案結構

```
intersection_describer/
  cli.py           命令列
  pipeline.py      主流程（CLI 與 MCP 共用）
  config.py        參數、環境變數、log 遮蔽
  cache.py         磁碟快取（TTL）
  geocode.py       Geocoding 與候選地點選擇
  osm.py           Overpass 查詢與路段方位計算
  streetview.py    Street View Metadata／Static API
  describe.py      Gemini 各方向判讀與彙整
  prompts.py       繁體中文提示詞
  schemas.py       Pydantic schema
  report.py        result.json／report.md 輸出
  http_utils.py    HTTP 重試
  opendata/        公開資料：accidents（A1/A2）、city_signals（號誌、科技執法）、tdx（VD、CCTV）、collect（彙整與比對）
  mcp/             MCP server：geo、streetview、opendata、describer
scripts/eval.py    評測
tests/             單元測試
```
