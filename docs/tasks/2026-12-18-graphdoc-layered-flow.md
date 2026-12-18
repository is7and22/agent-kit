---
type: ticket
status: closed
repo: agent-kit
maps_to: [賦能]
session: backend-ak-graphdoc-layers
dispatched_at: 2026-12-18T22:20:53
closed_at: 2026-12-18T22:35:53
closed_sha: dfa1b76
---
# graphdoc 分層表達流程：脈絡、階段、節點（模型或規則）

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`graphdoc`（facts 新欄位、宣告讀取、markdown 輸出順序與兩張新圖）、README 對應段落與測試
契約：不適用（kit 內部；facts JSON 的新欄位寫進 README，消費端照 README 讀）
對應：賦能（使用者看不到：讓讀說明文件的人先看懂 agent 的流程，再看比對檢核）
讀取：消費端的文件頁讀 `<slug>.facts.json` 的新欄位 `context`、`pattern`、`stages`、`nodes[].kind`
風險：低（只加欄位與調整輸出順序，既有欄位不變）
舊版 app 相容：不適用（kit；舊欄位不動，消費端沒讀新欄位照舊）
authorized: 「可以」（2026-12-18，使用者對協調 mini-16 (3)；回「要照四層的方向開單給 agent-kit 和前端嗎？先做把流程講清楚，比對檢核放下一步」）
authorized: 「要先可以清楚表達agent 流程.後面才是比對檢核」（2026-12-18，使用者對協調 mini-16 (3)）
協調解讀（可駁回）：四層是：1 一句話與脈絡（黑箱：輸入、輸出、外部服務）、2 階段圖、3 點開階段看節點、4 比對檢核；本單做 1 到 3 的資料與 markdown，4 不在本單。

## 一句話

graphdoc 的產出改成由粗到細：先一句話與脈絡圖，再階段圖（節點依既有的區分組，迴圈看得出來、失敗分支收成一條），再每個節點一行「做什麼、用模型還是規則、用哪份提示詞」；既有的指紋、矩陣、不變量排在後面。

## 資訊與規則

1. 脈絡（`context`）：輸入、輸出、外部服務三類，各一個清單（名稱與一句說明）。由 graphdoc 的宣告檔寫；能從程式推出的（工具、能力、已登記的外部呼叫）推出來並與宣告比對，對不上列出來，不擋
2. 代理模式（`pattern`）：可選的宣告，值域固定，用 Anthropic〈Building effective agents〉的分類（prompt chaining、routing、parallelization、orchestrator-workers、evaluator-optimizer、autonomous agent），沒宣告就不顯示；README 附來源連結
3. 階段（`stages`）：依 `flowchart.groups`（既有的區）排順序，每階段列節點、一句說明（宣告，可選）；階段之間的邊照圖推，迴圈（例：評審沒過回到改寫）保留；到失敗節點的邊合成一條「失敗」
4. 節點種類（`nodes[].kind`）：模型、規則、工具、混合、無。能從程式推（節點用了登記的提示詞就算用模型）就推；推不出的讀宣告；兩者衝突列出來
5. markdown 新順序：一句話 → 脈絡圖（mermaid，agent 一個方塊，外部在四周）→ 階段圖（mermaid，只畫階段）→ 每階段的節點表 → 既有各節（指紋、矩陣、不變量……）。既有節的內容不變
6. 兩張新圖遵守分層：脈絡圖不畫內部節點，階段圖不畫外部服務

## 最容易漏的地方

- 階段圖從節點圖直接縮小：失敗分支一條條保留，圖照樣看不懂，不會有錯誤訊息。要用一個有失敗分支的測試圖驗「只剩一條失敗線」
- 迴圈被當成重複邊合併掉：評審改寫的迴圈消失
- `kind` 全靠宣告：寫程式的 AI 也寫宣告，兩邊自然一致。能推的一定要推，宣告只補推不出的

實際路徑：消費端 `python -m dev.graphdoc ...` → 讀圖與宣告 → `<slug>.facts.json`、`<slug>.md`
寫入端：facts 與 markdown 由 graphdoc 產生器寫
驗收分派：執行者自驗（kit 內部）
手冊：不適用（kit，沒有畫面）
資源：手機 無；頻道 無；併主幹 收尾規則；閘門 無；等 無

## 不要做

- 不寫任何項目或客戶的名稱、資料或業務名詞（本 repo 公開）；測試用虛構的圖
- 不打 tag（由協調決定）
- 不做比對檢核（需求、程式落點、測試證據的對照），那是下一張

## 驗收

1. 測試圖（含平行、迴圈、三條失敗分支）：階段圖的邊數等於「階段間的邊＋一條失敗＋迴圈」；脈絡圖沒有任何內部節點。會紅：照節點圖縮小或迴圈被合併
2. 節點用了登記提示詞的 `kind` 是模型，宣告寫規則時列出衝突。會紅：只讀宣告
3. markdown 段落順序如資訊與規則第 5 條；既有段落內容與改前逐字相同（快照測試）
4. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠；併 main 並 push，傳 [完成] 後停
- 22:20 session-window：派出 backend-ak-graphdoc-layers

## 進度

- 22:35 backend-ak-graphdoc-layers：範圍變更（協調轉述使用者原話「不要完全依據公文做.要通用展示方式」）：分層表達要對任何 agent 成立，三種形狀各一張虛構圖驗（批次加評審迴圈、先分意圖再進 flow、模型自選工具），沒宣告 groups 或 pattern 時退回預設、不報錯
- 22:35 backend-ak-graphdoc-layers：暫定：沒宣告 group 時依序用節點的 phase、flow、整張圖當階段（先用已有的宣告）；沒宣告 failure_nodes 時依節點名推，文件註明是推的；宣告「混合」而只推得出模型或工具時採用宣告、不算衝突（推論看不到另一半）
- 22:35 backend-ak-graphdoc-layers：協調同意改動：v0.6.0 逐字比對測試明列排除新增的四段與欄位；sample_agent 四檔、docflow/tests/graph 六檔由產生器重產，git diff 只有新增行；golden/v0.6.0 與 docflow 測試沒動
- 22:35 backend-ak-graphdoc-layers：驗收 1、2、3 見 graphdoc/tests/test_graphdoc_overview.py 與 test_graphdoc_flowchart.py；3.11、3.14 全套測試、mypy、lint-imports 綠（需要真 PostgreSQL 等環境的 75 條照舊 skip）。風險低，不開 diff 審查
- 22:35 session-window：結案 backend-ak-graphdoc-layers @ dfa1b76
