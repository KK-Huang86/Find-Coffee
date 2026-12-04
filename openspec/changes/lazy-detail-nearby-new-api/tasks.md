## 1. 測試（TDD 紅燈）

- [x] 1.1 `integrations/tests/test_google_api.py`：`_fetch_nearby_new`
  - 請求：`POST /v1/places:searchNearby`；header 含 `X-Goog-Api-Key`、`X-Goog-FieldMask`（欄位與 design Decision 2 相同）；body 含 `includedTypes: ["cafe", "coffee_shop"]`、`maxResultCount: 20`、`radius: 100`、中心座標、`languageCode: "zh-TW"`、`regionCode: "TW"`；timeout 5 秒
  - 轉換：`summary` 各欄位對應（`id`、`displayName.text`、`formattedAddress` 清除郵遞區號與「台灣」、`rating`、`userRatingCount`、`weekdayDescriptions`、`googleMapsUri`、`photos[0].name`、`is_summary: True`）
  - 邊界：缺 `id` 的 place 略過；缺 `displayName`、`rating`、`userRatingCount`、`regularOpeningHours`、`photos`、`formattedAddress`、`googleMapsUri` 時的預設值；`photos` 為空陣列
  - 排序：與舊版相同的加權評分；超過 10 筆只回前 10；同分時順序穩定
  - 錯誤：`places` 缺少或為空 → `([], True)`；429、403 → `([], False)` 且 log error；500、逾時、連線錯誤、非 JSON → `([], False)` 且 log warning；所有 log 都不含 API key
- [x] 1.2 `integrations/tests/test_google_api.py`：`_weighted_rating` 抽出後，舊版 `_fetch_nearby` 既有排序測試仍通過（無評分、0 則評論、極大評論數）
- [x] 1.3 `integrations/tests/test_google_api.py`：`search_nearby_coffee_shops` 切換
  - 未設定、`legacy`、`new`、無效值（記 warning 並走 legacy）、大小寫與前後空白
  - `new` 使用 `nearby_v2` 快取 key；同座標 legacy 已快取時，切到 `new` 仍會重新查詢
  - 服務範圍外、地址查不到座標時，兩種版本行為相同
- [x] 1.4 `integrations/tests/test_google_api.py`：`resolve_new_photo_uri`
  - 請求 `GET /v1/{photo_name}/media?maxWidthPx=400&skipHttpRedirect=true`，key 放在 header；timeout `(2, 4)`
  - 成功回傳 `photoUri`；`photo_name` 為空或 `None` 不發請求；非 200、逾時、連線錯誤、缺 `photoUri`、非 JSON 回傳 `None`（預設圖由呼叫端決定）；log 不含 key
- [x] 1.5 `line_bot/tests/builders/test_message_sender.py`：多筆分支
  - 全部 DB 沒有且帶 `summary`：不呼叫 `_get_or_create_shop_info`、不扣額度、不建立 `Cafe`、卡片使用摘要
  - 部分 DB 有：DB 有的用 DB 資料（含過期刷新），其餘用摘要；卡片順序與 `shops` 一致
  - 額度已用盡（`try_increment_detail_calls` 回 False）但全部帶 `summary`：正常回覆列表，不回額度上限訊息
  - 不帶 `summary`：維持既有行為（呼叫 `_get_or_create_shop_info`、`QUOTA_EXCEEDED` 提早回覆）
  - 混合：同一次結果中部分帶 `summary`、部分不帶
  - 單筆結果帶 `summary`：仍走單筆完整流程
  - 照片：摘要店家呼叫 `resolve_new_photo_uri`、DB 店家呼叫 `get_photo_url`，兩者在同一個 thread pool；摘要店家照片失敗不影響其他卡片；摘要店家不觸發 S3 上傳
- [x] 1.6 `line_bot/tests/builders/test_shop_flex_message.py`
  - `is_summary=True`：不輸出電話列；店名、評分、地址、營業時間、看地圖、選擇這間（`view_detail`）正常
  - `is_summary` 未設定：電話列維持既有行為（含「電話未提供」）
  - `format_opening_hours`：以 `Asia/Taipei` 判斷當天（UTC 星期一 17:00 → 星期二；UTC 星期日 16:00 → 星期一；台灣 23:59 與 00:00 交界）；list 與 dict 兩種輸入；當天缺少 → 「今日未營業」；休息 → 「今日休息」；空值 → 「營業時間未提供」
- [x] 1.7 `line_bot/tests/test_postback_actions.py`：摘要店家點選 `view_detail` 時呼叫 Detail、建立 `Cafe`、扣一次額度（鎖定既有行為）
- [x] 1.8 確認紅燈：新增測試 fail，既有測試全數通過；記錄 fail 數量

紅燈結果：新增 84 個測試失敗（`test_google_api_nearby_new.py` 55、`test_message_sender_summary.py` 14、`test_shop_flex_message_summary.py` 15），既有測試全數通過。1.7 為鎖定既有行為的測試，實作前即通過。

