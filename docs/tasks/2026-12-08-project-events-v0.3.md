# agent-kit v0.3.0：項目可登記自己的事件名稱

主題歸：mini-16（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`eval/dev/eval/events.py`、`eval/dev/eval/harness.py`、`eval/tests/`、`eval/README.md`

## 一句話

`dev.eval.events.KNOWN_EVENTS` 是寫死的共用詞彙表，項目專屬的事件（例：某項目的同意流程發出 `consent_withheld`）登記不進來，只能改共用層或把案例排除。本單讓項目在呼叫 `run_all` 時傳入自己的事件表，與共用表合併後驗證；修好打 v0.3.0。

authorized: 「b」（2026-12-07，使用者對協調 mini-16；回答「照 B，遷移上線後再做嗎？」，B＝agent-kit 開參數讓項目傳入額外事件名，出 v0.3.0）。遷移已上線（2026-12-08）。
範圍解讀（可駁回）：只開擴充點，共用表內容不動；項目端改用是各項目自己的單。

## 已經做完

- `validate_event_names(observations)` 只認 `KNOWN_EVENTS`，未登記就 raise（`events.py`）
- `run_all(cases_path, adapter, *, verbose)` 每筆案例跑完呼叫它（`harness.py:55`）

## 這一步要改

1. `validate_event_names(observations, extra_events: Mapping[str, str] | None = None)`：有效詞彙 = `KNOWN_EVENTS` ∪ `extra_events`
2. `run_all(..., extra_events: Mapping[str, str] | None = None)` 往下傳；預設 `None` 時行為與 v0.2.1 相同
3. 擴充表的守門（在 `run_all` 開頭、跑任何案例前檢查，不合格就 raise 並說怎麼改）：
   - 名稱與 `KNOWN_EVENTS` 重複：raise，訊息說「已是共用事件，直接用，不要重登記」。不允許項目改寫共用事件的說明
   - 說明是空字串或只有空白：raise（照共用表的規矩，每個名字要附一句誰在用、什麼時候發生）
   - 名稱不是 `str` 或是空字串：raise
4. 錯誤訊息：未登記名稱的訊息要同時提到兩個登記處（共用 `KNOWN_EVENTS`、或呼叫端的 `extra_events`）
5. README（dev-eval）事件那段補用法與一個例子；例子用中性名稱（例 `consent_withheld`），不寫任何項目名或業務詞
6. `events.py` 模組 docstring 補一段：何時登記在共用表、何時用 `extra_events`（跨項目會比較的放共用表；只有一個項目用的放 `extra_events`）

實際路徑：項目的評估入口 → `run_all(cases, adapter, extra_events=PROJECT_EVENTS)` → 每筆案例 `validate_event_names(observations, extra_events)`
寫入端：無（不碰資料）
驗收分派：執行者做驗收 1 到 3（測試，不開 qa）
手冊：不適用（共用程式庫，沒有使用者畫面）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 測試：(a) 只在 `extra_events` 的名稱，帶表時過、不帶表時 raise；(b) 與共用表重名、空說明、非字串名稱，各在 `run_all` 跑第一筆案例前 raise（用一個會記錄呼叫次數的假 adapter 斷言 `run_case` 一次都沒被呼叫）；(c) 不帶 `extra_events` 時既有測試全綠、行為不變
2. 3.11 與 3.14 全部測試綠，`pre-commit run --all-files` 綠
3. 公開 repo 守衛照舊綠：README 與 docstring 沒有項目名、客戶名或業務詞

## 最容易漏的地方

- 守門只放在 `validate_event_names` 裡：重名或空說明要等第一筆案例跑完（打過模型、花了錢）才報。要在 `run_all` 開頭就擋，驗收 1(b) 會紅
- 呼叫端傳進來的 dict 被函式改到（例如直接 `update` 進 `KNOWN_EVENTS`）：之後別的呼叫也看得到項目事件，不會有錯誤訊息。合併要產生新的 dict，`KNOWN_EVENTS` 本身不能被改，加一條測試斷言呼叫後 `KNOWN_EVENTS` 的鍵不變

## 不要做

- 不改 `KNOWN_EVENTS` 的既有內容，不加任何項目專屬事件進共用表
- 不打 tag（協調打）；不改其他 package
- 發現非改其他 package 不可就停下來回報

## 進度
