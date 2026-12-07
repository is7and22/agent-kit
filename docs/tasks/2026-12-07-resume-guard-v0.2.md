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
3. **錯誤文字不外洩**：`RUN_ERROR.message` 預設一律換成固定文字；`build_copilot_router` 增加注入點（例如 `error_message: Callable[[BaseException], str | None]`），呼叫端回字串就用它，回 `None` 用固定文字。例外原文只進 log。序列化失敗那條同樣處理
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
