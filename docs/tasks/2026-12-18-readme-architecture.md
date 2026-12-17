---
type: ticket
status: closed
session: backend-ak-readme-arch
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-18T07:10:30
closed_at: 2026-12-18T07:14:58
closed_sha: d27a88b
---
# README 加架構圖：kit 在執行層與推論層之間的位置

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`README.md` 新增「架構」一節（放在「收什麼」之後），含一張 mermaid 圖、一張角色表、三段跨層的事；子套件 README 裡已有的細節改成從這節指過去，不重抄
契約：不適用（只改文件）
對應：賦能（使用者看不到：接手的人一頁看懂 kit、執行服務、背景工作佇列、推論閘道各管什麼）
風險：低（只改文件）
authorized: 「架構圖收錄在agent kit read」（2026-12-18，使用者對協調 mini-16 (3)；指的是 agent-kit README）

## 一句話

把已定案的執行與推論架構畫進 agent-kit README。GitHub 會直接渲染 mermaid，用 mermaid 畫，不放圖片檔。

## 這一步要改

1. mermaid 圖，由上往下（`flowchart TB`）：
   - 呼叫端 →（HTTP threads/runs，串流）→ 「agent 執行服務（目前 Aegra）」
   - 呼叫端 →（經 `submit` port 派工）→ 「背景工作佇列（目前 Celery worker）」
   - 兩個框裡各有一個子框「agent 編排：LangGraph 圖」
   - 兩者 → 「agent-kit」（LLM client 帶 `x-inference-priority`、時限到就斷線、錯誤分類；`submit`、`schedule`、`deliver` port；節點觀測；Postgres 連線池）
   - agent-kit →（chat/completions + 優先序 header）→ 「推論閘道：agentgateway ⇄ endpoint-picker（ext_proc）」，標「飽和：sheddable 回 429；全部摘除：立即回 503」
   - 閘道 → 「vLLM 實例 ×N」；picker 虛線 →（輪詢 /metrics 排隊數）→ vLLM
   - agent-kit → Postgres（連線池）、→ 觀測（OTel span，不含對話內容）
2. 角色表：agent 編排、agent 執行服務、背景工作佇列、推論閘道四列；欄：負責、不負責、目前的工具、可替換成。換工具只換部署範本與轉接器
3. 跨層三件，各一句加指向：逾時（呼叫端定，指向 `infra/README.md`「超載、優先序與時限」）、背壓（推論閘道負責，指向 infra-kit `endpoint-picker/README.md`）、錯誤分類（照 infra-kit「回應碼」表，指向同上與本 kit 的錯誤類表）
4. 錯誤類名、數字、回應碼的細節只留在原處，這一節只放指標

參考內容（角色表的文字可照抄改寫）：

| 角色 | 負責 | 不負責 | 目前 | 可替換成 |
|---|---|---|---|---|
| agent 編排 | 節點、分支、狀態怎麼往下傳 | 收 HTTP、存執行紀錄、排隊 | LangGraph | 換掉等於重選框架 |
| agent 執行服務 | 收請求、存狀態、串流、中斷後接續、取消 | 分佇列、優先序、背壓、批次 | Aegra | LangGraph 官方平台 |
| 背景工作佇列 | 丟出去的工作、重試、分佇列、限制同時數 | 串流、等人、保存對話狀態 | Celery | Django tasks、Dramatiq、RQ |
| 推論閘道 | 選實例、飽和時拒收低優先序、全部掛掉時快速失敗 | 重試、決定逾時 | agentgateway + endpoint-picker | Gateway API Inference Extension |

## 最容易漏的地方

- mermaid 在 GitHub 渲染失敗時整塊變成原始碼，不會有錯誤訊息：標籤裡的括號、冒號、斜線要加引號。推上去後打開 GitHub 頁面確認圖有畫出來
- 公開 repo：圖與表不得出現任何客戶、主機、業務名詞與 domain 名稱，例子用泛稱（「問答圖」「批次工作」）

## 不要做

- 不改程式；不在 README 重抄數字與錯誤類細節

實際路徑：讀者開 GitHub 上的 agent-kit README → 「架構」一節的圖與表 → 點指標到細節
寫入端：無
驗收分派：執行者自驗
手冊：不適用（理由：README 即開發者文件）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. GitHub 網頁上 README 的圖有渲染出來（進度附 `gh api` 取回的渲染結果或截圖說明）；本機用 mermaid CLI 或同等工具驗過語法
2. 表與指標裡的每個連結都點得到（相對路徑存在、infra-kit 的連到 main 上的檔）
3. `grep` 全 README 沒有客戶、主機、業務名詞；pre-commit 綠

收尾：照 agent-kit 收尾規則，併 main 並 push；打 tag 由協調決定，執行 session 不打。
技術 skill：照 agent-kit CLAUDE.md 指定的技術 skill

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 07:10 session-window：派出 backend-ak-readme-arch
- 07:13 backend-ak-readme-arch：README 在「收什麼」之後加「架構」一節：mermaid 圖（flowchart TB）、四列角色表、跨層三件（逾時、背壓、錯誤分類）只放指標，數字與錯誤類細節留在 `infra/README.md` 與 infra-kit 原處
- 07:13 backend-ak-readme-arch：暫定：圖的 agent-kit 框只寫 `submit` port（理由：kit 現在只有 `dev.contracts.submit.TaskSubmitter`，沒有 `schedule`、`deliver` port，寫上去讀者會找不到；之後加了再補一行）。已回報協調
- 07:13 backend-ak-readme-arch：暫定：觀測框寫「項目注入的追蹤」、邊寫「span 欄位，不含對話內容」，沒寫 OTel（理由：kit 不依賴 OpenTelemetry，`NodeObserver` 算欄位、交給項目注入的 sink 寫 span）
- 07:13 backend-ak-readme-arch：驗收 1（本機）：`@mermaid-js/mermaid-cli` 用系統 Chrome 產出 PNG，圖、子框、虛線與標籤都畫出來。GitHub 網頁渲染待推上去後確認
- 07:13 backend-ak-readme-arch：驗收 2：相對路徑 `infra/README.md`、`chat/dev/chat/span_fields.py` 存在；錨點用 `gh api -H "Accept: application/vnd.github.html"` 取回 GitHub 產的 id 對過：`#超載優先序與時限`、`#派背景工作`（agent-kit），`#回應碼`（infra-kit main 的 `endpoint-picker/README.md`）都在
- 07:13 backend-ak-readme-arch：驗收 3：新增段落沒有客戶、主機、業務名詞與 domain（唯一外部網址是 infra-kit 的公開 repo）；`pre-commit run --all-files` 綠；pytest 3.11、3.14 各 1016 passed、58 skipped
- 07:13 backend-ak-readme-arch：diff 審查：低風險、只改文件，未開審查子代理
- 07:14 backend-ak-readme-arch：驗收 1（GitHub）：推上 main（dd90cd7）後，`gh api -H "Accept: application/vnd.github.html"` 取回的 README 有 `data-type="mermaid"` 區塊與 `user-content-架構` 錨點；本機無頭 Chrome（一般 UA）截 GitHub 頁面，圖畫出來：呼叫端、兩個帶 LangGraph 子框的框、agent-kit、推論閘道子框含 agentgateway ⇄ endpoint-picker、Postgres、觀測。無頭預設 UA 會顯示「Unable to render rich display」，是 viewscreen 擋無頭 UA，換 UA 即正常
- 07:14 session-window：結案 backend-ak-readme-arch @ d27a88b
