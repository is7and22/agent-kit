---
type: ticket
status: closed
session: backend-ak-conversation-record
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-14T08:41:09
closed_at: 2026-12-14T08:59:13
closed_sha: 69052d3
---
# 新增對話紀錄與訊號：每一輪的回答、使用者回饋與系統訊號存下來，可以轉成評估案例

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：新增一個 workspace 子套件（名稱照既有慣例，例 `dev-record`），含資料表結構、寫入與查詢介面、Postgres 實作、測試、README；`chat`（AG-UI 回饋事件、每一輪結束寫回答、`history.py` 的歷史讀取擴充）；`eval`（讀已收的評估案例）；`contracts` 或 `chat/declare`（`@flywheel_signal` 宣告與它的驗證）；根 `pyproject.toml`
契約：新增公開介面，既有公開介面不改簽名；要改既有介面就停下來回報
對應：賦能（共用層，使用者看不到；第一個用的項目另外開單）
風險：中（新增資料表，紀錄只增不改；不碰金額與權限）
舊版 app 相容：不適用，函式庫

## 一句話

各項目的 agent 現在把對話、工具呼叫紀錄都放在記憶體，服務重開就沒了，也沒有收使用者回饋，評估只能離線手寫案例。這張單在共用層加一個組件：每一輪結束自動存回答，收倒讚、重新產生與程式碼宣告的系統訊號，並讓人把可疑的回答轉成評估案例，`eval` 能讀這些案例來跑。

authorized: 「存對話要改成通用設計.也要考慮數據飛輪和評估找問題的部分」「開始」「A」（2026-12-14，使用者對協調 mini-16；「A」回「設計照這一版定案，先派 agent-kit 共用組件那張單嗎？」）

## 資訊與規則

三層分開，這張單只做第二層：

| 層 | 存什麼 | 這張單 |
|---|---|---|
| 執行狀態 | LangGraph checkpoint | 不動，沿用既有 checkpointer |
| 對話紀錄與訊號 | 回答、訊號、評估案例 | 做 |
| 追蹤 | span | 不動；回答只記 trace id |

分開的理由：checkpoint 是 LangGraph 的內部格式，綁著 graph 版本；評估要穩定的紀錄。清掉執行狀態不能連帶清掉紀錄。

三個實體：

| 實體 | 欄位 | 誰寫 |
|---|---|---|
| 回答 | 回答 id、對話鍵、使用者、行為當下的角色、agent、版本（graph 與提示詞）、trace id、問題、回答、工具呼叫摘要、時間 | 組件在每一輪結束時寫 |
| 訊號 | 回答 id、種類、來源（使用者或系統）、行為者、行為當下的角色、時間、備註 | 使用者回饋事件，或宣告的系統訊號 |
| 評估案例 | 來源回答 id、正解、確認人、確認人當下的角色、狀態（待確認、已收、不收）、時間 | 管理端的人，經查詢與寫入介面 |

規則：

1. 只增不改：回答與訊號寫了就不改不刪。評估案例改狀態時另寫一筆異動，舊值留著，標明取代關係
2. 每筆異動都有具名的行為者、時間戳（毫秒），以及行為當下的角色
3. 訊號種類第一版三種：倒讚（可附一句說明）、重新產生、系統訊號。種類是封閉的列舉，項目不能自己加；系統訊號的子類由項目宣告
4. 系統訊號用 `@flywheel_signal` 宣告在節點上；要有驗證抓得到「宣告了，但節點沒送出」的情況（AST 或執行時檢查都可以，選一種並說明理由）
5. 對話鍵沿用既有格式：`<agent>:<租戶>:<使用者>:<thread 雜湊>`；同一個 threadId 換了使用者，就是不同的對話
6. 查詢介面至少要有三種：某使用者的對話列表（給「過去的對話」）、某段對話的回答（給接回對話）、待確認佇列（有倒讚或系統訊號、還沒轉成案例的回答，可依 agent 篩選）
7. 誰看得到什麼由項目決定；組件只提供依使用者和依 agent 篩選，另外提供「查看他人對話」的存取紀錄寫入點
8. `eval` 能讀「已收」的評估案例，轉成既有的案例格式跑
9. 資料庫連線與 schema 名由組裝根注入，不寫死。本 repo 公開，測試與 README 只能用假資料

實際路徑：agent 每一輪結束 → 組件寫回答 → 前端送回饋事件或節點送系統訊號 → 寫訊號 → 待確認佇列查詢 → 人轉成評估案例 → `eval` 讀已收的案例
寫入端：回答（每一輪結束的掛點）、訊號（AG-UI 回饋事件處理、`@flywheel_signal` 送出點）、評估案例（寫入介面）；三者都要有呼叫得到的路徑，不能只有介面
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 最容易漏的地方

