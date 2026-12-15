---
type: ticket
status: closed
repo: agent-kit
maps_to: [賦能]
session: backend-ak-record-admin
dispatched_at: 2026-12-15T15:22:54
closed_at: 2026-12-15T15:43:52
closed_sha: 11e987b
---
# 對話紀錄加入口與耗時摘要，並提供依 agent 列出、看單筆的管理端查詢

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`record`（`NewAnswer`、`Answer` 加欄位，資料表加欄位，新查詢，`access_log` 可記到單筆回答）；`chat`（`record_turns` 帶入口、在行程內收各節點耗時與模型用量；新增管理端的讀紀錄 router）；兩個子套件的 README 與測試
契約：只新增公開介面與帶預設值的欄位，既有公開介面不改簽名、既有呼叫不改也照常運作；要改既有簽名就停下來回報
對應：賦能（共用層，使用者看不到；項目接上與畫面另外開單）
風險：高（管理端讀別人的紀錄，權限判斷由項目注入；既有資料表加欄位）
突變範圍：權限
舊版 app 相容：不適用，函式庫

## 一句話

項目要在管理端列出某個 agent 的每次問答、點進去看各節點花了多久、用了多少 token，現在 `dev-record` 做不到：回答沒有記入口與耗時，查詢只能依使用者或對話，沒有讀紀錄的管理端點。這張單把這些補進共用層，項目只注入「誰看得到」與「追蹤服務的連結怎麼組」，畫面只呈現這裡給的資料。

authorized: 「共用要抽象到 agent kit .照理這邊介面只是顯示 agent kit 的數據」「照建議」「照 A」「可以，標已確認」「寫 agent-kit 的單」（2026-12-16，使用者對協調 mini-16 (3)）
解讀（可駁回）：「照建議」指測試入口的紀錄也存、由篩選決定顯不顯示；「照 A」指各節點耗時與用量在寫回答時存一份摘要，不靠追蹤服務的保留期。

## 資訊與規則

1. **入口**：每筆回答多一個入口欄（字串，值由項目定，例 `playground`、`web`、`mcp`；可空）。`record_turns` 多一個可選參數，從請求取入口；沒給就是空
2. **耗時摘要**：每筆回答多一個摘要欄，寫回答的當下就有，內容：
   - 整輪總耗時（毫秒）
   - 每個走過的節點：節點名、耗時（毫秒）、該節點的模型呼叫次數、輸入 token、輸出 token（沒有模型呼叫的節點 token 為 0）
   - 依走過的順序；同一節點走兩次就是兩項
   - 收不到就寫空，不得讓那一輪失敗或不寫回答
3. **列出**：新增依 agent 列出回答的查詢，可依入口（含與排除兩種，例 排除 `playground`）、結局、時間範圍篩選，依時間由新到舊，有分頁（游標或等效做法，不用 offset 也行，由你定）。回每筆的摘要列：時間、使用者、角色、入口、問題、結局、總耗時、trace id
4. **單筆**：依回答 id 取完整回答（問題、回答、工具呼叫摘要、結局、耗時摘要、trace id、版本）
5. **查看留紀錄**：`access_log` 可以記到是哪一筆回答（可空，既有依對話記的照舊）。單筆端點每次被讀都寫一筆
6. **管理端 router**（新增，與既有的使用者 router 分開）：
   - 列出與單筆兩個端點，路徑照既有慣例（例 `GET /agent/{id}/records`、`GET /agent/{id}/records/{answerId}`）
   - 項目注入權限判斷：給已驗身分與 agent id，回看不看得到。看不到回 403；回答不屬於這個 agent 回 404
   - 項目可注入追蹤連結：給 trace id 回 `{名稱: 網址}`；再給一個保留天數，回答的時間超過保留天數時，連結標「已過期」不給網址。沒注入就不給連結
   - kit 不寫任何主機位址、org、角色名稱

## 最容易漏的地方

- 耗時摘要不能在一輪結束時向 OpenObserve 查：span 是批次送出的，那一刻多半還沒到，查到空也不會報錯（靜默）。要在行程內從這一輪的執行事件收
- 子圖裡的模型呼叫，事件的 metadata 可能不帶節點名（`intent_router.py` 那段註解寫過），token 會歸不到節點；測試要有一個子圖的案例
- 既有資料表加欄位：`setup()` 對已存在的表也要補上，且重跑不出錯；只增不改的觸發器不能被這個變更拿掉
- 權限判斷注入了卻只掛在列出、沒掛在單筆（或反過來）：兩個端點都要
- 新欄位與新查詢的寫入端：入口與摘要都要從 `record_turns` 寫得進去，不能只有欄位與讀取

