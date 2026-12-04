## Context

- `GoogleAPI.search_nearby_coffee_shops(address=None, lat=None, lng=None)`（`integrations/google/api.py`）：地址先經 Geocoding 轉座標，再呼叫舊版 Nearby Search（`radius=100`、`type=cafe`、`keyword=咖啡店`），以貝葉斯加權評分排序取前 10 筆，回傳 `[{place_id, name, rating, weighted_rating}]`。結果以 `make_key('nearby', f'{lat:.4f},{lng:.4f}')` 快取 24 小時。
- 呼叫端：`event_handlers.py` 地址搜尋（`WAITING_ADDRESS`）、分享位置（`handle_location_message`），`postback_actions.py` 搜尋歷史重查。三者皆把結果交給 `LineMessageBuilder.send_shop_result`。
- `send_shop_result` 多筆分支（2–10 筆）：
  1. `Cafe.objects.filter(place_id__in=...)` 批次查 DB
  2. 過期店家以 `_refresh_stale_cafes_concurrently` 平行同步刷新
  3. **for 迴圈依序**處理每間店：DB 有 → `to_dict()`；DB 沒有 → `_get_or_create_shop_info`（Places Detail + 寫 DB + 扣額度）
  4. `_resolve_photo_urls_concurrently` 平行解析照片
  5. 組 carousel
- 卡片 `FlexMessageBuilder.create_shop_flex_message(info, is_multiple=True, photo_url_override=...)` 顯示店名、評分、屬性標籤、地址、電話、當天營業時間、AI 摘要；按鈕為「看地圖」與「選擇這間」（`action=view_detail&place_id=...`）。
- `view_detail` → `handle_view_detail` → `get_or_create_cafe_info`：DB 沒有時打 Detail 並建檔。
- `format_opening_hours` 以 `date.today().isoweekday()` 判斷今天；`TIME_ZONE='UTC'`，容器時區非台灣時，台灣 00:00–08:00 會取到前一天。
- Text Search（店名搜尋）同樣走 `send_shop_result`，但結果只有 `place_id`、`name`。

## Goals / Non-Goals

**Goals:**
- 附近搜尋的多筆結果，列表階段的 Google 呼叫從「1 次 Nearby + 最多 10 次 Detail」降為「1 次 Nearby」（照片解析另計，次數與現行相同）
- 列表卡片顯示當天營業時間與完整地址
- 使用者點選某間店時，才取得完整資料並寫入 DB
- 新版有問題時可以只改環境變數切回舊版，不需要重新部署程式碼

**Non-Goals:**
- 不遷移 Places Detail、Text Search、Geocoding、舊版照片解析與 S3 上傳
- 不改變單筆結果（Nearby 只回 1 間）的流程：維持打 Detail 並建檔
- 不改變 DB 已有店家的處理（批次查詢、過期同步刷新）；過期刷新改為背景執行另開 change 討論
- 不把 Nearby 摘要寫入 DB（避免 DB 出現缺電話、缺網站的半套資料，並維持「建檔一律來自 Detail」的單一來源）
- 不平行化 legacy 模式下「DB 沒有」店家的 Detail 呼叫（切回 legacy 時行為與現行完全相同）
- 不修改 `TIME_ZONE` 全域設定

## Decisions

**1. 以 `NEARBY_API_VERSION` 切換新舊實作，預設 `legacy`**
- `search_nearby_coffee_shops` 介面不變；內部依設定呼叫 `_fetch_nearby`（舊）或 `_fetch_nearby_new`（新）。未知值記錄 warning 並視為 `legacy`。
- 預設 `legacy`：部署本次程式碼不會改變正式環境行為，確認 GCP 已啟用 Places API (New) 後再切換。
- 新版 base URL 以 `GOOGLE_PLACES_NEW_BASE_URL`（預設 `https://places.googleapis.com`）設定，壓測時指向 mock server，與既有 `GOOGLE_MAPS_BASE_URL` 做法一致。