- 只寫了介面和 Postgres 實作，沒有接上「每一輪結束自動寫」的掛點。單元測試會綠，實際跑 agent 卻一筆都沒寫進去，而且不會有任何錯誤訊息。驗收 1 要求起一個真的 graph 跑一輪
- 「只增不改」只寫在文件裡，沒有測試或資料庫約束擋住。要有一條測試證明 UPDATE 或 DELETE 會失敗或被拒
- 行為者只記了 id，沒記當下的角色。角色之後換了，紀錄就說不出他當時有沒有權限
- 測試資料出現任何項目名稱、主機或客戶資料（本 repo 公開）

## 不要做

- 不改 checkpointer、不接 Langfuse、不做 judge 自動評分
- 不做任何項目的畫面或 API
- 不打 tag（由協調決定）

## 驗收

1. 起一個最小的真 graph，接上 Postgres 跑一輪：回答表多一筆，回答 id、對話鍵、trace id、角色都有值。拿掉掛點這條要紅
2. 送一個倒讚事件：訊號表多一筆，連到那個回答；這個回答出現在待確認佇列。轉成評估案例後，就從佇列消失，`eval` 讀得到這個案例
3. 對回答和訊號做 UPDATE 或 DELETE 會被拒；評估案例改狀態後，舊狀態查得到
4. 宣告了 `@flywheel_signal` 但沒送出的節點，驗證會紅；有送出的會綠
5. 同一個 threadId、兩個不同使用者，查到兩段不同的對話
6. Python 3.11 與 3.14 測試綠，`pre-commit run --all-files` 綠

## 進度
- 08:41 session-window：派出 backend-ak-conversation-record
- 08:43 backend-ak-conversation-record：開工。技術 skill `python-expert` 在本機與 dave 都找不到（Skill 清單與 ~/.claude/skills 都沒有），照既有程式風格寫；測試用自起的 Postgres 容器（AGENT_KIT_TEST_PG_URL）
- 08:58 backend-ak-conversation-record：實作完成。新子套件 `record/`（`dev-record`，Postgres 實作是選用安裝 `[postgres]`）；chat 加 `dev.chat.record`（`record_turns`、`build_record_router`）與 `dev.chat.declare` 的 `@flywheel_signal`；eval 加 `dev.eval.recorded` 與 `harness.run_cases`
  - 驗收 1 到 5：`tests/test_record_end_to_end.py`，用真的 IntentRouter 和 Postgres 跑。驗收 1 另有一組參數拿掉掛點，斷言回答數是 0；驗收 3 另見 `record/tests/test_record_postgres.py`；驗收 4 的紅、綠見 `chat/tests/test_chat_flywheel_signal.py`
  - 驗收 6：3.11 與 3.14 都是 658 passed（設了 AGENT_KIT_TEST_PG_URL）；lint-imports 12 條契約全過；mypy 與 `pre-commit run --all-files` 綠
  - 暫定：不改 `build_copilot_router` 的參數，用 `record_turns` 包 `get_agent`（契約不准改既有簽名）
  - 暫定：AG-UI 沒有客戶端送回饋的事件，改開 `POST /agent/{id}/feedback`。每一輪寫完回答後送 `CUSTOM answer_recorded` 帶 answerId，前端拿它送回饋
  - 暫定：history 的讀取擴充另開 `GET /agent/{id}/answers`、`/conversations`，不動 `history.py`（`ThreadHistoryReader` 只收 checkpointer 的唯讀保證不破）
  - 暫定：`@flywheel_signal` 選 AST 驗證。系統訊號本來就有條件才送，執行時分不出「這次沒觸發」和「根本沒接上」
  - 暫定：評估案例的正解存兩份：`expected_output`（eval 的案例格式，比對用）和 `reference_answer`（原文，給人讀）。轉出的案例只有當初問的那一輪
  - 暫定：角色預設讀已驗身分的 `role`。取不到角色的那一輪不寫，記 error log。寫入失敗不中斷對話
  - 暫定：CI 加 Postgres service 與 AGENT_KIT_TEST_PG_URL，否則要資料庫的驗收在 CI 會被跳過。不要就拿掉 ci.yml 那段
  - 沒做：`tests/test_no_business_terms.py` 不掃 `record/`（跟 `trace/`、`prompts/` 一樣沒列）。SQL 的 ORDER BY 會撞到禁用詞 order，要掃得先加例外
  - diff 審查：唯讀子代理（python-expert 本機沒有，照一般 Python 實務審）。修了：租戶或使用者含冒號時紀錄靜默不寫（改成照已知的租戶與使用者核對對話鍵，補測試）；串流被取消的那一輪改成也寫，outcome 記 cancelled；setup 加 advisory lock，避免多副本同時建表互撞；harness 的 import 順序與重複檢查。只寫進文件：verify_token 每輪多驗一次；AST 驗證的假綠情況
- 08:59 session-window：結案 backend-ak-conversation-record @ 69052d3
