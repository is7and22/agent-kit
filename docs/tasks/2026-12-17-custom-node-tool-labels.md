---
type: ticket
status: closed
session: backend-ak-custom-tool-labels
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-16T16:44:40
closed_at: 2026-12-16T16:49:18
closed_sha: ccd145c
---
# 自寫節點的工具也能宣告標籤與對象參數

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：標籤檔讀取、manifest 產生（tools[]）、`turn_timing` 取 target 的地方，與其測試、README
契約：不適用（kit 自己的介面；manifest schema 若要改，照既有升版規則）
對應：賦能（使用者為什麼看不到：消費端流程圖領域層要用 tools[].label 與 target 寫「讀單子：<單號>」）
讀取：消費端讀 manifest tools[] 與紀錄明細 timing.nodes[].toolCalls
風險：低（只多宣告；既有 ToolNode 工具不變）
舊版 app 相容：不適用（kit 內部）

authorized: 「我希望這邊可以同時給開發者和非技術人看. 這邊要是領域透明的」「可以」（2026-12-16，使用者對協調 mini-16 (3)）
authorized: 「確定要處理不需要我確認就直接派工」（2026-12-16，使用者對協調 mini-16 (3)）

## 一句話

v0.21.0 起自寫節點用 `areport_tool_call(name, args)` 回報工具，但 target 照 manifest tools[].target 取，而 manifest 只收 ToolNode 的工具，自寫節點宣告不了，所以消費端（faninsights 小助手）的 toolCalls 只有 name，領域層寫不出對象，也沒有中文標籤。

## 資訊與規則

1. 自寫節點呼叫的工具可以在標籤檔宣告（中文標籤、對象參數名），進 manifest tools[]
2. 有宣告的，回報時照宣告取 target；沒宣告的照舊只記 name
3. graphdoc `--require-declared`：回報了但沒宣告的工具要不要擋，由執行者依既有規則定，寫進 README

## 最容易漏的地方

- 同一個工具名同時被 ToolNode 與自寫節點用：宣告只能有一份，不要產生兩列

實際路徑：標籤檔 → manifest tools[] → 回報取 target → 紀錄明細 toolCalls
寫入端：標籤檔（消費端寫）
驗收分派：執行者自驗
手冊：不適用（kit 無使用者手冊）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 測試：自寫節點的工具在標籤檔宣告後，manifest tools[] 有那一列（label、target 參數名），回報時 toolCalls 帶 target。會紅：manifest 沒收或 target 沒取
2. 測試：沒宣告的工具回報照舊只有 name，不丟例外。會紅：要求一定宣告
3. README 寫自寫節點的工具怎麼宣告
4. 3.11 與 3.14 全套綠、lint-imports、mypy、pre-commit 綠，併 main 並 push，不打 tag，傳 [完成]

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 16:44 session-window：派出 backend-ak-custom-tool-labels
- 16:48 backend-ak-custom-tool-labels：標籤檔 `[tools.<名>]` 加選填 `reported_by = ["<圖節點 id>"]`：寫了就算圖上有（自寫節點回報），進 manifest tools[]（同名只一列，`reported_by` 不進 manifest，schema 不升版），節點 id 不在圖上 raise；執行期取 target 原本就讀 manifest tools[]，不必改
- 16:48 backend-ak-custom-tool-labels：暫定：graphdoc `--require-declared` 不擋沒宣告的回報工具（產生文件時讀不到執行期回報了哪些名字），寫進 graphdoc/README；宣告了但沒寫 `reported_by`、又不在工具節點裡的照舊報錯
- 16:48 backend-ak-custom-tool-labels：驗收 1 `chat/tests/test_chat_custom_node_tool_labels.py`（標籤檔 → build_manifest → copilot router → 紀錄 timing 的 toolCalls 帶 target）、`manifest/tests/test_manifest_layers.py` 兩條（同名一列、reported_by 節點 id 過時 raise）；驗收 2 同一條 chat 測試裡沒宣告的 `other_client` 只記名字；拿掉修正三條都紅。graphdoc 補一條。3.11／3.14 各 902 passed，lint-imports、mypy、pre-commit 綠
- 16:48 backend-ak-custom-tool-labels：風險低，未開 diff 審查子代理。技術 skill `python-expert` 在這台找不到（skill 清單與磁碟都沒有），照既有程式風格寫
- 16:49 session-window：結案 backend-ak-custom-tool-labels @ ccd145c
