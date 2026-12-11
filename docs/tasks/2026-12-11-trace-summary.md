---
type: ticket
status: closed
session: backend-ak-trace-summary
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-11T16:51:30
closed_at: 2026-12-11T17:03:15
closed_sha: "8941e88"
---
# 新增 dev 工具：問 agent 一句之後，從 OpenObserve 印一份固定格式的摘要

主題歸：mini-16（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：新增一個 dev 群組的 workspace 子套件（名稱照既有 `dev-*` 慣例，例 `dev-trace`），含命令列入口、測試、README；根 `pyproject.toml` 的 workspace 與 dev 群組各加一行；其他子套件不動，只讀 graphdoc 的節點標籤檔格式
契約：不用改，新增工具，不動既有公開介面
對應：賦能（使用者看不到：開發用的觀測工具）
風險：低（唯讀查詢，不碰任何 agent 執行路徑）
舊版 app 相容：不適用，函式庫

## 一句話

開發 agent 時每問一句都要看走了哪些節點、呼叫模型幾次、token、各段耗時、有沒有錯；Langfuse 與 OpenObserve 的畫面是給人深入查單筆用的，每次點開一棵幾十層的樹太累也容易漏。做一支唯讀工具，給 trace id 或「最新一筆」，查 OpenObserve 印出固定格式的摘要。同一筆查兩次輸出一樣，不經 LLM。各項目只給設定。

authorized: 「要」（2026-12-11 16:51，使用者對 mini-16，回「要把摘要腳本做成 agent-kit 的通用工具嗎？」；前一則提案：每問一句印固定格式摘要，走了哪些節點、呼叫模型幾次、token 數、每一段耗時、有沒有錯誤，用腳本查 OpenObserve 的 API）

## 資訊與規則

- 讀的 span 是自動埋點產的，各 LangGraph agent 都一樣：`invoke_agent LangGraph`（一次提問的根）、`execute_task <節點>`（節點）、LLM 呼叫的 span（帶 `gen_ai.usage.*` token 屬性）、工具與 MCP 呼叫的 span、模型閘道的 span。實際屬性名先查一筆真資料再定，不憑記憶
- 查詢走 OpenObserve 的 search API（`POST /api/<org>/_search?type=traces`，SQL）。主機、org、服務名稱、認證都從環境變數或命令列參數取，不寫死；本 repo 公開，README 與測試不得出現任何項目的主機、org 名或密鑰
- 輸入：trace id，或「最新一筆」（指定服務在最近 N 分鐘內最新的 `invoke_agent` 根）
- 輸出兩種：給人讀的文字（固定欄位順序：時間、trace id、總耗時；節點依執行順序、各自耗時；模型呼叫次數、每次的 token 與耗時、合計；工具呼叫與耗時；錯誤的 span 與訊息；Langfuse 與 OpenObserve 的網址）與 `--json`（同樣欄位，給測試或其他工具用）
- 節點名稱：給了 graphdoc 的節點標籤檔（`node_labels` 那份 TOML）就顯示標籤與設計代號，沒給就顯示 id
- Langfuse 網址要 project id，有給才印；不給不報錯
- 不呼叫 LLM，不寫入任何東西

實際路徑：命令列入口（名稱由你定，照既有 `[project.scripts]` 慣例）
寫入端：無（唯讀）
驗收分派：執行者自驗
手冊：不適用（開發工具，沒有使用者畫面）
資源：手機 無；頻道 無；併主幹 自己的分支併 main；閘門 無；等 無

## 驗收

1. 夾具：一筆從 OpenObserve 匯出的真 trace（去掉 prompt 原文、主機、org 等可辨識內容），跑出的文字輸出與 golden file 逐字相同；同一份夾具跑兩次輸出相同。會紅：欄位順序或數字變了而 golden 沒改
2. 節點順序依開始時間，不依回傳順序：夾具把 span 打亂順序餵進去，輸出不變。會紅：輸出跟著回傳順序變
3. 模型呼叫次數與 token 合計：夾具裡 N 次呼叫，輸出 N 與各次 token 的加總。會紅：少算一次或合計不等於各次之和
4. 錯誤：夾具裡一個 span 狀態是 error，輸出列出它與訊息；沒有錯誤時寫「無」。會紅：錯誤沒列出
5. 給了標籤檔顯示標籤，沒給顯示 id；給了 Langfuse project id 才印 Langfuse 網址。會紅：任一條件下輸出不符
6. 「最新一筆」：替身 API 回多個根，取最新的 `invoke_agent`；最近 N 分鐘沒有時明確說找不到，不印空摘要。會紅：取錯或印空的
7. 公開 repo 檢查綠（`forbidden-text` 公開 repo 那條），Python 3.11 與 3.14 的測試綠、`pre-commit run --all-files` 綠

## 最容易漏的地方

- 一次提問底下會有不在 `invoke_agent` 子樹裡的 span（例：graph 之前連 MCP 的幾筆是另一個根，或另一條 trace）；只走子樹會少算，摘要卻看起來完整。用同一個 trace id 撈全部 span，再說明哪些不在子樹
- OpenObserve 的時間單位是微秒，Langfuse 網址與時間窗要換算；換錯不會報錯，只會開到空的頁面
- 夾具去識別化後要重算 golden；golden 裡不得留下真 trace 的主機或 org

## 不要做

- 不接 Langfuse 的 API（原文只在 Langfuse，本工具只摘要 OpenObserve 有的）
- 不呼叫 LLM 做摘要
- 不打 tag，tag 由協調決定
- 發現非改其他子套件的公開介面不可，停下來回報

## 進度
- 16:51 session-window：派出 backend-ak-trace-summary
- 17:02 backend-ak-trace-summary：完成。新增子套件 `trace/`（`dev-trace`，import `dev.trace`，命令列 `dev-trace`），只用標準函式庫、不依賴其他子套件（import-linter 加 `trace-is-leaf`）
  - 屬性名照本機一筆真 trace 定：`start_time`/`end_time` 是奈秒、`duration` 是微秒；子圖也產 invoke_agent，根取「祖先裡沒有 invoke_agent」的那個；模型閘道的 SERVER span 跟 LLM span 是兄弟不是子孫，依時間與所屬節點配對，不重複計次
  - 「最新一筆」：依 trace 分組取最早的 invoke_agent 當根，再取根最新的 trace；只取開始時間最大的 span 會被舊 trace 子圖裡較晚的 invoke_agent 騙走
  - 不在子樹的 span 另列一段，模型、工具、錯誤、MCP 請求落在子樹外時標「（子樹外）」
  - 暫定：節點 id 用外層節點名串成 `flow:node`（同 graphdoc），兩層以下的 id graphdoc 不展開、標籤檔查不到就顯示 id；Langfuse 網址帶 `?timestamp=`（UTC ISO），沒給 host 用 Langfuse Cloud（可回頭，都只影響顯示）
  - 驗收：1–6 各有測試；夾具兩份去識別化的真 trace，golden 文字與 JSON 各一；突變檢查（不排序、閘道重複計次、合計少算、錯誤不列、時間單位換錯、標籤不套、最新一筆取錯）各自轉紅
  - 檢查：Python 3.11 與 3.14 的 pytest（585 passed）、mypy、lint-imports、`pre-commit run --all-files` 綠
  - diff 審查：本單風險低，第四章只要求中、高級，未開審查子代理。`python-expert` skill 在本機找不到，沒載到
- 17:03 session-window：結案 backend-ak-trace-summary @ 8941e88
