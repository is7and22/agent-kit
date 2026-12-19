---
type: ticket
status: closed
repo: agent-kit
maps_to: [賦能]
session: backend-ak-model-guard
dispatched_at: 2026-12-19T14:49:36
closed_at: 2026-12-19T15:07:01
closed_sha: de14981
---
# 模型呼叫的包覆層：送出前遮罩個資、回來後檢查輸出

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`infra`（`LlmRoles` 建出的模型物件外包一層）或 `chat`，由你依框架擴充點定；`graphdoc` 認得這個能力（護欄檢查點的結構欄）；`contracts/dev/contracts/checkpoint.py` 檔頭說明；README；測試
契約：不適用（kit 內部；介面寫進 README）
對應：賦能（使用者看不到：讓每次呼叫模型都繞不過個資遮罩）
讀取：消費端的節點透過 kit 發放的模型物件呼叫模型
風險：中（包在每一次模型呼叫外面；串流、工具呼叫、結構化輸出都要照常）
舊版 app 相容：不適用（kit；不注入遮罩器時行為不變）
authorized: 「Wiki 裡面定義的常用檢驗. 可以提供的應該都要有提供.先列一個清單」「是不是應該封裝一些能力節點提供直接使用？例如：意圖分析或是對話範圍紀錄等？提供預設實作是保證品質的一種方式」「能力的提供會受到依賴實作的框架影響提供方式」「可以規劃派工了」「要」（2026-12-19，使用者對協調 mini-16 (3)；回「現在先派單 A 個資遮罩與輸出檢查、單 B 引用查核嗎」）
協調解讀（可駁回）：判準：每次呼叫都要做的事放在框架繞不過的擴充點；機制由 kit 給，內容（要遮哪些類別、辨識服務）由項目注入；兩個以上的 agent 用到才封裝（目前有兩個 agent 各自在項目裡寫遮罩）。

## 一句話

做一層包在 kit 發放的模型物件外面的護欄：送出前把個資換成代號、回來後換回，並可掛輸出檢查；agent 拿到的模型物件就帶著它，節點不用記得呼叫。graphdoc 從「模型物件有沒有帶這層」判定護欄的「有沒有做」。

## 資訊與規則

1. 遮罩器是介面：輸入文字，回傳遮好的文字與對照表；辨識手段（規則、外部辨識服務）由項目注入。kit 附一個規則式的預設實作與一個假實作給測試
2. 送出前遮、回來後還原；同一次執行內同一個值對到同一個代號
3. 輸出檢查是第二個掛點：模型回來後、交給節點前跑，可拒絕或標記；kit 不附業務規則
4. 照常支援串流、工具呼叫的參數、結構化輸出；遮罩器失敗時不得把原文送出（失敗就停，錯誤訊息講清楚）
5. graphdoc：模型物件帶了這層，護欄檢查點的結構欄判「有接上」；沒帶判「沒接上」
6. 改 `checkpoint.py` 檔頭：「marker 是宣告、不由產生器推」改成兩欄判準（有沒有做由結構推、做對沒有由印證），保留它原本防的事（AI 忘掉的需求也不會有 marker → 沒落點的檢查點仍列出）

## 最容易漏的地方

- 只包了一種呼叫方式（例：只包 invoke），串流或結構化輸出繞過去，不會有錯誤訊息。每種呼叫方式各一條測試
- 遮罩器出錯時退回送原文
- 工具呼叫的參數裡有個資沒遮

實際路徑：節點 → kit 發放的模型物件 → 遮罩 → 模型 → 輸出檢查 → 還原 → 節點
寫入端：遮罩器由項目注入；對照表只在一次執行的記憶體裡，不落地
驗收分派：執行者自驗（kit 內部）
手冊：不適用（kit，沒有畫面）
資源：手機 無；頻道 無；併主幹 收尾規則；閘門 無；等 無

## 不要做

- 不寫任何項目或客戶的名稱、資料或業務名詞（本 repo 公開）；測試用虛構的人名
- 不打 tag（由協調決定）
- 不動消費端

## 驗收

1. 假模型記下收到的內容：invoke、串流、結構化輸出、工具呼叫參數四種，收到的內容都沒有測試人名，節點拿到的回答人名已還原。會紅：任一種呼叫方式沒包
2. 遮罩器丟錯：模型沒有被呼叫。會紅：退回送原文
3. graphdoc：帶與不帶這層的兩張虛構圖，護欄結構欄分別是有接上、沒接上
4. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠；README 更新；併 main 並 push，傳 [完成] 後停
- 14:49 session-window：派出 backend-ak-model-guard

## 進度

- 15:05 backend-ak-model-guard：完成 `dev.infra.llm_guard.ModelGuard`，包在模型物件上；`LlmRoles(guard=...)`、`autoconfigure(llm_guard=...)` 注入，不給時行為不變。graphdoc 的護欄檢查點看得到有沒有帶
- 15:05 backend-ak-model-guard：暫定：介面放新檔 `contracts/dev/contracts/model_guard.py`，單子的範圍沒列（graphdoc 依邊界設定不能 import `dev.infra`）
- 15:05 backend-ak-model-guard：暫定：代號由每個 `ModelGuard` 的隨機金鑰算出，同值同代號，不必跨節點傳對照表（對照表含原文，不落地）。多個角色要共用同一個 `ModelGuard`
- 15:05 backend-ak-model-guard：暫定：掛了輸出檢查時串流收齊、檢查過才交出去，沒有逐字出現的效果（先送出去的字收不回來）。只掛遮罩時照常逐字
- 15:05 backend-ak-model-guard：暫定：graphdoc 看到只有部分模型物件帶遮罩時判沒接上，並列出沒帶的節點；模型都沒帶、也沒有其他宣告時，`--require-declared` 照舊擋下
- 15:05 backend-ak-model-guard：暫定：`autoconfigure` 同時給 `llm` 與 `llm_guard` 丟 `ValueError`（自己給的模型先 `wrap`）
- 15:05 backend-ak-model-guard：已知限制寫在 `infra/README.md`：追蹤與快取記到原文、圖片與檔案不遮、工具宣告與 `stop` 等呼叫參數不遮、內建規則認不出人名與地址；graphdoc 看不到函式裡才建的模型
- 15:05 diff 審查：唯讀子代理，載 `python-expert`（有載到）。必修 4 項都已修並補測試：一長串號碼被當成 base64 放行、數字型別的參數沒遮、graphdoc 看不到備援模型／middleware／`LlmRoles` 裡沒帶護欄的模型、只有輸出檢查也被說成有遮罩。可修 9 項：8 項改程式，其他呼叫參數不遮一項寫進 README。修正後沒有再開第二輪審查，以新增的測試與全套測試確認
- 15:05 backend-ak-model-guard：驗收 1、2 在 `infra/tests/test_infra_llm_guard.py`，驗收 3 在 `graphdoc/tests/test_graphdoc_structure.py`
- 15:07 session-window：結案 backend-ak-model-guard @ de14981
