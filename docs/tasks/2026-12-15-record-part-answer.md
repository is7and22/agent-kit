---
type: ticket
status: closed
session: backend-ak-part-answer
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-15T18:58:51
closed_at: 2026-12-15T19:03:12
closed_sha: a31fa59
---
# submit_record_part 加 answer：中斷那一輪的回答由 agent 交

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/record_part.py` 的 `submit_record_part` 加選填 `answer`；核心合併時套用；README 與測試
契約：只加帶預設值的參數，既有呼叫照常；不交 `answer` 時回答欄照 v0.13.1（只收 text 事件）
對應：賦能（共用層）
風險：低（新增選填欄位，不交時行為不變）
舊版 app 相容：不適用，函式庫

authorized: 「應該是各自寫一部分.靠介面溝通.核心寫核心該寫的.agent 寫一部分.兩邊合起來才是全部數據」「不是各自寫.是要數據合併一次寫」「不用．依據你的規劃逐步派工」（2026-12-15，使用者對協調 mini-16 (3)）
解讀（可駁回）：回答欄的內容在中斷那一輪只有 agent 知道，屬 agent 那一部分。

## 一句話

項目接 v0.13.1 時發現：一輪以 interrupt 結束（例：請使用者把問題講完整）時，核心的回答欄只收 text 事件，寫成空字串；而項目規則要那一筆的回答欄是卡片上那句話。agent 交得出來，介面缺這一欄。

## 資訊與規則

1. `submit_record_part(answer=...)` 選填；交了就以它為回答欄，同一個欄位以 agent 給的為準（與其他欄位一致）
2. 型別檢查照現有寫法：不是字串丟 `TypeError`
3. 與 `record=False` 並用時照舊零筆

## 最容易漏的地方

- 中斷那一輪核心的寫入路徑與一般結束不同，只測一般結束會漏；要有 interrupt 結束的一輪交 `answer` 的測試
- 續答那一輪交的 `answer` 不得蓋到中斷那一筆

實際路徑：節點在 `interrupt` 前呼叫 `submit_record_part(answer=…)` → 一輪以 interrupt 結束 → 核心合併 → 寫一筆，回答欄是 agent 交的句子
寫入端：回答只由核心寫；agent 經 `submit_record_part` 交
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不打 tag（協調打）
- 不改項目 repo

## 驗收

1. 以 interrupt 結束的一輪交 `answer`：紀錄的回答欄等於交的句子。會紅：空字串
2. 一般結束的一輪交 `answer`：以交的為準；不交時照 text 事件。會紅：不交卻被清空
3. 3.11、3.14 全部測試（含 Postgres）、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 18:58 session-window：派出 backend-ak-part-answer
- 19:02 backend-ak-part-answer：`submit_record_part(answer=)` 選填，不是字串丟 `TypeError`；`write_turn` 交了就以它為回答欄，核心與 `record_turns` 共用。測試 `chat/tests/test_chat_record_part_answer.py`：interrupt 結束交 answer（串流、同步）、續答交的不蓋中斷那筆、一般結束交與不交（核心與 record_turns）、與 record=False 並用零筆；拿掉合併那一行時 5 條紅
- 19:02 backend-ak-part-answer：3.14、3.11 各 804 passed／0 skipped（本機臨時 Postgres 容器，跑完已停），mypy、lint-imports（13 kept）、pre-commit 綠。風險低，未開 diff 審查子代理
- 19:02 backend-ak-part-answer：暫定：技術 skill `python-expert` 在這台載不到（skill 清單與 ~/.claude/skills 都沒有），照現有程式與測試的寫法做
- 19:03 session-window：結案 backend-ak-part-answer @ a31fa59
