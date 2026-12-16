---
type: ticket
status: closed
session: backend-ak-chat-tests-audit
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-16T14:02:56
closed_at: 2026-12-16T14:10:32
closed_sha: e71924d
---
# 盤點 chat 模組的測試：刪掉重疊的，覆蓋不能降

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/tests/` 與 `chat/dev/chat/` 對應的測試；只刪或併測試，不改 `chat/dev/` 的程式
契約：無（只動測試）
對應：賦能（測試維護成本；使用者看不到）
風險：低（只動測試；覆蓋率與逐條對照守住偵測力）
舊版 app 相容：不適用，函式庫

authorized: 「892 個測試 為什麼這麼多？是不是膨脹了？」「要」（2026-12-16，使用者對協調 mini-16 (3)；「要」回答「要派一張單盤點 chat 的測試、刪掉重疊的嗎？」）
解讀（可駁回）：只盤 chat（10ac35a 時收集 417 筆，占全套近一半）；其他模組不在本單。目標是拿掉重疊，不是湊數字，盤完沒有重疊就照實回報「不刪」。

## 一句話

chat 的測試是 create_agent 換掉自寫迴圈之前一路累積的。逐支看它守哪個行為，同一個行為已有別支守住的刪或併；守著已經不存在的行為（舊迴圈的節點名、已拿掉的路徑）的刪。

## 資訊與規則

1. 先列清單：每支測試一行，寫它守的行為（一句話，不寫測試名）。以行為分組，一組兩支以上的才是候選
2. 刪的判準：同組裡另一支在同樣的輸入下斷言同一件事或更嚴的事；或它守的行為在 `chat/dev/` 已不存在。只是「看起來像」不算
3. 參數化：同一支帶多組參數，各組押的是同一個邊界的才併；門檻的 limit-1、limit、limit+1 三點要留
4. 契約測試、端到端（`*_end_to_end`）、相容性（conformance）的測試不併進單元測試
5. 刪掉的每一支，在進度寫一行：測試名 → 由哪一支守（或「行為已不存在：哪個 commit 拿掉的」）

## 最容易漏的地方

- 兩支斷言看起來一樣，但一支走 3.11 的分支、或一支走 resume 路徑：刪了就沒人守那條路，不會有錯誤訊息。所以要用覆蓋率比，不只看斷言
- 名字像舊迴圈的測試，其實在守 kit_loop middleware 的同一個行為：先確認行為真的不在了

實際路徑：無（只動測試）
寫入端：無
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不改 `chat/dev/` 的程式；發現程式問題記進度，不修
- 不為了降數字刪守著邊界或錯誤路徑的測試
- 不打 tag

## 驗收

1. 進度有分組清單與每支刪除的對照行（規則 5）。會紅：有一支刪了而對照行空著
2. `chat/dev/` 的行覆蓋率與分支覆蓋率，刪前刪後在 3.11、3.14 都不降（`uv run --with pytest-cov pytest --cov=chat/dev --cov-branch chat`，前後數字寫進進度）。會紅：任一數字降了
3. 3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；進度寫刪前刪後的測試數；併 main 並 push，傳 [完成] 後停

## 進度
- 14:02 session-window：派出 backend-ak-chat-tests-audit
- 14:08 backend-ak-chat-tests-audit：開工。python-expert skill 在這台的 Skill 清單與檔案系統都找不到，照 python 慣例改；風險低，不開 diff 審查子代理
- 14:08 backend-ak-chat-tests-audit：盤完 31 個檔、332 支測試函式（收集 419 筆）。刪 9 支、併 2 支（共拿掉 10 筆收集），其餘各守不同的輸入或不同的斷言，不刪。每支刪掉的都先用逐支覆蓋（`--cov-context=test`）比過：3.11 上被刪那支覆蓋到的 arc 全在守護它的那支裡（run_config 那支測 `dev.contracts`，不在 `chat/dev` 量測範圍，只看斷言）
- 14:08 backend-ak-chat-tests-audit：刪除對照
  - `test_chat_agui.py::test_no_binding_verifier_means_no_verification` → `test_chat_agui.py::test_run_streams_agui_events`（同一個 `_app()`、同一個請求，後者斷言 200 之外還驗事件與回覆）
  - `test_chat_agui.py::test_history_decisions_default_to_empty_without_a_resolver` → 併進 `test_chat_agui.py::test_history_route_is_reachable_when_checkpointer_is_wired`（同一個 app 與 threadId，補一行 `resolvedDecisions == []`）
  - `test_chat_react_loop.py::test_settings_that_silently_fail_in_a_flow_are_refused`（3 組參數）→ `test_chat_context_layers.py::test_state_changing_context_middleware_is_refused_and_points_outward`：ModelCallLimit(thread_limit)、Summarization 兩組原本就在、斷言更嚴（訊息要指向 `ThreadContext` 與 `thread_context=`）；ToolCallLimit(thread_limit) 那組併進來，走同一個分支、訊息相同
  - `test_chat_client_tool_call_events.py::test_一次呼叫_START_與_END_各恰好一次_線材欄位是_camelCase` → `test_chat_agui.py::test_client_tool_call_maps_to_tool_call_events`（經 `encode_sse` 斷言完整事件序列、`toolCallId`、`toolCallName`）
  - `test_chat_client_tool_call_events.py::test_ARGS_串接起來等於完整參數` → 同上（恰好一個 ARGS、delta 解回完整參數）
  - `test_chat_client_tool_call_events.py::test_同一個_id_重複上來只送一組` → 同上（同一個 id 送兩次，完整序列只有一組；重複幾次是同一個邊界）
  - `test_chat_client_tool_call_events.py::test_沒有工具呼叫時一個_TOOL_CALL_事件都不發` → `test_chat_agui.py::test_text_chunks_get_message_boundaries`（文字加 done，斷言完整事件序列，沒有 TOOL_CALL）
  - `test_chat_confirm_gate_end_to_end.py::test_tool_absent_from_the_policy_is_blocked_not_allowed` → `test_chat_confirm_gate_end_to_end.py::test_write_tool_is_not_sent_before_confirmation`（政策是放行白名單，兩支都是「工具不在 `{"read_field"}` 裡」，斷言相同；單元層另有 `test_chat_confirm_gate_policy.py::TestNeedsConfirm::test_a_tool_nobody_declared_still_needs_confirm`）
  - `test_chat_run_config.py::test_none_fields_are_omitted_not_set_to_none` → `test_chat_run_config.py::test_minimal_config_has_only_thread_id`（同一個 `RunContext("t1")`，後者斷言整份 config 相等）
- 14:08 backend-ak-chat-tests-audit：沒找到守著已不存在行為的測試。名字或註解提到舊迴圈的（`model`「舊名 agent」、`kit_loop.after_agent`）斷言的都是 create_agent 現行的節點名；`progress_from_context` 舊版物件形狀的 meta 程式仍支援，留著
- 14:08 backend-ak-chat-tests-audit：覆蓋率（`uv run --with pytest-cov pytest --cov=chat/dev --cov-branch chat`，Stmts／Miss／Branch／BrPart）
  - 3.11：刪前 3106／299／1056／124，刪後 3106／299／1056／124；覆蓋到的 arc 集合 4818 條，前後相同
  - 3.14：刪前 3106／300／1056／124，刪後 3106／300／1056／124；arc 集合 7801 條，有 3 條在 `record_admin.py` 273–282 互換，兩次刪後的執行之間也一樣互換（`asyncio.wait` 的 `done` 是 set，迭代順序不固定），跟本單無關
- 14:08 backend-ak-chat-tests-audit：測試數：chat 收集 419 → 409；全套 3.11、3.14 都是 894 → 884 passed、58 skipped。mypy、lint-imports、pre-commit 綠
- 14:08 backend-ak-chat-tests-audit：分組清單（每支一行、寫守的行為；「〔組〕」是兩支以上守同一件事、進候選的，判定寫在組尾）
  - agui 協議轉換（純函式）
    - 〔組〕事件序列的形狀：文字分塊包成一則訊息、共用 messageId、RUN_STARTED／RUN_FINISHED 欄位｜沒有工具呼叫時不發 TOOL_CALL（刪，序列斷言已涵蓋）
    - 只有工具事件的一輪不留空訊息
    - interrupt 結尾轉成 RUN_FINISHED{outcome: interrupt}、外殼整包進 metadata
    - interrupt 的 payload 不是 dict 時包一層
    - error 事件轉 RUN_ERROR
    - 〔組〕用戶端工具呼叫轉成 START／ARGS／END、欄位 camelCase、重複 id 只送一組｜單一呼叫 START、END 各一次（刪）｜ARGS 串接等於參數（刪）｜同一 id 重複只送一組（刪）
    - 兩個呼叫各自成對、不交錯
    - 真的 `_stream` 在多層 on_chain_end 下只送一次 client_tool_call
    - 來源沒送 done 也收尾
    - 來源中途丟例外以 RUN_ERROR 收尾
    - 不可序列化的事件以 RUN_ERROR 收尾
  - agui resume 線材：陣列取 payload｜cancelled 轉 {cancelled: true}｜多筆 422｜其他形狀（含已停收的 forwardedProps 旁路）
  - agui router
    - /info 宣告 interrupts 能力
    - 〔組〕/run 串流出事件與回覆｜沒給綁定驗證就不驗、照常 200（刪，同一請求、前者斷言更多）
    - 認證失敗 401
    - 缺 tenant 或 user 的身分 401（4 組）
    - 缺 threadId 422
    - SSE 分隔符只用 LF
    - resume 與 run 用同一包參數呼叫 agent
    - agui 模組不載入 infra、eval、langfuse（獨立行程）
    - callbacks、身分、binding_ref 在 run 與 resume 都原樣傳給 agent（2 組）
    - 綁定驗證拒絕時不碰 agent
    - 綁定驗證拿到前端原值（在命名空間化之前）
    - 多 agent：/info 列全部｜未知 id 404｜單 agent 時 id 對不上仍分派｜命名空間用分派到的 id｜綁定驗證各 agent 分開｜重複 id 建構時丟錯
    - 〔組〕歷史端點接上 checkpointer 時可達、鍵齊｜沒注入 resolver 時 resolvedDecisions 是空清單（併入前者）
    - 歷史回出跑完的那一輪訊息
    - 沒 checkpointer 時歷史 404
    - 歷史缺 threadId 422
    - 歷史也跑綁定驗證
    - 歷史用注入的決定解讀器
    - 外來裝飾器包住 /run 時 openapi 照常建得起來
    - 沒 rate_limit 時路徑不變
  - 執行核心與三種入口（core）
    - 串流：STEP 事件成對連號、metadata 只放宣告欄位、STEP_FINISHED 數字等於紀錄的耗時摘要、RUN_FINISHED.result
    - 節點出錯：該步帶 errorCode 收尾、RUN_ERROR 不洩漏、紀錄一筆 error
    - 沒給 manifest 時事件與舊版相同
    - 狀態級不送 snapshot
    - 內容級只送 emits 節點的產出
    - 完整級每一步送輸入與結果
    - 沒注入 detail_of 視同狀態級
    - 狀態級身分帶 playground 入口仍不送 snapshot（入口不放寬級別）
    - detail_of 丟錯時退回狀態級
    - detail_of 收到身分與入口
    - 三個入口各寫一筆、欄位相同
    - /invoke 預設不掛
    - /invoke 出錯不洩漏、仍寫一筆
    - record_turns 與核心紀錄同時接只寫一筆
    - MCP 進度逐步遞增、結束後不再送
    - MCP 沒 token 不送進度
    - progress_from_context 讀舊版物件形狀的 meta
    - progress_from_context 讀 SDK v2 的 dict meta 並送出
    - SDK v2 沒 token 或在請求外回 (None, None)
    - dict meta 的鍵：progress_token、progressToken、非法值、空（4 組）
    - MCP 身分缺 tenant 丟錯
    - 核心串流中途關掉記一筆 cancelled
    - 舊接法自訂事件照舊轉 CUSTOM
  - record_turns 與 record router（record）
    - 一輪結束先寫回答再送終止事件、欄位齊
    - 紀錄事件轉成 AG-UI CUSTOM
    - 沒包的 agent 不寫
    - 節點送的系統訊號連到該筆回答
    - interrupt 與 resume 各記一筆、屬性轉給原 agent
    - 沒終止事件記 incomplete
    - 斷線記 cancelled、帶已送出部分
    - user_id 含冒號照記
    - 例外照記 error 並重新丟出
    - store 失敗不影響這一輪
    - 身分缺角色不寫
    - 對自己的回答送回饋
    - 回饋拒絕：別人的回答、未知 agent、使用者送系統訊號、note 過長（4 組）
    - answers 端點只回呼叫者自己的
    - 兩節點的耗時摘要：順序、token、入口
    - 沒注入入口時 entry 為空
    - 子圖裡的模型呼叫歸到內層節點
    - 同一節點跑兩次記兩項
    - 原本的 callbacks 照收事件、共用 list 不被改
    - 收集途中丟錯照寫回答、摘要空
    - 算摘要丟錯照寫回答
    - entry_of 丟錯照寫回答
    - 用量從 llm_output 取得
    - 模型包在 chain 裡且串流時 token 仍歸到節點
  - agent 交的紀錄部分（record_part）
    - 三個入口合併 agent 交的遮蔽、引用、角色，不留原文
    - 不交時沿用核心的值
    - 身分沒角色、agent 交了照寫且不記 error
    - 兩邊都沒角色不寫並記 error
    - record=False 三入口都不寫、不記 error（2 組：身分有無角色）
    - record=False 後丟例外不留失敗紀錄
    - 中途失敗帶到已交的部分
    - 中途取消一筆 cancelled 帶已交部分；record=False 時零筆（2 組）
    - 舊接法 record_turns 也合併
    - 舊接法 record=False 不寫
    - 後交的逐欄蓋前面、沒交的欄位不動
    - 一輪之外交的丟棄不出錯
    - 壞值丟錯（6 組）
    - tool_calls 交出時複製
    - 巢狀收集記 warning
  - 回答欄（record_part_answer）
    - 以 interrupt 結束的一輪回答欄是 agent 交的、續答不蓋它（run、invoke 2 組）
    - 不交時中斷那筆是空字串
    - 一般結束：交了用交的、沒交用 text 事件（核心與舊接法 × 交與不交，4 組）
    - 交空字串也算交了
    - 與 record=False 並用不寫
    - 非字串丟 TypeError（3 組）
    - 後交的 answer 蓋前面
  - 人的決定（record_decision）
    - 續答那筆帶決定、跟中斷那筆的 id 對得上（run、invoke 2 組）
    - 認不得或取消的決定記成 cancel（4 組）
    - 決定的角色跟 agent 交的角色
    - interruptId 對不上的續答不寫
  - 依據與追問（record_evidence）
    - 兩節點各交依據，照順序都在、單筆端點帶出
    - 沒交時寫 None、單筆回 null
    - 列表不帶依據與追問
    - 合併：依據接在後面、追問後交的蓋前面
    - 空清單照存
    - candidates 預設空
    - 缺 label 當場丟錯、指出第幾項、暫存不進
    - 形狀錯當場丟（13 組）
    - 交出後節點改 list 不影響紀錄
    - 字面 `\u0000` 照收
    - 選填欄位給 None 時拿掉
    - RecordPart 舊建構方式照常
  - 依據版本（record_evidence_version）
    - 三種 kind 跨節點合併、欄位都在
    - 三種 kind 從單筆讀回不變
    - version、readAt 格式錯當場丟（12 組）
    - version 交出時複製
    - changedSince 依位置：true、false、丟錯、超時
    - 同步呼叫卡住被時限切掉
    - 同步回 awaitable 與非 bool
    - 舊格式回 null、列表不問
    - 時限要大於 0
  - 管理端（record_admin）：單筆留查看紀錄並回全文｜追蹤連結過期無網址｜沒注入不給連結｜無權讀單筆 403｜無權列出 403｜單一租戶讀別租戶單筆 404｜列表把租戶範圍交給 store｜列表欄位與篩選轉交｜別的 agent 的回答 404｜查看紀錄寫失敗不給內容｜async 範圍與空範圍｜壞設定建構時丟錯｜RecordScope 正規化、拒字串｜無時區的時間範圍 422
  - 上下文兩層（context_layers）
    - 外層摘要讓第 6 輪變短且存的是摘要後形狀
    - 摘要不吞這一輪的提問
    - 摘要效果只出一次、沒作用時不出
    - 歷史讀取不把摘要當使用者訊息
    - 整段上限第 4 輪撞到、看得出是哪個上限
    - 撞到之後繼續回上限句、別的 thread 從 0 算
    - 沒有使用者訊息的 run 不計數
    - 前端工具帶結果回來的 run 不計數
    - 外層 state 缺計數欄位時丟錯
    - ThreadTurnLimit 沒預設、驗值（2 組）
    - 自組外層圖也能掛
    - 子圖只改送出內容、checkpoint 存原文、記 context_trimmed
    - 前端工具結果回來那一輪摘要不吞提問
    - 沒裁剪時不記效果
    - 裁剪偵測：新增不算、替換算
    - 〔組〕子圖拒收會改 state 的 middleware、訊息指向外層（現 3 組）｜react_loop 的同一檢查（刪，3 組：2 組重疊、ToolCallLimit 併進來）
  - 迴圈層（react_loop）
    - 開放出口撞上限：第 3 次前停、收尾不綁工具、走後段、記 limit_reached
    - 開放出口收尾回答不在後段之前串出
    - 上限的假回覆不留在歷史
    - ReAct 子圖撞上限時串流收尾回答
    - ToolCallLimit(exit_behavior=end) 也收尾
    - 沒 middleware 時沒有上限效果、不多打一次
    - ChatAgentState 含 ChatState 每個欄位
    - 效果 id 與 manifest 文字同步
    - middleware 名撞 kit_loop 拒收
    - 收尾呼叫看得到系統提示與工具結果
    - guardrail 自己的回覆不被收尾取代（2 組）
    - 呼叫端給的上限 middleware 不被改
    - 伺服器與用戶端工具混在一則時先跑伺服器的
  - 開放出口（open_exit）
    - 沒宣告唯讀的工具建構時擋、訊息指名（7 組）
    - 宣告唯讀的過（3 組）
    - after 必填、不能用保留名
    - 後段節點不能自己送回覆（2 組）
    - 一輪走出口：呼叫工具、經後段、manifest 標出口
    - 已知問題不走出口
    - after 為空照回
    - 走出口時只串出檢查過的回覆
    - 同 router 的一般 ReAct 照常串流
    - 後段節點與別的 flow 回覆節點同名拒收
    - 後段節點不能用迴圈節點名
    - 出口與串流 flow 的模型節點同名允許
    - 後段另加訊息而非取代時丟錯
    - 沒綁定的工具呼叫拿掉
    - 沒綁定的 tool_use block 也拿掉
    - content block 只送文字
    - 出口標記與 manifest 讀的一致
  - 用戶端工具（client_tools）：形狀錯的宣告跳過｜沒參數補空 schema｜不是 list 回空｜同一則兩種呼叫分得開｜一輪多個工具結果都取到｜更早輪的結果不混入｜沒結果回空｜沒 toolCallId 跳過｜宣告綁到 LLM｜沒宣告只綁伺服器的｜用戶端呼叫結束這一輪、不進 ToolNode｜伺服器呼叫照舊進 ToolNode
  - 用戶端上下文（client_context）：渲染含那一格｜沒宣告回空字串｜形狀錯跳過｜進得了模型節點的提示詞｜沒有時提示詞不變｜渲染器簽名只有那個陣列｜模組不引入資料存取｜文字明說 id 不是憑證
  - 確認閘門端到端（confirm_gate_end_to_end）
    - 〔組〕不在放行清單的工具不出卡片就不送｜新工具沒列進政策也擋（刪，同一條路徑、斷言相同）
    - 卡片說明哪一格、什麼動作
    - 確認後送出
    - 取消不送並回一句話
    - 認不得的決定不算確認
    - 白名單的讀取類不出卡片
    - 沒政策時全部要確認
  - 確認閘門政策（confirm_gate_policy，純函式）：沒政策要確認｜白名單放行｜沒宣告的要確認｜抓出寫入呼叫｜白名單呼叫不待確認｜混合時只有寫入的待確認｜伺服器工具不算｜已確認的不再待確認｜只看最後一則 AI 訊息｜沒有 AI 訊息｜卡片用標題｜沒標題退回 key｜refine 帶指示、regenerate 不帶｜認不得的都不算確認（8 組）｜明確確認
  - 工具結果去重（tool_result_dedup）：取 ToolMessage 的 id｜沒結果的呼叫不算回答｜空與 None｜同一筆送兩次只留一則｜每個呼叫恰好一筆結果｜累積送上來只收新的
  - marker 蒐集（marker_collection_nested）：巢狀 flow 的模型節點收得到（經 IntentRouter）｜外層的 text_reply 照收｜parent 層預設不遞迴｜任意深度｜沒 marker 的不收
  - token 白名單（llm_token_whitelist）：未宣告節點的 token 不外流｜宣告的照串｜marker 從編譯後的圖收得到｜ReAct 子圖宣告模型節點
  - callbacks 注入：三入口建構時的在前｜只給單次請求的｜只給建構時的｜都沒給時沒有 callbacks 鍵｜單次請求的不漏到下一個
  - run_config（測 dev.contracts）
    - 〔組〕最小 config 只有 thread_id｜沒給的欄位不以 None 出現（刪，同一輸入、前者斷言整份相等）
    - 完整 config 形狀
    - 多個 callbacks 照順序
    - 沒 callback 沒有追蹤鍵
    - 沒 user_id 時追蹤用 thread_id
    - binding_ref 轉交
    - 讀取端來回一致
    - 沒 config 讀取丟錯
    - bearer 要 token
    - bearer 轉交 data origin（2 組）
  - 提示詞指紋（prompt_trace）：直接呼叫帶 name 與 sha｜ReAct 子圖帶、與呼叫端 metadata 合併｜純字串不帶｜意圖分類器帶 kit 指紋｜分類器提示文字逐字不變
  - 飛輪訊號（flywheel_signal）：宣告且送出為綠｜不一致為紅（4 組）｜遞迴進子圖｜沒裝飾的沒問題｜subtype 格式（4 組）｜至少一個 subtype｜圖裡送出進到該輪的桶｜沒接紀錄時丟棄不出錯
  - 逃生偵測（intent_router_escape_detector）：偵測器判留下不分類｜判離開且有目標直接去｜判離開沒目標分類一次｜分類器推翻不了離開｜沒注入時照信心與 margin 門檻（兩方向）
  - 節點契約（node_contract）：node_io 宣告讀得回｜節點角色｜中斷節點優先｜條件邊帶條件｜示範 flow 無問題｜斷點抓得到
  - thread id 命名空間：與舊實作逐字相同（3 組）｜任一參數空丟錯（4 組）｜同值依使用者、租戶、agent 不同｜送別人的 id 定址不到｜穩定且分開不同對話
  - GraphIntrospectable 單一定義｜IntentRouter 兩邊都滿足｜只有舊三個成員不算｜graph_nodes 含 flow 節點
  - 例外收窄：非 JSON 工具輸出變 raw｜程式錯誤不吞｜cosine 同維照算｜維度不同丟錯
  - 對話歷史讀取器：建構子只收 checkpointer｜id 是 checkpointer 的｜工具與系統訊息不送｜form_slots 原樣｜沒 checkpoint 回空｜待回答中斷回出｜別的 pending write 不算中斷｜中斷通道名與 LangGraph 一致｜block content 轉文字｜pending write 太短不炸
  - 共用層 conformance（不併進單元測試）：echo agent 單獨跑得起來｜只載入 chat、contracts、prompts｜checkpointer 留歷史｜flow 名與節點同名不重送｜攔截器短路｜表單中途攔截器照跑｜預設不清 active_flow｜可選擇清掉｜第一個觸發的勝出｜不觸發的落回 flow｜攔截回覆以 text 事件送出
- 14:10 session-window：結案 backend-ak-chat-tests-audit @ e71924d
