# dev-record

對話紀錄與訊號。存的是每一輪的回答、使用者回饋（倒讚、重新產生）、程式碼宣告的系統訊號，以及由人確認的評估案例，寫了就不改不刪。

| 層 | 存什麼 | 誰管 |
|---|---|---|
| 執行狀態 | LangGraph checkpoint | checkpointer，綁 graph 版本，可以清 |
| 對話紀錄與訊號 | 回答、訊號、評估案例、存取紀錄 | 本套件 |
| 追蹤 | span | 追蹤系統；回答只記 trace id |

checkpoint 是 LangGraph 的內部格式，graph 改版就可能讀不回來，評估要的是穩定的紀錄，所以兩者分開。清掉執行狀態不會連帶清掉紀錄。

## 安裝

型別與存取介面（`dev.record`）只用標準函式庫。Postgres 實作要選用安裝：

```toml
"dev-record[postgres] @ git+https://github.com/is7and22/agent-kit@<tag>#subdirectory=record",
```

## 實際路徑

1. agent 每一輪結束，執行核心（`dev.chat.core`，或舊的 `record_turns`）寫一筆回答，連同入口、耗時摘要與 manifest 的 `version`
2. 前端送回饋（`POST /agent/{id}/feedback`），或節點用 `emit_flywheel_signal` 送系統訊號，寫一筆訊號
3. 管理端查待確認佇列（`review_queue`），挑出來用 `create_case` 轉成評估案例，確認後 `set_case_status(..., ACCEPTED)`
4. `dev.eval.recorded.load_recorded_cases(store)` 讀已收的案例，交給 `run_cases` 跑
5. 管理端依 agent 列出回答（`answers_of_agent`），點進單筆時用 `record_answer_access` 留查看紀錄。`dev.chat.record_admin.build_record_admin_router` 是現成的兩條路徑

chat 那側的接法見 `chat/README.md`。

## 五張表

| 表 | 一列是 | 誰寫 |
|---|---|---|
| `answers` | 一輪回答：對話鍵、前端 threadId、agent、租戶、使用者、角色、graph 與提示詞版本、trace id、這一輪怎麼開始、問題、回答、工具呼叫摘要、結局、入口、耗時摘要、manifest 的 `version` | 執行核心或 `record_turns`，每一輪結束 |
| `signals` | 一個訊號：回答 id、種類、子類、來源、行為者、角色、備註 | 回饋端點、`record_turns`（系統訊號） |
| `eval_cases` | 評估案例的一個版本：案例 id、來源回答、狀態、`expected_output`、正解原文、確認人與角色、取代哪一版 | 管理端，經 `create_case`、`set_case_status` |
| `manifest_versions` | 一份 agent 宣告（`dev.manifest`）：agent、`version`、整份 manifest。主鍵（agent、version），同版本不重存 | 啟動時 `dev.manifest.archive_manifest`，經 `save_manifest` |
| `access_log` | 有人看了別人的對話：誰、什麼角色、哪段對話、理由，看的是單筆時另記回答 id | 管理端，經 `record_access`、`record_answer_access` |

每一列都有 `created_at`（`timestamptz(3)`，毫秒，由資料庫給）。

### 入口與耗時摘要

- `entry`：這一輪從哪個入口來，值由項目定（例 `playground`、`web`、`mcp`），可空。測試入口的紀錄照存，顯不顯示由列出時的篩選決定
- `timing`（jsonb，可空）：`{"total_ms", "nodes": [{"node", "duration_ms", "model_calls", "input_tokens", "output_tokens", "tool_calls"?, "effect"?}]}`。`tool_calls` 是工具節點這一步呼叫的工具 `[{"name", "target"?}]`（`target` 是標籤檔宣告的對象參數的值），`effect` 是 LangChain middleware 節點真的起作用時的結果種類（例 `limit_reached`）；兩者沒有就不寫，舊列沒有這兩個鍵。節點依走過的順序，同一節點走兩次就是兩項；子圖內的節點寫成 `外層/內層`。型別是 `TurnTiming`、`NodeTiming`
- 耗時摘要在寫回答的當下於行程內收（`dev.chat.turn_timing`），不事後查追蹤服務；收不到就寫空，回答照寫