### 既有測試的調整（商業邏輯變更）

- `test_shop_flex_message.py` 的 `TestFormatOpeningHours` 5 個測試：原本 patch `shop_flex_message.date.today().isoweekday()`，改為 patch `shop_flex_message.timezone.now` 回傳對應星期的台灣時間中午（UTC 04:00），斷言不變。原因：「當天」改以 `Asia/Taipei` 判斷（design Decision 8），實作不再使用 `date.today()`。

### 與 design 的差異

- `resolve_new_photo_uri` 失敗回傳 `None`，不回傳 `FlexMessageBuilder.DEFAULT_PHOTO_URL`；預設圖由 `message_sender` 決定，`integrations` 不依賴 `line_bot`（已同步更新 design Decision 7）。

## 2. 實作

- [x] 2.1 `integrations/google/api.py`：抽出 `_weighted_rating`；舊版 `_fetch_nearby` 改用它
- [x] 2.2 `integrations/google/api.py`：新增 `PLACES_NEW_BASE_URL`、`NEARBY_FIELD_MASK`、`_fetch_nearby_new`、`_to_summary`
- [x] 2.3 `integrations/google/api.py`：`search_nearby_coffee_shops` 依 `NEARBY_API_VERSION` 分派，新版使用 `nearby_v2` 快取 key
- [x] 2.4 `integrations/google/api.py`：新增 `resolve_new_photo_uri`
- [x] 2.5 `line_bot/builders/shop_flex_message.py`：`format_opening_hours` 改用 `Asia/Taipei`；`create_shop_flex_message` 在 `is_summary` 時不輸出電話列
- [x] 2.6 `line_bot/builders/message_sender.py`：多筆分支對「DB 沒有且帶 `summary`」使用摘要；照片 worker 依 `is_summary` 分派
- [x] 2.7 `.env.example`：新增 `NEARBY_API_VERSION=legacy`、`GOOGLE_PLACES_NEW_BASE_URL=https://places.googleapis.com`（附說明）
- [x] 2.8 `loadtest/mock_server.py`：新增 `POST /v1/places:searchNearby`、`GET /v1/places/{id}/photos/{ref}/media`（design Decision 9）；`loadtest/docker-compose.loadtest.yml` 設定 `GOOGLE_PLACES_NEW_BASE_URL` 指向 mock

## 3. 驗證

- [x] 3.1 `uv run pytest -q` 全數通過；平行相關測試重複執行 5 次無 flaky
- [x] 3.2 `uv run ruff check .`、`uv run python manage.py check`、`uv run python manage.py makemigrations --check --dry-run` 通過
  - 3.1 結果：795 passed；`test_message_sender.py` + `test_message_sender_summary.py` 重複 5 次皆 41 passed
  - 3.2 結果：ruff All checks passed；`manage.py check` no issues；`makemigrations` No changes detected
  - 補充：容器內以真實程式碼對 mock server 冒煙測試，`NEARBY_API_VERSION=new` 回傳 10 間含摘要、新版照片取得成功、`expired_` 照片回 `None`；`/__stats` 只有 `google_nearby_new`、`google_photo_new_*`，沒有 `google_detail`
- [ ] 3.3 本機以真實 Places API (New) 驗證（需先在 GCP 啟用）：`NEARBY_API_VERSION=new`，地址搜尋與分享位置各一次；確認列表沒有 Detail 呼叫、卡片顯示當天營業時間與照片、點選後建檔並顯示整週營業時間
- [ ] 3.4 同 3.3 的地點以 `legacy` 再查一次，比對新舊結果的店家差異並記錄
- [ ] 3.5 壓測：以 mock server 跑 `NEARBY_API_VERSION=new`，確認 `/__stats` 中 `google_detail` 在列表階段為 0
- [ ] 3.6 `/spectra-verify`、`/spectra-drift` 確認實作與本 change 一致
- [ ] 3.7 `openspec validate lazy-detail-nearby-new-api --strict` 通過

## 4. 重構（測試維持全綠）

- [x] 4.1 檢查新舊 Nearby 實作是否有可共用的請求、錯誤處理；重構後 `uv run pytest -q` 數量不變且全綠
  - 結果：加權評分已在 2.1 抽成 `_weighted_rating` 共用；請求方式（GET + status 欄位 vs. POST + HTTP status）與錯誤格式不同，再抽共用層會比分開更難讀，不再重構

## 需求對應

- [ ] 附近搜尋多筆結果不逐間查詢店家詳細資料：1.1、1.5、2.2、2.6、3.3、3.5
- [ ] 簡易卡片內容：1.1、1.4、1.5、1.6、2.4、2.5、2.6
- [ ] 點選店家時才取得完整資料：1.7、3.3
- [ ] 當天以台灣時間判斷：1.6、2.5
- [ ] 附近搜尋實作可切換：1.3、2.3、2.7
- [ ] 新版附近搜尋的錯誤處理：1.1、2.2
