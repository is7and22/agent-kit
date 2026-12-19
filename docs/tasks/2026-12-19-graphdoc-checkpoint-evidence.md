---
type: ticket
status: closed
repo: agent-kit
maps_to: [賦能]
session: backend-ak-checkpoint-evidence
dispatched_at: 2026-12-19T14:24:34
closed_at: 2026-12-19T14:38:03
closed_sha: 51955a4
---
# graphdoc 檢查點分兩欄：有沒有做由程式結構推，做對沒有由測試與評估結果印證

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`graphdoc`（檢查點的判定來源、新的印證產物、markdown 檢查點段落與順序）、README、測試；必要時 agent-kit 提供給節點用的介面或基底類別
契約：不適用（kit 內部；新欄位與印證檔格式寫進 README，消費端照 README 讀）
對應：賦能（使用者看不到：讓文件頁看得出每個檢查點有沒有做、做對沒有）
讀取：消費端文件頁讀 `<slug>.facts.json` 的檢查點與新的印證檔
風險：中（改檢查點判定來源；既有消費端的 `--check` 會因判定改變而紅，要在 README 寫升級步驟）
舊版 app 相容：不適用（kit；舊欄位保留到消費端升完）
authorized: 「宣告和有沒有做.可以透過工程手段保證.例如；介面實作檢查.繼承等」「有沒有做和做的對不對本來就是兩件事」「可以.過過這個規範去檢查agent kit 和生成的文件. 也要更新 md」（2026-12-19，使用者對協調 mini-16 (3)）
authorized: 「或是檢查是否agent 有遵循實作.應該透過評估，代碼檢查。黑箱測試去驗證. 把文件和印證分開」（2026-12-19，同上）
協調解讀（可駁回）：「過過這個規範」解讀為「透過這個規範」：照本單的兩欄判準把 graphdoc 現有每一種宣告與它產的文件走一遍；「更新 md」解讀為 README 與產出的 markdown 都照新判準改。

## 一句話

檢查點現在的「有做／刻意不做／只做一半」讀宣告而來，宣告與程式由同一個 AI 寫，兩邊自然一致，等於自己說有做。改成兩欄：有沒有做從程式結構推（介面實作、繼承、接線、架構規則），做對沒有從測試與評估的執行結果印證；設計文件與印證分開產生。

## 資訊與規則

1. 有沒有做（結構）：依強度優先用型別與簽章、接線（拿不到資源就跑不動）、結構檢查（全稱：每個符合條件的節點都實作某介面或繼承某基底）。能從程式推的就不讀宣告；推不出的維持宣告，但標「宣告，未由結構保證」
2. 做對沒有（行為）：測試與評估案例用檢查點 id 指名它驗哪個檢查點（例：pytest marker、評估案例欄位）。一支指令讀測試與評估的執行結果（例：JUnit XML、評估結果 JSON），產生獨立的印證檔（`<slug>.evidence.json` 與一份 markdown），每個檢查點：印證方式（黑箱測試、程式檢查、評估）、最近一次結果、commit、日期
3. 狀態四種：已印證、失敗、沒有印證、無法印證（附理由類別，例：用途限制、物理刪除這類黑箱驗不到的）。印證的 commit 與目前不同標「過期」
4. 設計文件（`<slug>.md`、facts）只放設計與結構那一欄；印證檔另產，不寫回設計文件。消費端要合併兩者顯示
5. markdown：檢查點段落移到階段之後、工程細節之前，每列兩欄；「宣告、未由結構保證」與「沒有印證」的列排前面
6. 盤點：照第 1 條把 graphdoc 現有每一種宣告（節點標記、非節點檢查點、刻意不做、節點種類、脈絡、不變量……）逐項分成「可改成結構保證／只能偵測／要行為印證／無法印證」，表寫進單子進度；能改成結構保證的本單改掉，其餘列出

## 最容易漏的地方