實際路徑：agent 每一輪 → `record_turns` 取入口、在行程內收各節點耗時與 token → 寫回答 → 管理端 router 列出（篩選、分頁）→ 讀單筆（留查看紀錄、組追蹤連結）
寫入端：入口與耗時摘要由 `record_turns` 寫；單筆的查看紀錄由管理端 router 寫；兩者都要有測試從呼叫端走到資料表
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不改既有公開介面的簽名、不改使用者 router 的行為
- 不改 `dev-trace`（它是給開發時看 OpenObserve 用的，與這張無關）
- 不寫入任何項目名稱、主機、角色名稱或業務名詞（本 repo 公開）
- 不打 tag

## 驗收

1. 一個兩節點、其中一個有模型呼叫的假 agent 跑一輪：回答的耗時摘要有兩項、順序對、有模型的那項 token 等於假模型給的值，入口等於注入的值。會紅：摘要空、順序錯、token 歸到別的節點
2. 子圖裡的模型呼叫，token 歸到外層節點或明確的子圖節點名，不是遺失。會紅：子圖案例 token 為 0
3. 摘要收集丟例外時，回答照寫、摘要為空。會紅：那一輪沒寫回答或回應失敗
4. 列出：三筆入口不同、結局不同的回答，排除 `playground` 回兩筆；只要某結局回一筆；分頁兩頁不重不漏、由新到舊。會紅：篩選沒套用、分頁重複
5. 單筆：讀一次 `access_log` 多一筆，帶回答 id 與讀的人；超過保留天數的回答連結標已過期、沒有網址。會紅：沒留紀錄、過期還給網址
6. 權限突變：把單筆端點的權限判斷拿掉，驗收 6 的測試（看不到的人讀單筆要 403）要紅；列出端點同樣做一次。突變前先 commit，還原後確認判斷還在
7. 已存在、沒有新欄位的舊表跑 `setup()` 後補上欄位，跑兩次不出錯，`UPDATE` 仍被觸發器擋。會紅：補欄位失敗或觸發器不見
8. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠，併 main 並 push，傳 [完成] 後停

## 進度
- 15:22 session-window：派出 backend-ak-record-admin
- 15:42 backend-ak-record-admin：實作完成，驗收 1–8 自驗綠（3.11、3.14 各 697 passed，含 Postgres；mypy、lint-imports、pre-commit 綠）
  - 做法：`record_turns` 加選填 `entry_of`；每輪帶 `TurnTimingCollector`（`chat/dev/chat/turn_timing.py`）進 callbacks，沿 parent_run_id 把模型呼叫歸給最近的節點，子圖節點寫 `外層/內層`；`NewAnswer`／`Answer` 加 `entry`、`timing`，`AccessRecord` 加 `answer_id`（都有預設值）；新查詢 `answers_of_agent`（游標＝seq）、`record_answer_access`、`accesses_of_answer` 放在新 Protocol `RecordAdminStore`，既有 `RecordStore` 不變；管理端 router `chat/dev/chat/record_admin.py`
  - 暫定：租戶範圍照協調裁定改由項目注入 `scope_of` 回 `RecordScope`（None／none() 403、all_tenants()、of(...)），列出與單筆都套，範圍外單筆 404；加測「單一租戶範圍讀別租戶單筆 404」
  - 暫定：查看紀錄寫不進去回 500、不給內容（看了卻沒留紀錄說不出誰看過）
  - 暫定：`since`／`until` 沒帶時區回 422
  - 暫定：舊表未補欄位（setup=False 先升 kit）時 `add_answer` 退回舊欄位照寫並記 warning，不讓紀錄斷掉
  - 權限突變（驗收 6）：f2ad03b 後拿掉單筆權限判斷 → 4 紅；拿掉列出權限判斷 → 4 紅；還原後兩端點都還在呼叫 `viewer()`，測試回綠
  - diff 審查：唯讀子代理，`python-expert` 本機找不到（已知），照一般 Python 實務審；必修 0。可修 1–7 全修：setup 先查欄位再 ALTER（避免每次啟動拿 ACCESS EXCLUSIVE 鎖）、舊表退回寫入、新方法拆到 `RecordAdminStore`、補「prompt | 串流模型」歸屬測試（突變只認直接父 run 會紅）、`RecordScope` 驗輸入、naive 時間 422、tool/retriever callback 包 try。不修：游標用 seq、未知 agent 先 404、同步平行節點 children 計數的理論 race（只影響包裝節點列不列）
- 15:43 session-window：結案 backend-ak-record-admin @ 11e987b
