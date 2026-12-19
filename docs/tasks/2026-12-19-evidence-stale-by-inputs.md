---
type: ticket
status: dispatched
repo: agent-kit
maps_to: [賦能]
session: backend-ak-evidence-fingerprint
dispatched_at: 2026-12-19T15:36:41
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
