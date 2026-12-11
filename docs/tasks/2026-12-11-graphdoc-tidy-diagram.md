---
type: ticket
status: closed
session: backend-ak-graphdoc-tidy
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-11T13:51:49
closed_at: 2026-12-11T14:30:06
closed_sha: 92b88e7
---
# 圖文件產生器：流程圖用宣告的節點名稱，條件分支畫成菱形

主題歸：mini-16（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`graphdoc/` 子套件（diagrams、render、設定檔 schema、測試、golden file）、README；其他子套件不動
契約：不用改，產生器設定檔只新增選填欄位，既有設定照舊可用
對應：賦能（使用者看不到：agent 說明文件裡的流程圖改成人讀得懂的樣子）
風險：低（只改產生的文件內容，不改任何 agent 執行路徑）
舊版 app 相容：不適用，函式庫，既有介面不變

## 一句話

產生器畫的流程圖現在用程式裡的節點 id、條件寫在虛線上、帶 LangGraph 預設的紫色樣式與 `&nbsp;`，人讀不懂。要讓它跟手寫的設計圖一樣工整：節點顯示項目宣告的名稱，條件分支畫成菱形，裡面寫判斷什麼，拿掉預設樣式。標籤來自宣告，沒宣告的照舊用 id，不從程式推導。

authorized: 「生成的圖可以像（設計圖頁面）這樣工整嗎？是指圖」「要」（2026-12-11 13:51，使用者對協調，回「要派 agent-kit 改產生器，讓產生的圖用中文節點名和菱形分支嗎？」）
協調解讀（可駁回）：「工整」指節點名稱、分支形狀、樣式三項；版面仍交給 mermaid 自動排，不做手動座標。

## 這一步要改

1. **節點標籤宣告**：產生器設定檔加選填 `node_labels = "<相對路徑>.toml"`。該檔格式：每個圖節點一節 `[nodes.<graph_node_id>]`，欄位 `label`（顯示名稱，必填）、`domain`（屬於哪個設計節點的代號，選填，原樣輸出到 facts JSON 給項目自己的守衛讀）。宣告了圖上不存在的 id 要報錯；圖上有而沒宣告的節點照舊用 id，並列進「未宣告」（`--require-declared` 時算未宣告）
2. **流程圖畫法**：原始 LangGraph 圖之外，新增一張「流程圖」段：
   - 節點文字用宣告的 label；有 domain 時前置代號（例 `N0 認人與角色`）
   - 條件邊：從節點拉到一個菱形，菱形文字取該條件邊的路由函式宣告（kit 已有的條件邊命名；沒有就寫路由函式名），各分支的標籤寫在菱形拉出的線上
   - `__start__`、`__end__` 畫成圓角的開始與結束
   - 不帶 classDef 樣式、不輸出 `&nbsp;`、標籤裡的 HTML 跳脫正確
   - 原始 LangGraph 圖（xray）保留在附錄不動，供除錯
3. **測試**：golden file 用測試內的範例圖（含一個條件邊、一個沒宣告標籤的節點）逐位元比對；宣告了不存在的 id 會報錯；`--check` 對新段落一樣生效；分層與單檔 400 行上限照舊

實際路徑：項目跑 `python -m dev.graphdoc <設定檔>` → 產出 markdown 的「流程圖」段
寫入端：無（產生器只寫文件檔）
驗收分派：執行者自驗；協調看 golden file 的 mermaid 實際渲染截圖
手冊：不適用（函式庫，沒有使用者手冊）
資源：手機 無；頻道 無；併主幹 自己的分支併 main；閘門 無；等 無

## 驗收

1. 範例圖產出的流程圖段：節點顯示宣告名稱、條件邊是菱形、沒有 classDef 與 `&nbsp;`。會紅：仍是 id、仍是虛線條件、仍帶紫色樣式
2. 宣告了不存在的節點 id，產生器結束碼非零並指出哪個 id。會紅：靜默忽略
3. 沒有 `node_labels` 的既有設定檔，產出除了新段落外與 v0.6.0 逐位元相同。會紅：既有項目升級後其他段落變了
4. 用 mermaid 渲染 golden file 的流程圖並截圖貼進度
5. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠

## 最容易漏的地方

- 菱形與分支標籤：一個節點有兩組條件邊時要畫兩個菱形，不可合成一個
- 標籤含引號、尖括號、換行時 mermaid 會壞，症狀是整張圖不顯示，不會有錯誤訊息
- 本 repo 公開：範例圖與 golden file 不得用任何項目的業務名詞

## 不要做

- 不做手動排版座標、不換渲染器
- 不打 tag（由協調決定）
- 不改其他子套件