- 結構那一欄綠就當守住：實作了介面但內容是空的，兩欄裡只有結構綠，不會有錯誤訊息。頁面與 markdown 要讓「有接上、沒有印證」一眼看得出不是綠
- 印證檔手寫：要由執行結果產生，手寫的印證跟宣告一樣是自己說的
- 全稱檢查寫死節點名：新增節點沒涵蓋到。集合用條件取得
- 盤點只列不改：可改成結構保證的要改

實際路徑：消費端測試與評估執行 → 結果檔 → graphdoc 印證指令 → `<slug>.evidence.*`；graphdoc 產生器 → `<slug>.md`、`.facts.json`
寫入端：印證檔由新指令寫；設計文件由既有產生器寫
驗收分派：執行者自驗（kit 內部）
手冊：不適用（kit，沒有畫面）
資源：手機 無；頻道 無；併主幹 收尾規則；閘門 無；等 無

## 不要做

- 不寫任何項目或客戶的名稱、資料或業務名詞（本 repo 公開）；測試用虛構的圖
- 不打 tag（由協調決定）
- 盤點中發現非改消費端不可的，寫進 README 的升級步驟，不動消費端

## 驗收

1. 虛構圖：一個節點實作介面但內容空、一個沒實作。前者結構綠、行為「沒有印證」；後者結構紅。會紅：結構綠就顯示守住
2. 一份結果檔含通過、失敗、缺少三種：印證檔三個檢查點各為已印證、失敗、沒有印證；換一個 commit 標過期。會紅：讀宣告或不比 commit
3. 盤點表在單子進度，每種宣告都有歸類；改成結構保證的項目，拿掉宣告後判定不變
4. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠；README 與 golden 更新；併 main 並 push，傳 [完成] 後停
- 14:24 session-window：派出 backend-ak-checkpoint-evidence

## 進度

- 14:32 backend-ak-checkpoint-evidence：範圍補充（協調 mini-16 (3) 轉來）。使用者原話：「Agent kit 或是 infra 要提供能力給agent 使用. 類似前面說的繼承和介面實作等意思是一樣的」。做法：結構保證由 kit 提供能力，agent 用了就算有做，graphdoc 從有沒有用到該能力推；盤點表多「由誰提供」一欄，缺的只列不補
- 14:32 backend-ak-checkpoint-evidence：程式與測試完成，盤點表如下，diff 審查中

### 盤點：graphdoc 現有的每一種宣告

歸類：結構＝可改成結構保證；偵測＝只能偵測；行為＝要行為印證；無法＝無法印證。「本單」欄寫改掉了什麼。

檢查點的宣告（13 個檢查點，落點是 `@implements`、`non_node`、`partial`）：

| 檢查點 | 歸類 | 由誰提供 | 本單 |
|---|---|---|---|
| 意圖識別 | 結構 | agent-kit（`IntentRouter` 注入 `intent_classifier`） | 已改。沒注入時由「宣告」改判「沒接上」 |
| 實體抽取 | 結構 | agent-kit（`EntityExtractor` 基底，本單新增） | 已改。沒繼承的仍是宣告 |
| 工具呼叫 | 結構 | agent-kit（`grant_tools`）；`ToolNode` 同樣算 | 已改。拿掉 `@implements` 判定不變 |
| 狀態管理 | 結構 | 項目（`StateGraph` 的 state） | 已改 |
| 短期記憶 | 結構 | infra-kit（checkpointer 實作），組裝根注入 | 已改。看得到有編進圖，看不到正式環境換了哪一個 |
| 長期記憶 | 結構 | agent-kit（`grant()` 發放）；存放處由項目提供 | 已改。只貼 `@requires_capability` 不算 |
| 規劃 | 行為 | 缺：沒有可繼承的規劃節點介面 | 未改，宣告。項目可登記結構規則 |
| 人機協作 | 偵測 | 項目；agent-kit 的確認閘門只管用戶端工具 | 已改成偵測引用 `interrupt()`。缺：確認節點的基底類別 |
| 護欄 | 結構（攔截器、結構規則）／偵測（`enforces`） | agent-kit（`turn_interceptors`）；業務規則屬項目 | 已改。缺：呼叫模型前的遮罩、輸出檢查的基底類別 |
| 信心分數／轉真人 | 結構（門檻） | agent-kit（`IntentRouter` 門檻） | 門檻已改。缺：轉真人的介面 |
| 可觀測性 | 結構（建構時注入）／偵測不到（每次請求帶入） | agent-kit（callbacks 接點）；觀測後端屬 infra-kit | 建構時注入的已改 |
| 評估 | 行為 | agent-kit（`dev.eval`） | 由印證檔回答：評估案例的結果 |
| 幻覺 | 行為 | 缺：沒有引用檢查的介面 | 未改，宣告 |