**2. 新版 Nearby 請求**
- `POST {base}/v1/places:searchNearby`，header：`X-Goog-Api-Key`、`X-Goog-FieldMask`、`Content-Type: application/json`；timeout 5 秒。
- body：`includedTypes: ["cafe", "coffee_shop"]`、`maxResultCount: 20`、`locationRestriction.circle`（中心為查詢座標、`radius: 100`，與現行相同）、`languageCode: "zh-TW"`、`regionCode: "TW"`。
- FieldMask：`places.id,places.displayName,places.formattedAddress,places.rating,places.userRatingCount,places.regularOpeningHours.weekdayDescriptions,places.photos,places.googleMapsUri`。
- 新版沒有 `keyword`，以 `includedTypes` 取代；取 20 筆再自行加權排序取前 10，盡量接近現行「先多取再排序」的結果。
- 貝葉斯加權評分抽成 `_weighted_rating(rating, n)`，新舊實作共用，確保排序規則一致。

**3. 新版回傳格式：既有欄位 + `summary`**
- 每筆：`{place_id, name, rating, weighted_rating, summary}`。前四個欄位與舊版相同，既有呼叫端不受影響。
- `summary` 的 key 與 `Cafe.to_dict()` 對齊，讓 `create_shop_flex_message` 可直接使用：
  - `place_id` ← `id`
  - `name` ← `displayName.text`
  - `address` ← `formattedAddress`，經既有 `_clean_taiwan_address` 移除郵遞區號與「台灣」
  - `rating`、`user_ratings_total` ← `rating`、`userRatingCount`
  - `opening_hours` ← `regularOpeningHours.weekdayDescriptions`（list；缺少時為 `[]`）
  - `google_maps` ← `googleMapsUri`
  - `photo_name` ← `photos[0].name`（缺少時為 `''`）
  - `is_summary: True`
- 缺少 `id` 的 place 直接略過；`displayName` 缺少時 `name` 為 `None`，由卡片既有的「店家名稱未提供」處理。
- 舊版回傳不帶 `summary`，`send_shop_result` 據此判斷走哪條路（見 Decision 5），不需要讀取 `NEARBY_API_VERSION`。

**4. 新版錯誤對應與快取**
- `200` 且 `places` 有資料 → 回傳結果，`cacheable=True`
- `200` 且 `places` 缺少或為空 → `[]`，`cacheable=True`（由 `get_or_fetch` 以 `EMPTY_RESULT_CACHE_TTL` 快取，防快取穿透）
- `429` → `[]`，`cacheable=False`，log error「新版 Nearby 額度用盡」
- `403` → `[]`，`cacheable=False`，log error「金鑰被拒或 Places API (New) 未啟用」
- 其他非 2xx、逾時、連線錯誤、回應不是合法 JSON → `[]`，`cacheable=False`，log warning
- log 不記錄 header 與完整 request，避免 API key 外洩；可記錄 HTTP status 與回應中的 `error.status`、`error.message`。
- 快取 key：`make_key('nearby_v2', f'{lat:.4f},{lng:.4f}')`。新舊格式分開存放，切換或回滾時不會讀到另一種格式。

**5. `send_shop_result` 多筆分支：DB 沒有且帶 `summary` 的店家直接用摘要**
- 第 3 步的迴圈改為：
  - DB 有 → `cached_cafes[place_id]`（不變）
  - DB 沒有且 `shop.get('summary')` → `info_d = shop['summary']`，不呼叫 `_get_or_create_shop_info`
  - DB 沒有且沒有 `summary` → 既有 `_get_or_create_shop_info`（legacy 與 Text Search 行為不變，`QUOTA_EXCEEDED` 處理不變）
- 摘要路徑不扣使用者 Detail 額度，也不會觸發 `QUOTA_EXCEEDED`。
- 單筆分支（`len(shops) == 1`）不變。理由：只有一間時使用者沒有「挑選」的步驟，直接給完整資料比較合理，且只有一次 Detail。

**6. 簡易卡片：沿用 `create_shop_flex_message`，依 `is_summary` 隱藏電話列**
- 屬性標籤、AI 摘要本來就是「有資料才顯示」，摘要沒有這些 key，自然不顯示。
- 電話列目前在沒有資料時會顯示「電話未提供」，對簡易卡片會誤導（不是沒有電話，而是還沒查），因此 `info.get('is_summary')` 為真時不輸出電話列。
- 按鈕維持「看地圖」（`google_maps`）與「選擇這間」（`view_detail`），不新增按鈕。
- 替代方案：另寫一個 `create_shop_summary_flex_message`。放棄原因：版面九成相同，分兩份會讓之後的版面調整要改兩處。