## 進度
- 13:51 session-window：派出 backend-ak-graphdoc-tidy
- 13:59 backend-ak-graphdoc-tidy：實作與測試完成，待渲染截圖
  - 做法：流程圖改讀 `StateGraph` 的 builder（`builder.branches` 留有路由函式與 path_map），不讀 `get_graph(xray=1)` 的邊：攤平後分不出哪幾條條件邊屬於同一個路由函式。節點 id 與展開深度跟 xray 相同。新模組 `flowread`（讀結構）、`labels`（標籤檔）、`flowchart`（畫圖），各自排進分層
  - 暫定：菱形文字寫路由函式名。kit 沒有「路由函式判斷什麼」的宣告，只有 `@route_labels`（每個分支的說明），分支說明寫在菱形拉出的線上；鍵等於目標名時省略，同 LangGraph 的畫法（理由：單子寫「沒有就寫路由函式名」，不另造宣告）
  - 暫定：設定了 `node_labels` 才讓 `--require-declared` 擋未宣告的標籤；沒設定的既有設定檔不擋（理由：驗收 3 要既有項目升級後不變，擋了會讓既有 CI 變紅）
  - 暫定：子圖本身（例 `request`）也算可宣告的節點 id，標籤當子圖標題（理由：它是外層 builder 的節點；不給宣告的話子圖標題只能是 id）
  - 暫定：設定檔 schema 在 `contracts/dev/contracts/doc_config.py`，加選填欄位 `node_labels`（接在最後）。單子範圍寫「設定檔 schema」但它不在 `graphdoc/`；v0.5.0、v0.6.0 也是這樣改
  - 每一層畫自己的「開始」「結束」圓角節點；`Command(goto=)` 的去向（節點的 destinations）畫成一般箭頭，沒有路由函式所以不畫菱形
  - 驗收 1：`golden/sample_agent_labeled.md`（範例圖，`request:ask_missing` 刻意不宣告）；測試查有宣告名稱、domain 前置、菱形、沒有 classDef／`&nbsp;`／虛線
  - 驗收 2：`test_unknown_node_id_fails_with_the_id` 用子行程跑 `python -m dev.graphdoc`，結束碼非零、stderr 有那個 id
  - 驗收 3：`golden/v0.6.0/` 凍結 v0.6.0 的兩份產出；`test_config_without_node_labels_matches_v060_outside_new_section` 拿掉流程圖段後 markdown 逐位元相同、facts JSON 拿掉 `flowchart` 鍵後相同。`git diff` 上 `golden/sample_agent.md` 也只多了流程圖段
  - 一個節點兩組條件邊畫兩個菱形：`test_two_branch_groups_on_one_node_are_two_diamonds`；跳脫（引號、尖括號、`&`、`#`、`|`、反引號、換行）：`test_mermaid_text_escapes_what_breaks_the_chart`，golden 的範例標籤也含引號、尖括號與換行
  - 驗收 5：Python 3.11、3.14 各 537 passed、4 skipped；lint-imports 10 kept；mypy 無錯；`pre-commit run --all-files` 綠
  - 驗收 4 未做：`npx @mermaid-js/mermaid-cli` 渲染被本機權限分類器擋下，等使用者同意
  - 技術 skill：`python-expert` 在這台載不到（skill 清單與 `~/.claude/skills` 都沒有），照既有程式風格寫
  - diff 審查：低風險單，不開審查子代理
- 14:02 backend-ak-graphdoc-tidy：協調裁定暫定 (2)(3)(4) 照做；(1) 改為本單一起做菱形的判斷宣告，已完成
  - 標籤檔加 `[routes.<路由函式名>] label = "…"`：菱形用宣告的判斷，沒宣告用函式名，列在圖下「未宣告判斷的路由函式」；設定了 `node_labels` 時 `--require-declared` 擋。同一個路由函式接在兩處（例：每個 flow 後的 `route_after_flow`）宣告一次兩處都用
  - 宣告了圖上沒有的路由函式：報錯並列出名稱，`test_unknown_id_or_route_fails_with_the_name` 用子行程驗結束碼與 stderr
  - golden：`sample_agent_labeled` 宣告三個路由判斷，`route_after_flow` 刻意不宣告
  - Python 3.11、3.14 各 540 passed、4 skipped；lint-imports、mypy、`pre-commit run --all-files` 綠
  - 驗收 4 仍待使用者放行渲染
- 14:29 backend-ak-graphdoc-tidy：驗收 4 完成，使用者放行渲染
  - mermaid-cli 12.2.0 渲染 `golden/sample_agent_labeled.md` 的流程圖段：![流程圖渲染](2026-12-11-graphdoc-tidy-diagram.png)
  - 看得到：節點是宣告名稱與 domain 代號、菱形寫宣告的判斷、沒宣告的 `request:ask_missing` 與 `route_after_flow` 照舊顯示 id 與函式名；含引號、尖括號、換行的標籤正確顯示，整張圖沒壞
- 14:30 session-window：結案 backend-ak-graphdoc-tidy @ 92b88e7