- `version`（可空）：這一輪用的 manifest 版本，對到 `manifest_versions`。Python 型別上叫 `manifest_version`（`AgentVersion` 已經用了 `version` 這個名字），管理端單筆回應是 `manifestVersion`

### 中斷與人的決定

- `interrupt_ids`（jsonb，可空）：這一輪停在的中斷卡片 id（LangGraph `Interrupt.id`，與送給客戶端的 `interruptId` 同一個值）。沒中斷是 `NULL`，型別上是空 tuple
- `decision`（jsonb，可空）：續答那一輪人的決定，`{"user_id", "role", "decided_at", "interrupt_id", "action", "edited"?, "reason"?}`。`action` 是 `confirm` 或 `cancel`（認不得的決定記成 `cancel`），`edited`、`reason` 有才帶。型別是 `Decision`、`DecisionAction`
- 中斷那筆與續答那筆是同一件事：同一個 `conversation_key`，續答的 `decision.interrupt_id` 在中斷那筆的 `interrupt_ids` 裡

### 依據與追問

- `evidence`（jsonb，可空）：agent 交的依據清單，`[{"source", "label", "url"?, "excerpt"?, "version"?, "readAt"?, "check"?}]`，照交出順序（`version` 是 `{"kind", "value"}`，`check` 是引用查核的結果 `{"found", "reason"?, "action"?}`）。agent 沒交是 `NULL`（交了空清單是 `[]`）
- `clarify`（jsonb，可空）：這一輪的追問 `{"asked", "candidates"}`。沒有追問是 `NULL`
- 形狀在交出時（`dev.chat.record_part.submit_record_part`）就驗過，本套件照存，不判斷內容

### 自訂明細

- `detail`（jsonb，可空）：agent 自己的結構化結果，一個 JSON object，格式由 agent 自訂，本套件照存、不解讀。沒交是 `NULL`（交了空的 object 是 `{}`）

### 舊表升級

`entry`、`timing`、`answers.version`、`answers.interrupt_ids`、`answers.decision`、`answers.evidence`、`answers.clarify`、`answers.detail` 與 `access_log.answer_id` 是後來加的欄位，`manifest_versions` 是後來加的表（`CREATE TABLE IF NOT EXISTS`，建好就掛上同樣的觸發器）。`setup()` 先查缺哪些欄位才 `ALTER TABLE` 補上（`ALTER` 會拿 ACCESS EXCLUSIVE 鎖，欄位都在時就不跑，啟動時不會卡住讀寫），重跑不出錯；加欄位不觸發只增不改的觸發器，舊列的新欄位是 `NULL`。

- `setup=False` 的環境要由 migration 帳號跑一次 `setup()`（或照 `dev.record.postgres._ADDED_COLUMNS`、`_ADDED_INDEXES` 補），agent 的帳號沒有 `ALTER` 權限。後來加的 jsonb 欄（`<schema>` 換成實際的 schema）：

  ```sql
  ALTER TABLE <schema>.answers ADD COLUMN IF NOT EXISTS evidence jsonb;
  ALTER TABLE <schema>.answers ADD COLUMN IF NOT EXISTS clarify jsonb;
  ALTER TABLE <schema>.answers ADD COLUMN IF NOT EXISTS detail jsonb;
  ```
- 先升 kit、還沒補欄位時，`add_answer` 退回舊欄位照寫（不帶入口、耗時摘要、version、中斷 id 與決定、依據與追問、自訂明細），記 warning。缺欄位時先只拿掉最新的一批（自訂明細），已補好的照寫。沒有中斷 id、決定、依據、追問、自訂明細的回答不寫這幾欄，在只缺這幾欄的舊表上不會撞缺欄位；管理端的新查詢要等補完欄位才能用
- 表已經很大時，`answers_by_agent` 第一次建會擋寫入；先由 migration 用 `CREATE INDEX CONCURRENTLY` 建好同名索引，`setup()` 就會略過

