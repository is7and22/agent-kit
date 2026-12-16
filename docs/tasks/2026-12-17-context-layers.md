---
type: ticket
status: closed
session: backend-ak-context-layers
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-16T13:41:22
closed_at: 2026-12-16T14:02:48
closed_sha: a68d206
---
# 上下文管理分兩層：外層的對話摘要與整段上限、子圖內只改送出內容的裁剪

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/react_loop.py`（子圖允許只改送出內容的 middleware；會改狀態的維持建構時擋）、`chat/dev/chat/intent_router.py` 與一個給自組外層圖用的掛點（新模組或函式，名稱你定）、`manifest`／`graphdoc` 認得新節點、README、測試
契約：公開函式只增不改；v0.19.0 在子圖擋 SummarizationMiddleware、thread_limit 的行為保留（錯誤訊息改成指向外層的掛法）
對應：賦能（長對話與一輪讀很多資料時不爆上下文；使用者看不到）
風險：中（改送給模型的內容；裁錯會讓回答少依據）
舊版 app 相容：不適用，函式庫

authorized: 「要.但是如何補？主流怎麼做？這個幫我生成一個md 紀錄追蹤」「或是我們乾脆一個現成的harness 框架？不用自己開發那麼多」「紀錄下.星期四處理.你說的改變不大.只是多用langchain 一些功能」（2026-12-16，使用者對協調 mini-16 (3)）
authorized: 「第 1 題原本打算直接掛 LangChain 現成的 middleware，這部分要另開一張單處理 這不是在原本的修改清單嗎」「摘要放在外層感覺比較合理」「要」（2026-12-16，使用者對協調 mini-16 (3)；「要」回答「照這個範圍補派給 agent-kit 嗎？」：外層放對話摘要與整段對話上限，子圖只允許只改送出內容的輪內裁剪，驗收含前文真的變短）
解讀（可駁回）：本單補完 docs/tasks/2026-12-17-create-agent-loop.md 規則 2「middleware 原樣掛上」沒做到的那一半；kit 仍不設預設值。

## 一句話

v0.19.0 的子圖裡，摘要刪掉的前文只刪在子圖、外層存的對話照舊，所以被擋下來。改成兩層：輪與輪之間的對話摘要與整段對話上限放在外層（對話狀態所在的那一層），同一輪迴圈裡只允許「只改這次送給模型的內容、不改存起來的資料」的裁剪。

## 資訊與規則

1. 外層：kit 提供掛點，讓 `IntentRouter` 與項目自組的外層圖都能掛「對話摘要」（用 LangChain 的 SummarizationMiddleware 或同等做法，參數照它的）與「整段對話上限」（thread 層的計數存在外層 state，跨輪保留）。摘要在進子圖之前做，結果存回外層的對話
2. 撞到整段對話上限：不丟錯，照 v0.19.0 上限的收尾方式回一句並記 `limit_reached`（哪個上限看得出來）
3. 子圖：允許只改送出內容的 middleware（例 LangChain 的 context editing／`ClearToolUsesEdit`，或 `wrap_model_call` 只改 request 的自訂 middleware）；會改 state 的（`RemoveMessage`、改 messages）維持建構時擋，錯誤訊息指向外層掛點
4. 領域層顯示：摘要或裁剪真的起作用時，產生 v0.19.0 那份結果文字（例「前文太長，已精簡」）；沒起作用不出現
5. 紀錄：存的對話與 `answers` 照原文；只有送給模型的內容被換掉
6. README：兩層各放什麼、各舉一例（40 輪長對話、同一輪讀 6 份資料）

## 最容易漏的地方

- 摘要存回外層時把這一輪的新問題一起摘掉：下一輪接不上剛問的題，不會有錯誤訊息
- 子圖裁剪改到 state：紀錄裡的工具結果變成「已讀」字樣，事後核對看不到原文
- 外層計數用 run 內的 state：每輪歸零，整段上限永遠不會撞到

實際路徑：外層圖（IntentRouter 或項目自組）→ 對話摘要／整段上限掛點 → 子圖（create_agent 加 kit_loop 加只改送出內容的 middleware）→ 模型
寫入端：外層掛點是唯一改存起來的對話的地方
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不設任何預設的上限、摘要門檻
- 不打 tag，不改項目 repo
- 不寫客戶資料、主機位址、密鑰、業務名詞（本 repo 公開）

## 驗收

1. 外層掛摘要（門檻設小）跑 5 輪：第 6 輪送給模型的訊息數與字數比沒掛時少，且含摘要那一則；存起來的外層對話也變成摘要後的形狀。會紅：前文沒變短，或只在子圖變短
2. 外層掛整段上限 3：第 4 輪撞到、回收尾句、`limit_reached` 標出是整段上限。會紅：每輪歸零沒撞到
3. 子圖掛只改送出內容的裁剪：同一輪第 7 次模型呼叫收到的舊工具結果是替換字樣，而 `answers` 與 checkpoint 裡是原文。會紅：存的資料被改
4. 子圖掛 SummarizationMiddleware 仍在建構時報錯，訊息指向外層掛點。會紅：靜默失效
5. 3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 13:41 session-window：派出 backend-ak-context-layers
- 13:50 backend-ak-context-layers：開工。python-expert skill 在這台的 Skill 清單與檔案系統都找不到，照 python 慣例寫，diff 審查載不到同理
- 13:58 backend-ak-context-layers：實作完成。外層掛點是新模組 `dev.chat.thread_context`：`ThreadContext(summarization=SummarizationMiddleware(...), turn_limit=ThreadTurnLimit(max_turns=, reply=))`，`IntentRouter` 加選填 `thread_context=`，自組外層圖用 `add_to(builder, then=...)`。節點取 middleware 形狀的名字（`ThreadTurnLimit.before_agent`、`SummarizationMiddleware.before_agent`），manifest／graphdoc 當框架節點；整段上限的路由進 `ROUTE_LABELS`。`ChatState`／`ChatAgentState` 加 `thread_turns`（外層計數，跨輪保留）。摘要只摘這一輪之前的對話（從最後一則使用者訊息切），這一輪原樣接回。子圖：kit 在最內層加只讀 request 的探針，送出內容跟 state 不同就發 custom event，`turn_timing` 記成模型節點的 `context_trimmed`（一輪只記一次）；子圖擋 SummarizationMiddleware、thread_limit 保留，錯誤訊息指向 `ThreadContext`／`thread_context=`。驗收 1–4 在 `chat/tests/test_chat_context_layers.py`；3.11、3.14 全套 892 passed、mypy、lint-imports、pre-commit 綠
- 13:58 backend-ak-context-layers：暫定：`ThreadHistoryReader` 不把摘要訊息（LangChain 以使用者訊息身分存）送給前端（不濾的話重開對話會看到一則英文摘要掛在使用者名下）；整段上限以「一次 run」為一輪，agent 主動開場也算（前端每次進頁 `run({})` 會耗一輪，要不要排除請協調定）；manifest 的 `domain_lines` 改成非技術層節點有結果時標籤照出、結果接後面（子圖的模型節點記 `context_trimmed` 時不蓋掉標籤）；撞整段上限的領域句沿用 `limit_reached` 那句「查到上限，用手上的資料回答」
- 13:58 backend-ak-context-layers：diff 審查：唯讀子代理（python-expert 載不到，同上）。必修 2 條已修：(1) 原測試抓不到「新問題被一起摘掉」，補前端工具結果回來那一輪的測試，切點改壞時會紅；(2) 子圖裁剪每次模型呼叫都記一次、且蓋掉模型節點標籤，改成一輪只記一次、標籤照出。可修已修：整段上限的路由不必宣告（進 `ROUTE_LABELS`）、README 寫明任何換掉送出內容的修改都記 `context_trimmed`、摘要門檻只算這一輪之前。留著的：agent 主動開場也算一輪（見暫定）；resume 不計數靠 LangGraph 不從 START 重跑，沒另寫測試。範圍外（既有問題，建議另開單）：舊的前端工具呼叫每一輪都會再送一次 `client_tool_call`，`_stream` 的去重只在同一次 stream 內有效
- 14:01 backend-ak-context-layers：照協調裁定改：(1) 整段上限只算使用者送出的提問，沒有使用者訊息的 run（進頁開場、前端工具帶結果回來、resume）不計數也不擋；路由改讀這一輪寫的 `thread_limit_hit`（`ChatState`／`ChatAgentState` 加欄位），補「進頁開場 3 次再問 3 題」測試，改回全部計數時會紅；(2) 整段上限的結果種類另立 `thread_limit_reached`（領域層「這段對話已到上限」），outcome 仍記 `limit_reached`，紀錄看 effect 分得出是哪個上限；`test_chat_react_loop.py::test_effect_ids_match_the_manifest_texts` 是 id 同步守衛，跟著補上新 id；(3) README 加「重新載入時，摘要之前的訊息不會回到畫面」。3.11、3.14 全套 894 passed、mypy、lint-imports、pre-commit 綠
- 14:02 session-window：結案 backend-ak-context-layers @ a68d206