其他宣告：

| 宣告 | 歸類 | 由誰提供 | 本單 |
|---|---|---|---|
| `@implements(extracts=)` | 結構 | agent-kit（`EntityExtractor.extracts`，回了沒列的欄位就丟錯） | 已改，新基底可用；舊寫法只核對欄位存在 |
| `@node_io` 的 `reads`、`writes` | 偵測 | agent-kit | 既有：裝飾當下核對欄位存在。有沒有真的讀寫要偵測，未做 |
| `@node_io` 的 `summary`、`label`、`phase`，標籤檔的名稱與區，`[stage_notes]`、`title` | 無法（給人看的文字） | 項目 | 不改。節點 id 寫錯、漏寫區已有檢查 |
| `@route_labels` | 無法（文字） | 項目 | 不改 |
| 刻意不做（`not_applicable`） | 偵測（反證） | 項目 | 已改：宣告不做而程式有接上，列入 `conflicts` |
| 只做了一半（`partial`） | 無法 | 項目 | 不改，自認的缺口不被結構蓋過 |
| 無法印證（`unverifiable`，本單新增） | 無法 | 項目 | 理由類別限定值域；有執行結果時以結果為準 |
| `[node_kinds]` | 偵測 | 項目；模型、工具由程式推 | 既有：推得出的以程式為準，衝突另列。「規則」推不出 |
| `pattern`（代理模式） | 無法 | 項目 | 不改 |
| `[context]` 外部服務 | 偵測 | 項目 | 既有：跟推出來的比對，對不上另列 |
| `[context]` 一句話、輸入、輸出 | 無法（文字） | 項目 | 不改 |
| `failure_nodes` | 偵測 | 項目 | 既有：沒宣告時依節點名推 |
| 不變量 `check = "auto"` | 結構或偵測，看 `coverage` | 項目；內建一條由 agent-kit | 既有：每條寫明驗到哪一層 |
| 不變量 `check = "manual"` | 行為 | 項目 | 不改。沒有東西提醒過期，建議改成 auto 或標了檢查點的測試 |
| 不變量的 `requirements`（需求覆蓋率） | 無法 | 項目 | 不改。只說有引用 |
| `@domain_tool(effect=, idempotent=)` | 行為 | 項目；`effect` 必填由 agent-kit 保證 | 不改。缺：唯讀憑證由閘道保證（infra-kit） |
| `requires_tools`／`grant_tools` | 結構 | agent-kit | 既有：沒宣告拿不到 |
| `@requires_capability` | 結構（配 `grant`）；單獨貼是宣告 | agent-kit | 已改：認發放的物件，不認標記 |
| 護欄政策表、`enforces`、`subject_to` | 偵測 | 登記表由 agent-kit；政策屬項目 | `enforces` 改標「宣告，未由結構保證」 |
| slot 的必填與解析方式 | 行為 | 項目 | 不改。形狀在載入時核對 |
| prompt 登記、鎖檔的評估狀態 | 偵測（登記）／行為（評估） | agent-kit（`dev.prompts`） | 既有：指紋對不上會顯示 |
| LLM 角色 | 結構（讀實際的 spec） | infra-kit（`LlmRoles`） | 既有 |
| tool 的錯誤處理、節點 retry | 結構（讀物件與圖） | 框架 | 既有 |
| `EXTERNAL_DATA_FLOWS` | 偵測 | 項目 | 不改。缺：外部呼叫一律經閘道才數得齊（infra-kit） |
| `@text_reply_node`、`@llm_reply_node` | 行為 | agent-kit | 不改。標錯會不回話或重複回話，既有測試涵蓋 |

