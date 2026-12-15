---
type: ticket
status: closed
session: backend-ak-turn-evidence
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-15T23:43:19
closed_at: 2026-12-15T23:53:44
closed_sha: fa1f7f5
---
# 一輪結果的共同形狀：依據與追問

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/record_part.py`（`submit_record_part` 加 `evidence`、`clarify`）、`record/`（`answers` 補兩欄 jsonb、模型、讀寫）、`chat/dev/chat/record_admin.py`（單筆回應帶兩欄）、README 與測試
契約：公開函式只增不改；單筆回應多兩個欄位（舊列為 null）
對應：賦能（共用層；項目接上後紀錄頁才看得到每個 agent 的依據）
風險：中（紀錄表加欄位；setup=False 的環境要先跑 migration）
舊版 app 相容：不適用，函式庫

authorized: 「討論一個議題. pm agent 和 tp1999 問答. 都是 agent . 兩個的數據結構一樣嗎？如果不一樣.為什麼不一樣？可以合併抽象成一個更高的概念嗎？主流怎麼做的？」「照那個方向排」（2026-12-16，使用者對協調 mini-16 (3)；「照那個方向排」回答「要往這個方向排（先在 agent-kit 定『一輪結果』的形狀，再讓兩個 agent 和紀錄頁接上）嗎？」）
解讀（可駁回）：圖裡的領域狀態各自保留，只統一交給核心的「一輪結果」；結果種類（outcome）已由核心的 outcome 事件統一，本單不動。

## 一句話

各 agent 的依據各寫各的（有的記在工具呼叫裡一個特定名字的項目，有的只在圖的狀態裡），紀錄的讀取端只能為某一個 agent 寫死。這張在核心定一個共同形狀：agent 用既有的合併寫入介面交出「依據清單」與「追問」，核心寫進紀錄，單筆回應原樣帶出。

## 資訊與規則

1. `evidence`：清單，每項 `{source, label, url?, excerpt?}`。`source` 是 agent 自訂、可穩定比對的識別（例 `row:123`、`repo:owner/name#path@sha`），`label` 給人看，`url` 與 `excerpt` 可選
2. `clarify`：這一輪在追問時給 `{asked, candidates}`（問了什麼、候選清單，候選可空）；沒有追問就不給
3. 都經 `submit_record_part` 交出，照既有的合併規則（同一輪多次交出時，清單接在後面、`clarify` 後交的蓋前面），核心一次寫入
4. `answers` 補 `evidence`、`clarify` 兩欄 jsonb，照 `_ADDED_COLUMNS` 的方式補舊表；舊列為 null
5. 單筆回應帶 `evidence`、`clarify`（camelCase，null 照實回）；列表不帶
6. 寫入前驗形狀：`evidence` 每項缺 `source` 或 `label`、或 `clarify` 缺 `asked`，在交出時就丟錯並指出哪一項，不等寫入才失敗
7. README 寫：什麼算依據、為什麼不放在 `tool_calls`、遮蔽由 agent 在交出前做（核心不判斷內容）

## 最容易漏的地方

- 只改寫入不改單筆回應：資料進了表，紀錄頁仍拿不到（不會有錯誤訊息）
- 合併規則沒測：同一輪由兩個節點各交一部分依據時，後交的把前交的蓋掉
- `setup=False` 的環境不會自動補欄位：README 的升級說明要列出要跑的 ALTER

實際路徑：節點跑完 → `submit_record_part(evidence=…, clarify=…)` → 核心合併 → 寫入 `answers` → 單筆端點回 `evidence`、`clarify`
寫入端：`submit_record_part` 是唯一寫入端（核心合併後寫）
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不打 tag（協調打）
- 不改項目 repo；不動 outcome 的機制
- 不寫客戶資料、主機位址、密鑰、業務名詞（本 repo 公開）

## 驗收

1. 一輪由兩個節點各交一部分 `evidence`，寫入後兩部分都在、順序照交出順序。會紅：後交的蓋掉前交的
2. 交出缺 `label` 的依據項，當場丟錯且訊息指出第幾項。會紅：寫入時才失敗或靜默寫入
3. 單筆端點帶出 `evidence`、`clarify`；舊表（加欄位前建的）補欄位後舊列回 null。會紅：缺欄或 500
4. 3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 23:43 session-window：派出 backend-ak-turn-evidence
- 23:44 backend-ak-turn-evidence：開工。python-expert skill 本機找不到（Skill 清單與磁碟皆無），照 repo 既有寫法與 CLAUDE.md 規則寫
- 23:53 backend-ak-turn-evidence：完成實作。暫定：`evidence` 項目與 `clarify` 不收規定以外的鍵（之後要放寬是相容改動，收緊不是）；交了空清單存 `[]`、沒交存 null；含 NUL 字元的字串交出時就丟錯（Postgres jsonb 不收，否則整筆紀錄寫不進去）
- 23:53 backend-ak-turn-evidence：驗收 1–3 由 `chat/tests/test_chat_record_evidence.py`、`record/tests/test_record_postgres.py`（新三條）、`tests/test_turn_evidence_end_to_end.py`（寫入後用管理端單筆讀回）覆蓋；突變檢查：合併改回覆蓋、拿掉缺 label 檢查，對應測試都轉紅。3.11、3.14 各 859 passed（本機起 Postgres 容器，0 skip）、mypy、lint-imports、pre-commit 綠
- 23:53 backend-ak-turn-evidence：diff 審查：唯讀子代理，python-expert 本機不存在、載不到，改照一般 Python／psycopg3 實務與 repo 既有寫法。必修 1（分支落後 main、根 README 衝突）已修：rebase 到 origin/main、兩節都留，重跑全綠。可修已修：NUL 字元交出時擋下；README 補「excerpt 只放摘錄、核心不截斷」；測試 import 合併。不修：大小上限（要不要設、設多少屬規則，留協調決定）；直接建構 `NewAnswer` 不驗形狀（唯一寫入端已驗，與其他欄位一致）
- 23:53 session-window：結案 backend-ak-turn-evidence @ fa1f7f5
