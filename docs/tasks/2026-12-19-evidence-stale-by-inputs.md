---
type: ticket
status: closed
repo: agent-kit
maps_to: [賦能]
session: backend-ak-evidence-fingerprint
dispatched_at: 2026-12-19T15:36:41
closed_at: 2026-12-19T15:44:35
closed_sha: 746f702
---
# 印證的過期改看 agent 的輸入指紋，不看整個 commit

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`graphdoc`（facts 多一個 agent 輸入指紋；`graphdoc-evidence` 記下產生時的指紋、`stale` 改依指紋判定）、README、測試
契約：不適用（kit 內部；欄位寫進 README）
對應：賦能（使用者看不到：文件頁的「過期」只在可能影響結果時出現）
讀取：消費端文件頁拿印證檔的指紋比 facts 的指紋
風險：低（只改過期的判定；舊欄位保留）
舊版 app 相容：不適用（kit；舊印證檔沒有指紋時照舊用 commit 判定）
authorized: 「要」（2026-12-19，使用者對協調 mini-16 (3)；回「過期的判斷要改成只看 agent 程式、提示詞、設定有沒有改嗎？」）

## 一句話

現在只要多一個 commit（連只改 README）印證就全部過期。改成：facts 記一個「這個 agent 的輸入指紋」（它的程式、提示詞、設定檔內容的雜湊），印證檔記產生時對到的指紋；兩者不同才算過期。

## 資訊與規則

1. 指紋涵蓋：組成這個 agent 圖的模組原始碼、登記的提示詞檔、`graphdoc.toml` 與標籤檔、agent 依賴的 kit 版本。範圍由產生器從圖與登記推出；消費端可在 `graphdoc.toml` 加額外路徑
2. facts 由產生器寫，`--check` 已會在程式改了而文件沒重產時紅，所以 facts 的指紋跟得上程式
3. 印證檔寫 `inputs_fingerprint`；`stale` 改成「結果跑在的指紋 ≠ 目前 facts 的指紋」。舊印證檔沒有指紋時退回 commit 判定
4. 消費端文件頁只要比兩個字串，不用知道 git

## 最容易漏的地方

- 指紋漏了某類輸入（例：提示詞檔或共用模組），改了它不會過期、顯示綠，不會有錯誤訊息。每一類輸入各一條「改了就過期」的測試
- 指紋含了時間或絕對路徑，每台機器不同，永遠過期

實際路徑：產生器 → facts（指紋）；測試與評估 → `graphdoc-evidence` → 印證檔（指紋）→ 文件頁比對
寫入端：兩個指紋都由產生器與 `graphdoc-evidence` 寫
驗收分派：執行者自驗（kit 內部）
手冊：不適用（kit，沒有畫面）
資源：手機 無；頻道 無；併主幹 收尾規則；閘門 無；等 無

## 不要做

- 不寫任何項目或客戶的名稱、資料或業務名詞（本 repo 公開）
- 不打 tag（由協調決定）

## 驗收

1. 虛構 agent：只改一份與它無關的 markdown，指紋不變、不過期；改節點程式、提示詞檔、`graphdoc.toml` 各一次，都過期。會紅：漏任一類輸入
2. 兩台路徑不同的 checkout 產出相同指紋
3. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠；README 更新；併 main 並 push，傳 [完成] 後停
- 15:36 session-window：派出 backend-ak-evidence-fingerprint

## 進度

- 15:43 backend-ak-evidence-fingerprint：程式、測試、README 完成。facts JSON 多 `inputs`（每一項輸入的雜湊）與 `inputs_fingerprint`；印證檔最上層與每筆結果多 `inputs_fingerprint`，`stale` 改比指紋。結果當時的指紋由 `graphdoc-evidence` 用 git 讀那個 commit 的 facts 檔，測試與評估端不用改
- 15:43 backend-ak-evidence-fingerprint：驗收 1、2：`graphdoc/tests/test_graphdoc_inputs.py`。虛構 agent 放在真的 git repo，改 markdown、沒用到的模組不過期；節點程式、建圖程式、共用套件、動態載入的節點、提示詞檔、`graphdoc.toml`、標籤檔、額外路徑（檔與目錄）、kit 子套件各改一次都過期。兩個路徑不同的 checkout 指紋相同
- 15:43 backend-ak-evidence-fingerprint：驗收 3：Python 3.11.18 與 3.14.10 整套各 1426 通過、76 跳過（本機沒設 Postgres 位址等）；mypy、import-linter 綠
- 15:43 backend-ak-evidence-fingerprint：graphdoc 的 golden 與 docflow 的三份 facts 已重產

### 暫定決策

- 15:43 backend-ak-evidence-fingerprint：暫定：kit 記用到的子套件的內容雜湊，不記版本號（各子套件的版本號固定是 0.1.0，換 tag 也不變，記版本號會漏）
- 15:43 backend-ak-evidence-fingerprint：暫定：額外路徑的鍵叫 `extra_inputs`，收檔或目錄，不存在就報錯
- 15:43 backend-ak-evidence-fingerprint：暫定：第三方套件版本、執行時讀的資料檔、沒登記的提示詞不自動算，README 寫明要列進 `extra_inputs`（單子沒列這幾類）
- 15:43 backend-ak-evidence-fingerprint：暫定：查不到當時的指紋（淺層 clone、facts 沒進版控、舊版 facts）時比 commit；跑的時候有改動沒提交的一律過期

### 影響

- 消費端的 `--check` 變嚴：agent 的程式改任何一行（含註解）都要重產 facts，以前只有宣告或圖變了才要。指紋要跟得上程式就得如此
- 本 repo 改 `contracts`、`docflow`、`eval`、`prompts` 後要重產 docflow 的 facts，不然測試紅

### diff 審查：

風險低，依分級不開審查子代理。`python-expert` 的清單自查過，沒有新的 `except Exception`，動態取值都註明理由。
- 15:44 session-window：結案 backend-ak-evidence-fingerprint @ 746f702
