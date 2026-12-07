# agent-kit v0.2：AG-UI 的 resume 與錯誤文字防護

主題歸：mini-16（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/agui.py` 與它呼叫到的 `intent_router.py` 續跑路徑、`chat/tests/`、根目錄 `tests/test_e2e_interrupt_resume.py`、`chat/README.md`

## 一句話

`dev.chat` v0.1.0 的 AG-UI 端點續跑時不比對 interruptId、同一段對話的 resume 可以並行、串流出錯時把例外原文放進 `RUN_ERROR.message`。faninsights 自己的 AG-UI 外層這三件都擋了，改用 `dev.chat` 前要先把它們做成共用層的預設行為，打 v0.2.0。

authorized: 「好，先派 agent-kit v0.2.0」（2026-12-07，使用者對協調 mini-16；回答「先開一張 agent-kit 的單，把前四項做成 `dev.chat` 的預設行為，每一項都要有會紅的測試，打 v0.2.0」）
範圍解讀（可駁回）：四項是 interruptId 比對、resume 鎖、出錯文字、客戶端旁路（`forwardedProps`）。只改 agent-kit，不改 healthy 與 faninsights。

## 已經做完

- v0.1.0 @ d3ced8d：`extract_resume` 只取 `entries[0]` 的 payload，不看 `interruptId`；頂層沒有 `resume` 時改讀 `forwardedProps.command.resume`
- `to_agui_events` 最外層 `except Exception as e` 送 `RunErrorEvent(message=str(e))`（`agui.py` 約 174–178 行）
- 參考做法（行為的出處，不是要搬的程式）：faninsights agent 的 `AskAguiAgent`、`ResumeLocks`。faninsights 是私有 repo，只照行為寫，不複製註解與業務文字

## 這一步要改

1. **resume 要對上正在等的卡片**：帶 resume 的請求，先讀這段對話 checkpoint 的 pending interrupts，收到的 interruptId 集合要剛好等於它，否則送 `RUN_STARTED`、`RUN_ERROR`（固定文字，可由呼叫端換）並結束，不呼叫 `aresume_events`。沒有 pending 卻帶 resume 同樣拒絕
2. **同一段對話的 resume 一次一個**：以命名空間化後的 thread_id 為鍵的行程內鎖，從第 1 步的檢查包到串流結束（含例外、斷線取消）。後到的等前一個跑完再檢查，卡片已處理就照第 1 步拒絕。鎖用 `WeakValueDictionary`，不隨對話數長大。README 寫明這是行程內的鎖，多 worker 或多副本時擋不住
3. **錯誤文字不外洩**：`RUN_ERROR.message` 預設一律換成固定文字；`build_copilot_router` 增加注入點（例如 `error_message(exc: BaseException) -> str | None`），呼叫端回字串就用它，回 `None` 用固定文字。例外原文只進 log。序列化失敗那條同樣處理
4. **客戶端旁路**：拿掉讀 `forwardedProps.command.resume` 的舊式續跑，只收頂層 `resume[]`。查一遍 `forwardedProps`、`state` 還有沒有其他路徑進到 graph 的輸入或 config（例如 node 名稱），有就拿掉，並在進度列出查了哪些
5. 每一項一支會紅的測試，放進 `tests/test_e2e_interrupt_resume.py` 或同層新檔，走 httpx ASGI 真的打端點：
   - 舊 interruptId 回應新卡片 → `RUN_ERROR`，flow 的寫入函式呼叫次數 0
   - 兩個帶同一個 interruptId 的 resume 同時送（`asyncio.gather`）→ 寫入函式呼叫次數 1，另一個 `RUN_ERROR`
   - 確認後寫入失敗，再送一次同一個 interruptId → 寫入次數不再增加
   - flow 丟 `RuntimeError("secret-xyz")` → 串流裡找不到 `secret-xyz`
   - 只帶 `forwardedProps.command.resume`、沒有頂層 `resume` → 不續跑
6. `chat/README.md` 補「續跑的保證」一段：上面四項、行程內鎖的限制、`error_message` 怎麼用
7. 線材不變：沒觸發上述防護的請求，事件序列與 v0.1.0 逐欄相同（既有測試不改判準）

實際路徑：前端 → `POST /agent/{id}/run`（帶 `resume[]`）→ `build_copilot_router.run` → 檢查與鎖（新）→ `IntentRouter.aresume_events` → `to_agui_events` → `encode_sse`
寫入端：checkpoint 只由 `IntentRouter` 的 graph 執行寫；本單新增的只讀 checkpoint（pending interrupts），不新增寫入
驗收分派：執行者做驗收 1 到 4（測試與檔案，不開 qa）
手冊：不適用（共用程式庫，沒有使用者畫面）
突變範圍：權限（誰的確認能讓寫入發生、能發生幾次）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 第 5 步的五支測試在 3.11 與 3.14 都綠。突變只做兩條：拿掉 interruptId 比對、拿掉鎖，各自讓對應的測試紅，進度貼紅的那一行
2. v0.1.0 既有測試全部不改判準照綠，含 `chat/tests/test_chat_thread_id.py` 的三組 thread_id
3. `pre-commit run --all-files` 綠，import-linter 與業務名詞守衛不放寬
4. README 有「續跑的保證」一段，`error_message` 有最小用法

## 最容易漏的地方

- 卡片 id 的來源：前端回的 interruptId 是 `RUN_FINISHED` 帶出去的那個 id。先確認它就是 LangGraph `Interrupt.id`；不是的話比對永遠對不上，所有 resume 都被拒，而測試若自己組 id 會照樣綠。測試要從上一輪串流取 id 再回送
- 鎖要用同一份：每個請求各建一份等於沒鎖，測試用 `asyncio.gather` 才看得出來
- 鎖只包檢查不包執行：兩個請求照樣先後通過檢查再各自續跑。不會有錯誤訊息，只會寫兩次
- 拿掉 `forwardedProps.command.resume` 可能有消費者在用：先搜本 repo 測試與 README；healthy 前端用的是頂層 `resume[]`（`@ag-ui/client` 的 `buildResumeArray`），進度寫查到的結果
- 固定錯誤文字不能含業務名詞，業務名詞守衛會擋

## 不要做

- 不改 healthy、faninsights；不打 tag（協調打）
- 不改 thread_id 格式與 AG-UI 線材的欄位
- 要改 `IntentRouter` 公開介面（建構參數、方法簽名）時先停下來回報

## 進度

- 13:27 backend-ak-resume-guard：開工前查到五處要裁定，回報協調後照裁定做（一到五見下）。技術 skill `python-expert` 在這台機器上找不到（`~/.claude/skills`、各項目 `.claude/skills` 都沒有），寫程式與審查都照一般 Python／asyncio 標準
- 13:52 backend-ak-resume-guard：「已回答」的判準實測後修正，協調同意。原裁定是「checkpoint 有 `__resume__` 就算已回答」，實測停在第二張卡時第一張的 `__resume__` 仍在，合法的第二張會被拒。改成：`aget_state(subgraphs=True)` 往下走到最深層的 task 收 interrupt，帶 error 的 task 排除。父圖那層不能用：flow 是子圖，子圖跑完之前父圖一直列著進子圖時的那張卡片
- 13:39 backend-ak-resume-guard：做完，待併 main
  - 改了什麼：`IntentRouter.pending_interrupts(thread_id)`（新方法，既有簽名不動）；`build_copilot_router` 加 `error_message`，帶 resume 的請求先比對再續跑，鎖從比對包到串流結束（模組層級的 `_ResumeLocks`，`WeakValueDictionary`）；`RUN_FINISHED` 的 interrupt id 換成 LangGraph 的 `Interrupt.id`；`extract_resume` 不再讀 `forwardedProps.command.resume`
  - **interruptId 的值格式改了**：從 `int-` 加 12 碼隨機 hex 改成 `Interrupt.id`（32 碼 hex），欄位不變。healthy 遷移時要對；README 已寫
  - 既有測試改了三處，都因為本單改了行為，不是放寬判準（裁定一）：`test_resume_accepts_the_same_kwargs_as_a_normal_run` 改成先跑出卡片、拿串流的 id 回送，kwargs 的判準不變；`test_extract_resume_other_shapes` 的 forwardedProps 組期望改成 `None`；`_SpyAgent` 補 `pending_interrupts`
  - 驗收 1：`tests/test_resume_guard.py` 8 支（單子五支，加上協調要的兩節點取消、`error_message` 用法、同節點寫入失敗）。突變：
    - 拿掉 interruptId 比對：`tests/test_resume_guard.py:157: AssertionError: [{'type': 'RUN_STARTED', ... 'outcome': {'type': 'success'}}]`（舊 id 被放行），另有 gather、寫入失敗、取消、error_message 共 5 支紅
    - 拿掉鎖：`tests/test_resume_guard.py:173: AssertionError: assert 2 == 1`（gather 寫了兩次）
    - 另外驗了：forwardedProps 加回時 forwardedProps 那支紅；`error_text` 換成 `str` 時有 3 支紅；`pending_interrupts` 不排除帶 error 的 task 時同節點那支紅（`assert 2 == 1`）
  - 驗收 2：3.11 與 3.14 全套綠，含 `test_chat_thread_id.py`。驗收 3：`pre-commit run --all-files` 綠，import-linter 6 kept，mypy 無錯。pre-commit 一開始紅在本單第 24 行（`.md` 不得有連續兩個左方括號，原文的 Callable 型別註記撞到，origin/main 上就紅）；已改寫成 `error_message(exc: BaseException) -> str | None`，意思不變。驗收 4：README「續跑的保證」含五項、interruptId 值格式、兩條限制、`error_message` 用法
  - 第 4 步查了哪些：`forwardedProps` 在 `agui.py` 只有 `extract_resume` 讀，已拿掉；`body.state` 沒有任何地方讀。其餘進到 graph 的客戶端欄位：`context`、`tools` 進 state（v0.1 就有，文件寫明不可信、只描述畫面）；`appName` 進 `configurable["app_name"]` 與 tag `app:{...}`，是追蹤標籤，不選節點也不續跑，沒動。消費者搜尋：本 repo 只剩 README 與測試提到 forwardedProps，都已改成 v0.2 的說法
  - 已知限制（README 有寫）：鎖只在行程內有效；確認與寫入同一節點時，續跑中途斷線取消後重送會再跑一次，避法是確認節點只呼叫 `interrupt()`
  - 範圍外的觀察：`messages: []` 時 agui 傳給 `astream_events` 的是 `""` 而不是 `None`，所以 IntentRouter「沒有新訊息就只重送卡片」那條路從 AG-UI 端點走不到，會從頭再跑一次圖。v0.1 就這樣，本單沒動
  - diff 審查：唯讀子代理，`python-expert` 這台沒有、沒載到，照一般 Python／asyncio／LangGraph 標準審。必修 0。可修已修 5 項：補同節點寫入失敗的測試（原本拿掉 error 排除不會紅）、docstring 引錯名字（`_ErrorText` 改成 `_error_text`）、拒絕時不再印 ERROR traceback、import 順序、`ChatAgent` docstring 寫明少了 `pending_interrupts` 時所有 resume 都會被拒。不修：模組層級鎖跨 event loop（只有持鎖時換 loop 才出錯，正式環境單一 loop）；等鎖沒有逾時（等完一定被拒，客戶端斷線時 waiter 會被取消）；一般訊息的 run 不上鎖（範圍外）；同節點斷線後重新進入對話時那張卡片答不了（不會重複寫入，README 已寫避法）