能力缺口（本單不補）：呼叫模型前的遮罩與輸出檢查的基底類別、確認節點的基底類別、轉真人的介面、規劃節點的介面、引用檢查的介面（以上 agent-kit）；工具的唯讀憑證、外部呼叫統一經閘道（以上 infra-kit）。

### 暫定決策

- 14:36 backend-ak-checkpoint-evidence：暫定：設計文件的印證欄只寫「看印證檔」或無法印證的理由，不寫結果（單子要求印證不寫回設計文件）
- 14:36 backend-ak-checkpoint-evidence：暫定：commit 不明、有改動沒提交的結果都算過期（最保守，不會假綠）
- 14:36 backend-ak-checkpoint-evidence：暫定：結構規則沒選到任何節點算沒守住；沒有 `@node_io` 或工具沒宣告副作用的節點，沒實作就算沒守住（否則新節點會靜默躲過）
- 14:36 backend-ak-checkpoint-evidence：暫定：同一個 commit 同一筆案例有過也有沒過算失敗（不穩定或撞名都不能當通過）
- 14:36 backend-ak-checkpoint-evidence：暫定：測試標記沒寫 `agent` 時算給每個 agent，README 寫明多 agent 的 repo 要寫
- 14:36 backend-ak-checkpoint-evidence：暫定：印證檔不建議進版控（提交它就換了 commit，立刻過期），放 CI 產物或由文件頁讀取時比對
- 14:36 backend-ak-checkpoint-evidence：`test_config_without_node_labels_matches_v060_outside_new_section` 改了：它註明「以後再加東西，這條要紅，由人決定」。本單要求改檢查點段落，所以把新段落、改寫的第三段與新欄位列入例外，其餘仍與 v0.6.0 逐位元比對；v0.6.0 的 golden 沒動

### diff 審查：

- 14:36 backend-ak-checkpoint-evidence：唯讀審查子代理，載 `python-expert`，範圍 origin/main...e4a2d5d。回報 9 項，8 項改程式，1 項寫進 README

| 問題 | 處理 |
|---|---|
| 兩份評估案例集同名的案例互相蓋掉，失敗變成已印證 | 已修：連案例集檔名一起認；同 commit 有沒過的算沒過 |
| 結構規則看不到第二層以下子圖的節點 | 已修：規則改看全部展開的圖 |
| 沒宣告 `@node_io` 的節點靜默躲過規則 | 已修：看不出適不適用就算沒守住 |
| 沒有斷言、或只有暫定政策斷言的評估案例算已印證 | 已修：報告加 `assertions`，0 條不算結果 |
| 未加進 git 的新程式檔不算有改動 | 已修：`.py`、`.toml`、`.prompt` 算 |
| `NodeBase` 沒帶到 `@text_reply_node` 等宣告 | 已修：改到 `__call__` 上找，涵蓋全部宣告 |
| 子類別覆寫 `__call__` 沿用父類別的宣告 | 已修：同上，覆寫了要重新宣告 |
| 只有 `__call__` 的 Protocol 當介面時規則永遠綠 | 已修：登記時拒收 |
| 評估結果不能指名 agent | 不改程式，README 寫明只餵該 agent 的報告 |

修正都有對應的測試，修正後沒有再開第二輪審查。

### 測試結果

- 14:37 backend-ak-checkpoint-evidence：Python 3.11.18 與 3.14 整套各 1298 通過、75 跳過；mypy、import-linter、`pre-commit run --all-files` 綠。graphdoc 的 golden 與 docflow 的三份文件已重產，`--check` 綠
- 14:38 session-window：結案 backend-ak-checkpoint-evidence @ 51955a4
