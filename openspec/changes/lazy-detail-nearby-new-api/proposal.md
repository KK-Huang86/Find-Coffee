## Why

地址搜尋與分享位置搜尋（Nearby Search）回傳多筆結果時，`send_shop_result` 對 DB 沒有的店家逐間呼叫 `_get_or_create_shop_info`（`line_bot/builders/message_sender.py` 多筆分支的 for 迴圈），每間店各打一次 Places Detail。這是外部 API 層級的 N+1：

- **呼叫次數**：1 次 Nearby + 最多 10 次 Detail（另有最多 10 次照片解析）。Detail 欄位包含 `reviews`，屬較高計價等級。
- **延遲**：DB 沒有的店家是**依序**呼叫，不是平行；每次 Detail timeout 5 秒，最壞情況接近 10 × 5 秒，LINE reply token 可能逾時。
- **額度**：每間新店都會扣使用者的 Places Detail 月額度（`ApiUsageService.try_increment_detail_calls`），使用者只是瀏覽列表就可能把額度用完。

使用者在列表階段只需要「能判斷要不要點進去」的資訊；完整資料（電話、網站、整週營業時間、評論）只在點選「選擇這間」後才需要，而這條路徑（`view_detail` postback → `get_or_create_cafe_info`）已經存在。

舊版 Nearby Search 只回傳 `opening_hours.open_now`，無法顯示當天營業時段；Places API (New) 的 `places:searchNearby` 可以用 FieldMask 一次取得名稱、評分、評論數、完整地址、整週營業時間與照片。舊版 Places API 已被 Google 標為 Legacy，新 GCP 專案無法啟用，遷移是既定方向。

## What Changes

- 新增 Places API (New) `places:searchNearby` 實作，以 FieldMask 取得 `id`、`displayName`、`formattedAddress`、`rating`、`userRatingCount`、`regularOpeningHours.weekdayDescriptions`、`photos`、`googleMapsUri`；以環境變數 `NEARBY_API_VERSION`（`legacy` | `new`，預設 `legacy`）切換新舊實作，可隨時切回
- 新版實作回傳的每筆店家除 `place_id`、`name`、`rating`、`weighted_rating` 外，另帶列表卡片所需的摘要欄位；排序沿用既有貝葉斯加權評分，取前 10 筆
- 多筆結果中 **DB 沒有的店家**，若帶有 Nearby 摘要欄位，直接以摘要組成「簡易卡片」，**不呼叫 Places Detail、不寫入 DB、不扣使用者額度**；DB 已有的店家維持既有行為（批次查 DB、過期同步刷新）
- 簡易卡片顯示：店名、評分與評論數、完整地址、**當天營業時間**、照片、看地圖、選擇這間；不顯示電話、屬性標籤、AI 摘要（這些資料只存在 DB）
- 使用者點「選擇這間」時走既有 `view_detail` 流程，呼叫 Places Detail 取得完整資料（含整週營業時間）並寫入 DB
- 簡易卡片的照片以新版 Place Photos `.../media?skipHttpRedirect=true` 取得 `photoUri`，與既有照片解析一同平行執行；失敗回退預設圖
- 新版 HTTP 錯誤對應：`429` 視為額度用盡、`403` 視為金鑰或 API 未啟用，皆不快取並記錄 log；空的 `places` 視為無結果（以短 TTL 快取）
- Nearby 快取 key 改用 `nearby_v2` 前綴，避免部署當下讀到舊格式的快取
- 「當天」的判斷改以 `Asia/Taipei` 時區計算（修正既有以伺服器時區計算、台灣 00:00–08:00 顯示前一天營業時間的問題）
- 壓測 mock server 新增 `places:searchNearby` 與新版照片 media endpoint
- 單筆結果、店名搜尋（Text Search）、Places Detail、照片 S3 上傳維持舊版，不在本次範圍

## Capabilities

### New Capabilities

- `cafe-nearby-listing`：定義附近搜尋多筆結果的資料來源、簡易卡片內容、延遲取得完整資料的時機，以及新舊 API 切換與錯誤處理

### Modified Capabilities

（無）

## Impact

- `integrations/google/api.py`：新增 `_fetch_nearby_new`、新版照片 `resolve_new_photo_uri`；`search_nearby_coffee_shops` 依 `NEARBY_API_VERSION` 分派，新版使用 `nearby_v2` 快取 key
- `line_bot/builders/message_sender.py`：多筆分支對「DB 沒有且帶摘要」的店家改用摘要組卡；照片解析階段納入新版照片
- `line_bot/builders/shop_flex_message.py`：新增簡易卡片組裝（或以參數控制欄位顯示）；`format_opening_hours` 以 `Asia/Taipei` 判斷當天
- `loadtest/mock_server.py`：新增 `POST /v1/places:searchNearby`、`GET /v1/places/{id}/photos/{ref}/media`
- `.env.example`：新增 `NEARBY_API_VERSION`、`GOOGLE_PLACES_NEW_BASE_URL`
- 部署前置：GCP 專案需啟用 **Places API (New)**，API key 若有限制需允許該 API
- 費用：Nearby 一次呼叫改走新版較高計價等級（含營業時間、評分等欄位）；列表階段不再有 Detail 呼叫。上線後需以帳單確認
- 搜尋結果差異：新版沒有 `keyword` 參數，改以 `includedTypes: ["cafe", "coffee_shop"]` 篩選，結果可能與現行不同
- DB 累積速度：新店只有在使用者點選後才建檔，DB 增長變慢
