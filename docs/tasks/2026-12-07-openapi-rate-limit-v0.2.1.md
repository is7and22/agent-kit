# agent-kit v0.2.1：帶 rate_limit 時 app.openapi() 失敗

主題歸：mini-16（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/agui.py` 的 `build_copilot_router`、`chat/tests/`

## 一句話

`build_copilot_router(..., rate_limit=...)` 用 slowapi 的 `Limiter.limit` 包住 `run` 後，`app.openapi()` 丟 `PydanticUserError`（class-not-fully-defined），`/openapi.json` 與 `/docs` 回 500；`/run` 照常。healthy 改用 v0.2.0 時撞到。修好打 v0.2.1。

authorized: 「可以，照方案做」（2026-12-07，使用者對協調 mini-16；方案是 healthy 與 faninsights 改用 agent-kit）。範圍解讀（可駁回）：這是遷移途中撞到的共用層缺陷，協調裁定在 agent-kit 修，不在 healthy 墊補丁。

## 已經做完

- 根因（healthy 執行端查出）：`agui.py` 有 `from __future__ import annotations`，`run` 標了 `-> EventSourceResponse`。裝飾器包住後 wrapper 的 `__globals__` 屬於 slowapi，FastAPI 解析回傳標註時找不到這個名字
- 最小重現：`FastAPI()` 加 `build_copilot_router(..., rate_limit=Limiter(key_func=...).limit("10/minute"))`，呼叫 `app.openapi()`

## 這一步要改

1. 讓 FastAPI 不從 `run`（以及 `history`、`info`，若同樣會被包）的回傳標註推 response model：`add_api_route(..., response_model=None)` 或拿掉標註，擇一並寫理由
2. 測試：用一個「`__globals__` 不含 `EventSourceResponse` 的裝飾器」包 `run`（不必真的依賴 slowapi；若 slowapi 已在 dev 依賴就直接用），斷言 `app.openapi()` 成功且 `/agent/{id}/run` 在 paths 裡。修之前這支要紅，進度貼紅的那一行
3. README（dev-chat）`rate_limit` 那處若有說明，補一句任何裝飾器都可以

實際路徑：項目 app 啟動 → `include_router(build_copilot_router(rate_limit=...))` → 有人開 `/docs` 或 `/openapi.json` → `app.openapi()`
寫入端：無（不碰資料）
驗收分派：執行者做驗收 1 到 2（測試，不開 qa）
手冊：不適用（共用程式庫，沒有使用者畫面）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 第 2 步的測試修前紅、修後綠；3.11 與 3.14 全部測試綠，`pre-commit run --all-files` 綠
2. 沒帶 `rate_limit` 時 openapi 的 paths 與 v0.2.0 相同（比對兩邊 `app.openapi()["paths"]` 的鍵）

## 最容易漏的地方

- 只修 `run`，`history` 或 `info` 也被包時照樣炸。檢查每個會被 `rate_limit` 包到的 endpoint
- `/run` 回 200 時看不出問題，只有開文件頁才 500，不會有其他錯誤訊息

## 不要做

- 不改線材與續跑防護；不打 tag（協調打）

## 進度
