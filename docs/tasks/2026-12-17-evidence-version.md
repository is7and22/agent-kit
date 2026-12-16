---
type: ticket
status: closed
session: backend-ak-evidence-version
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-16T13:25:22
closed_at: 2026-12-16T13:31:18
closed_sha: 7eb3f82
---
# 依據帶版本，管理端看紀錄時標出「此後已改過」

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/record_part.py`（`submit_record_part` 的 evidence 每項多收選填的 `version`、`readAt`，並驗格式）、`chat/dev/chat/record_admin.py`（`build_record_admin_router` 多收選填的 `evidence_changed`，單筆回應的每項依據多 `changedSince`）、`record/` 的模型與 postgres 存法（evidence 是 jsonb，照存，不加欄位）、README、測試
契約：公開函式只增不改；evidence 舊格式（沒有 version）照收照回
對應：賦能（事後核對回答時看得出依據後來有沒有改過；畫面是各項目的事）
風險：低（只加選填欄位與一個選填注入點）
舊版 app 相容：不適用，函式庫

authorized: 「要」（2026-12-16，使用者對協調 mini-16 (3)；回答「單子以外的檔案，依據要帶 sha（連到當時那一版）嗎？」）
authorized: 「可以」（2026-12-16，使用者對協調 mini-16 (3)；回答「沒有版本管理的來源，依據要記讀取時間和內容雜湊（有 updatedAt 的一併記），點開時有變動就標『此後已改過』嗎？」）
authorized: 「共用要抽象到 agent kit」（2026-12-15，使用者對協調 mini-16 (3)）

## 一句話

依據現在只記「是哪份、叫什麼、摘錄」，看不出回答當時讀的是哪一版。加三種版本記法，並讓管理端讀單筆時能問項目「這份依據之後改過沒」。

## 資訊與規則

1. evidence 每項多兩個選填欄位：
   - `version`：`{kind, value}`，`kind` 只能是 `commit`（git 的 40 字 sha）、`updated_at`（來源自己的更新時間，ISO 8601 帶時區）、`content_hash`（讀到的內容雜湊，形如 `sha256:<hex>`）
   - `readAt`：讀到的時間，ISO 8601 帶時區
   - 格式不對（kind 不在三種、commit 不是 40 字 hex、時間沒時區）時 `submit_record_part` 丟錯，跟現在 source、label 空字串的處理一樣
2. 有 git 的來源，`url` 由 agent 寫成指向那個 commit 的連結；kit 不組 url
3. `build_record_admin_router(evidence_changed=...)`：選填，`(agent_id, evidence_item) -> bool | None`，可以是 async。讀單筆時對每項有 `version` 的依據呼叫一次，結果放 `changedSince`；沒注入、沒有 `version`、回 None、或呼叫丟錯時 `changedSince` 為 null（丟錯記 warning，不讓整筆 500）
4. 一筆多項依據時並行呼叫，總時間有上限（你定，寫進 README）；超過的那幾項 null
5. 列表端點不呼叫（只有單筆）
6. README：三種 kind 各舉一例（repo 的 ADR、GitHub Project 的工作項目、重新匯入會覆蓋的知識庫條目），與 `evidence_changed` 的寫法

## 最容易漏的地方

- `evidence_changed` 一項慢就拖住整筆詳情：沒有總時間上限時畫面轉圈，不會有錯誤訊息
- 合併多個節點交的 evidence（`record_part.py` 的接在後面）時新欄位被丟掉
- 舊紀錄的 evidence 沒有 version：單筆回應要照回，不能因為少欄位壞掉

實際路徑：節點 `submit_record_part(evidence=[{..., version, readAt}])` → 核心合併寫 `answers.evidence` → 管理端單筆 → `evidence_changed` → 回應每項多 `changedSince`
寫入端：`submit_record_part` 是唯一寫 evidence 的地方
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不打 tag（協調打）
- 不改項目 repo
- 不碰 `chat/dev/chat/flow_builders.py`、`open_exit.py`（backend-ak-create-agent 在改）
- 不寫客戶資料、主機位址、密鑰、業務名詞（本 repo 公開）

## 驗收

1. 三種 kind 各交一項，存進去讀回來一致；kind 錯、commit 39 字、時間沒時區各丟錯。會紅：格式沒驗
2. `evidence_changed` 對 A 回 True、B 回 False、C 丟錯、D 超時：單筆回應依序 true、false、null、null，HTTP 200。會紅：丟錯變 500 或卡住
3. 舊格式 evidence（沒 version）照回，`changedSince` null；列表端點沒有呼叫 `evidence_changed`。會紅：舊紀錄壞掉或列表變慢
4. 3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 13:25 session-window：派出 backend-ak-evidence-version
- 13:26 backend-ak-evidence-version：開工。python-expert skill 本機載不到，照項目 CLAUDE.md 與既有程式風格寫
- 13:30 backend-ak-evidence-version：實作完成
  - 交出時驗：`version` 只收 `{kind, value}`；commit 40 字 hex（大小寫都收）；updated_at 與 `readAt` 用 `datetime.fromisoformat` 解析且要帶時區；content_hash 要 `sha256:` 加 64 字 hex
  - 暫定：content_hash 只收 sha256、長度要 64（單子寫「形如 sha256:<hex>」；先收緊，日後放寬算相容）
  - 暫定：時間上限參數 `evidence_changed_timeout`（秒，預設 2），單子要求「你定」；同步的 `evidence_changed` 放執行緒跑，逾時不等它
  - 暫定：`evidence_changed` 回傳不是 bool 的（例字串）當 null
  - 單筆每項依據一律多 `changedSince` 鍵（沒注入是 null），所以改了既有兩個測試的比對（`chat/tests/test_chat_record_evidence.py`、`tests/test_turn_evidence_end_to_end.py`），只加這個鍵；README 相容性變更寫明讀取端要忽略它
  - record/ 存法不變（jsonb 照存），只改註解與 README
  - 驗收 1–3：`chat/tests/test_chat_record_evidence_version.py`；真的 Postgres 寫入再讀回：`tests/test_evidence_version_end_to_end.py`
  - 驗收 4：3.14、3.11 各 906 passed（本機 Docker 起 Postgres，PG 測試有跑）；mypy、lint-imports（13 kept）、pre-commit 綠
  - diff 審查：低風險單，不開
- 13:31 session-window：結案 backend-ak-evidence-version @ 7eb3f82
