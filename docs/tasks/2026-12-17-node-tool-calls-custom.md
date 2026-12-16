---
type: ticket
status: closed
session: backend-ak-node-tool-calls
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-16T16:28:41
closed_at: 2026-12-16T16:33:12
closed_sha: b05db82
---
# 自寫節點的工具呼叫也記到節點上

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/turn_timing.py`（TurnTimingCollector）、必要時給自寫節點的回報入口，與其測試、README
契約：不適用（kit 自己的介面）
對應：賦能（使用者為什麼看不到：消費端流程圖領域層要用節點上的 toolCalls 寫「讀單子：<單號>」）
讀取：紀錄明細 timing.nodes[].toolCalls（v0.20.2 起輸出）
風險：低（只多記資料；不改流程）
舊版 app 相容：不適用（kit 內部）

authorized: 「我希望這邊可以同時給開發者和非技術人看. 這邊要是領域透明的」「可以」（2026-12-16，使用者對協調 mini-16 (3)）
authorized: 「確定要處理不需要我確認就直接派工」（2026-12-16，使用者對協調 mini-16 (3)）

## 一句話

TurnTimingCollector 只在節點 inputs 是 tool_call 清單時記 tool_calls（`react_loop.tool_calls_of`，即 create_agent 的 tools 節點）。自寫節點在節點內呼叫工具（例：消費端經自己的 client 打 MCP），timing.nodes[] 永遠沒有 toolCalls，而紀錄層的 tool_calls 有。

## 資訊與規則

1. 自寫節點在執行中呼叫的工具，記到那個節點的 NodeTiming.tool_calls（name、target）
2. 機制由執行者定：收 `on_tool_start` 歸到當下節點、或給自寫節點一個回報入口、或兩者；不經 LangChain tool 的呼叫（自己的 client）也要有路可報
3. create_agent tools 節點的既有記法不變

## 最容易漏的地方

- 子圖內節點（`外層/內層`）與平行節點同時跑時，歸屬要對到正確的節點；只測單一節點會漏

實際路徑：自寫節點 → 工具呼叫 → TurnTimingCollector → NodeTiming.tool_calls → 紀錄明細
寫入端：本單新增的回報入口或 callback
驗收分派：執行者自驗
手冊：不適用（kit 無使用者手冊）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 測試：自寫節點內呼叫工具（LangChain tool 與非 LangChain 的回報入口各一），該節點的 tool_calls 有對應的 name 與 target，其他節點沒有。會紅：沒記或記錯節點
2. 測試：兩個平行節點各呼叫一個工具，各自只記到自己的。會紅：歸屬靠「最後一個開始的節點」
3. README 寫自寫節點怎麼回報
4. 3.11 與 3.14 全套綠、lint-imports、mypy、pre-commit 綠，併 main 並 push，不打 tag，傳 [完成]

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 16:28 session-window：派出 backend-ak-node-tool-calls
- 16:32 backend-ak-node-tool-calls：完成。機制兩條都做：`on_tool_start` 沿 run 父子關係歸給最近的節點（自寫節點裡的 LangChain tool）；`report_tool_call`／`areport_tool_call`（custom event `kit_tool_called`）給不經 LangChain tool 的呼叫。create_agent tools 節點照 inputs 記過的不重記。包住子圖的外層節點自己有工具呼叫時也列出（不然那筆會不見）
- 16:32 backend-ak-node-tool-calls：驗收 1、2 在 `chat/tests/test_chat_turn_timing_tool_calls.py`（含子圖內平行節點、tools 節點不重記）。會紅確認：換回舊實作紅 5 條；歸屬改成「最後開始的節點」紅 2 條平行測試。驗收 3 寫在 `chat/README.md` 耗時摘要那段
- 16:32 backend-ak-node-tool-calls：3.11 與 3.14 全套 898 passed、lint-imports、mypy、pre-commit 綠
- 16:32 backend-ak-node-tool-calls：diff 審查：低風險單，不開審查子代理。python-expert skill 在這個 session 載不到（Skill 工具回 Unknown skill），照既有程式風格寫
- 16:33 session-window：結案 backend-ak-node-tool-calls @ b05db82