**7. 簡易卡片的照片：新版 Place Photos media endpoint**
- `GoogleAPI.resolve_new_photo_uri(photo_name) -> str | None`：`GET {base}/v1/{photo_name}/media?maxWidthPx=400&skipHttpRedirect=true`，header 帶 `X-Goog-Api-Key`；回應 JSON 的 `photoUri` 即圖片網址。timeout `(2, 4)` 與舊版照片解析相同。
- 任何失敗（非 200、逾時、沒有 `photoUri`、`photo_name` 為空）回傳 `None`，log 不含 key。預設圖由呼叫端決定：`integrations` 不依賴 `line_bot` 的 `FlexMessageBuilder.DEFAULT_PHOTO_URL`。
- `_resolve_photo_urls_concurrently` 的 worker：`info.get('is_summary')` 為真時呼叫 `resolve_new_photo_uri(info.get('photo_name'))`，結果為 `None` 時改用 `DEFAULT_PHOTO_URL`；否則沿用 `get_photo_url(info, allow_sync_resolve=True)`。兩者在同一個 thread pool 平行執行。
- 摘要店家沒有 `Cafe`，不觸發 S3 上傳；使用者點選建檔後，由既有流程（Detail 的 `photo_reference` → `_trigger_s3_upload`）處理。
- 照片呼叫次數與現行相同（每間未快取的店一次），本次不處理。

**8. 「當天」以 `Asia/Taipei` 計算**
- `format_opening_hours` 改用 `datetime.now(ZoneInfo('Asia/Taipei')).weekday()`（0 = 星期一）取代 `date.today().isoweekday() - 1`，對應 `WEEKDAYS` 不變。
- `weekdayDescriptions` 在 `languageCode=zh-TW` 時格式為 `星期一: 09:00 – 18:00`，index 0 為星期一，可直接交給既有 `parse_opening_hours`。
- 只改這個函式，不改 `TIME_ZONE`：全域時區影響 DB 時間欄位與既有 30 天、180 天過期判斷，風險不在本次範圍。

**9. 壓測 mock server**
- 新增 `POST /v1/places:searchNearby`：回傳與舊版相同的 10 間 seed 店家（`lt_addr_00`–`lt_addr_09`），含 `weekdayDescriptions`、`photos[].name`；計數 key `google_nearby_new`。
- 新增 `GET /v1/places/{id}/photos/{ref}/media`：回 `{"photoUri": "{PUBLIC_BASE}/image/{ref}.jpg"}`；`ref` 以 `expired_` 開頭時回 403。計數 key `google_photo_new_ok`、`google_photo_new_rejected`。
- `NEARBY_LATENCY_MS`、`PHOTO_LATENCY_MS` 共用既有設定。

## Risks / Trade-offs

- **搜尋結果與現行不同**（沒有 `keyword`）→ 切換前以幾個常用地點比對新舊結果；有落差可調整 `includedTypes` 或半徑，必要時切回 `legacy`。
- **新版 Nearby 計價等級較高** → 仍為 1 次呼叫，取代最多 10 次 Detail；上線後一週檢查帳單並設定預算警示。
- **DB 累積變慢**：新店只在被點選時建檔 → 屬預期取捨；`WAITING_DISTRICT` 等以 DB 為來源的功能會較慢累積資料。
- **卡片資訊不一致**：同一個輪播中 DB 有的店顯示電話與標籤，摘要店家不顯示 → 可接受；點選後即有完整資料。
- **Places API (New) 未啟用就切換** → 所有附近搜尋回 403、顯示找不到店家。對策：切換前先以 curl 驗證；403 log 為 error，可在監控中發現；切回 `legacy` 即恢復。
- **photoUri 有效期限**：Google 回傳的圖片網址為短期網址 → LINE 在收到訊息時即抓取圖片，影響有限；不快取 `photoUri`。

## Migration Plan

1. 部署程式碼（`NEARBY_API_VERSION` 未設定，等於 `legacy`），行為不變
2. GCP 啟用 Places API (New)，檢查 API key 限制，以 curl 驗證
3. 正式環境設定 `NEARBY_API_VERSION=new` 並重啟 web
4. 觀察 log（403、429、逾時）、回應時間與帳單
5. 回滾：`NEARBY_API_VERSION=legacy` 並重啟；`nearby` 與 `nearby_v2` 快取互不影響，不需要清快取

## Open Questions

（無）