### 規則

- 只增不改。每張表掛觸發器，`UPDATE`、`DELETE`、`TRUNCATE` 一律丟例外。觸發器擋不住表的擁有者拿掉觸發器或 `DROP TABLE`，正式環境讓 agent 的帳號只有 `INSERT`、`SELECT`，建表用另一個帳號（`setup=False`）
- 評估案例改狀態是另寫一筆，`supersedes` 指向被取代的那筆。`supersedes` 唯一，兩個人同時改時後到的丟 `CaseConflict`。`case_history` 查得到每一版
- 一筆回答只能轉成一個案例
- 行為者一律帶當下的角色（`Actor(user_id, role)`），兩個都不得空。系統訊號的行為者是 `node:<節點名>`，角色 `system`
- 訊號種類是封閉列舉：`thumbs_down`（可附一句備註，500 字以內）、`regenerate`、`system`。來源由種類決定。系統訊號的子類由項目用 `@flywheel_signal` 宣告，只收 `[a-z][a-z0-9_]*`
- 對話鍵沿用 checkpointer 的 thread_id：`<agent>:<租戶>:<使用者>:<thread 雜湊>`。同一個前端 threadId 換了使用者，就是另一段對話

## 查詢

| 方法 | 給誰用 |
|---|---|
| `conversations(user_id, agent=, tenant_id=)` | 「過去的對話」列表 |
| `answers_of(conversation_key)` | 接回一段對話 |
| `review_queue(agent=)` | 待確認佇列：有倒讚或系統訊號、還沒轉成案例的回答。重新產生不進佇列 |
| `case_history(case_id)`、`current_cases(agent=, status=)` | 管理評估案例 |
| `accepted_cases(agent=)` | `dev.eval` 讀已收案例，回純 dict |
| `accesses_of(conversation_key)` | 這段對話被誰看過（含依單筆記的） |
| `answers_of_agent(agent, tenant_ids=, entries=, exclude_entries=, outcomes=, since=, until=, cursor=, limit=)` | 管理端依 agent 列出回答，新的在前，回 `AnswerPage(answers, next_cursor)`。`exclude_entries` 不會濾掉沒有入口的回答；`since` 含、`until` 不含；游標是不透明字串 |
| `accesses_of_answer(answer_id)` | 這筆回答被誰看過 |

後兩個查詢與 `record_answer_access` 在另一個 Protocol `RecordAdminStore`（繼承 `RecordStore`）。只實作 `RecordStore` 的既有 store 照舊能交給 `record_turns`、`build_record_router`；管理端 router 要的是 `RecordAdminStore`，`PostgresRecordStore` 兩個都滿足。

誰看得到什麼由項目決定，本套件只提供依使用者、依 agent、依租戶篩選。項目讓某人看別人的對話之前，呼叫 `record_access` 留紀錄；看某一筆回答時呼叫 `record_answer_access`。

## 最小用法

```python
from dev.record import Actor, CaseStatus, SignalKind
from dev.record.postgres import open_postgres_record_store

async with open_postgres_record_store(conninfo, schema="agent_record") as store:
    for item in await store.review_queue(agent="assistant"):
        print(item.answer.question, [s.kind for s in item.signals])

    reviewer = Actor(user_id="reviewer-1", role="reviewer")
    case = await store.create_case(
        answer_id,
        {"final_assert": ["reply.exists=true"]},
        reviewer,
        reference_answer="正解的原文",
    )
    await store.set_case_status(case.case_id, CaseStatus.ACCEPTED, reviewer)
```

`schema` 必填，由組裝根給。`open_postgres_record_store` 也收 `postgresql+asyncpg://` 這類 SQLAlchemy 格式的連線字串。

## 測試

要 Postgres 的測試讀 `AGENT_KIT_TEST_PG_URL`（指向可建資料庫的帳號），沒設就跳過。每個測試建一個不重複名字的資料庫，結束時刪掉。
