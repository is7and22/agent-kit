# 自動配置層與 MCP 協定客戶端（v0.4.0）

主題歸：dave-7e（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`infra/dev/infra/` 新增自動配置層與 MCP 協定客戶端、它們的測試、`dev.infra` 的說明與 README；`chat`、`eval`、`contracts` 不動；既有公開函式與類的簽名不改
契約：不用改，只新增模組，既有介面不變
對應：賦能（使用者看不到：引用端少寫一份讀設定與組裝的程式）
舊版 app 相容：不適用，函式庫，既有介面不變

## 一句話

引用端現在要自己讀環境變數、組 LLM、MCP、checkpointer、JWT 驗證與 log，每個項目寫一份。kit 加一層自動配置：照約定的環境變數名把五樣組好，只有這一層讀環境變數，核心模組照舊不讀。同時補一個真正走 MCP 協定的客戶端（現有 `dev.infra.mcp_client` 是 HTTP `POST /call`，不是 MCP）。

authorized: 「llm 應該是 infra 注入的, 應該是類似 spring 那樣,約定大於設定. 可以討論」「log 也是」「要」（2026-12-08，使用者對協調）
協調解讀（可駁回）：「要」同意的是以下定案，範圍以此為界：

1. 五樣：LLM、MCP 協定客戶端、checkpointer、JWT 驗證、log
2. 只有自動配置層讀環境變數；`llm_factory`、`llm_spec`、`checkpointer`、`security`、`mcp_client` 照舊不讀
3. 缺值一次列全並起不來（不是缺第一個就丟）
4. 啟動時印一張生效設定表，密鑰遮掉
5. 引用端傳了物件，那一樣就不讀環境變數
6. 五樣各自可單獨關
7. LLM 沿用 `LLM_*` 這組名字；其他四樣的名字由執行端定，寫進 README 的一張表
8. 舊介面不動，發 v0.4.0（tag 由協調打）

## 這一步要改

1. **MCP 協定客戶端**：用 `mcp` SDK 的 streamable HTTP 客戶端，提供列工具與呼叫工具，逾時明設，失敗統一丟一個例外型別，trace context 經 `params._meta` 帶到 server。參考實作是唯一的引用端 faninsights 的 `agent/infra/fi/infra/mcp_client.py`（行為照它，不搬它的業務名詞）。名字不能跟現有 `dev.infra.mcp_client` 撞：既有模組與 `McpClient` 的 import 路徑照舊可用，新模組另取名，兩者的差別寫進 `dev.infra` 的 docstring
2. **自動配置層**：一個進入點，回傳組好的五樣（或關掉的那樣是 None）。LLM 經 `llm_factory`／`llm_spec`、checkpointer 經 `open_postgres_checkpointer`（含 `schema=`）、JWT 經 `JwtVerifier`，不另寫一套。LLM 的假模型開關、錯誤分類若 faninsights 的 `llm.py` 有而 kit 沒有，一起收進來（先列出差異寫進進度）
3. **log**：faninsights `log.py` 做的事（服務 logger 設 INFO、loguru 轉進標準 logging）收成一樣，logger 名由引用端給或由設定給
4. 生效設定表：一次啟動印一次，列每一樣是「環境變數／引用端物件／關閉」與實際值，密鑰（API key、JWT secret、連線字串的密碼）遮掉
5. README：「本套件不讀環境變數」改寫成「只有自動配置層讀」，附環境變數名表與一個最小用例
6. import 邊界（`.importlinter`）照舊綠；自動配置層若要放在新位置，在邊界設定裡寫清楚誰能 import 它

實際路徑：引用端啟動 → 呼叫自動配置進入點 → 讀環境變數（或收引用端物件）→ 缺值一次列全丟例外 → 組五樣 → 印生效設定表 → 交回引用端
寫入端：環境變數只由自動配置層讀；五樣物件只由自動配置進入點或引用端自己建
驗收分派：執行者自驗，不開 qa
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. `grep -rn "os.environ\|getenv" infra/dev/infra` 只命中自動配置層的檔案；核心模組有一處就紅
2. 同時缺三個必填值時，例外訊息三個都列出（測試斷言三個名字都在）；只列第一個就紅
3. 引用端傳入 LLM 物件、環境變數全刪時，LLM 那樣不報缺值（測試用 monkeypatch 清空 `LLM_*`）
4. 生效設定表的測試：給一個含密鑰的設定，輸出不含密鑰原文、含遮罩
5. MCP 協定客戶端對一個測試內起的 MCP server（SDK 的 FastMCP 即可）列工具、呼叫工具成功；server 回 `isError` 時丟統一例外；`_meta` 收到 traceparent
6. 既有測試全綠、不改斷言（舊介面不動的證據）；Python 3.11 與 3.14 綠、`pre-commit run --all-files` 綠

## 最容易漏的地方

- 新 MCP 模組若取名 `mcp.py` 放在 `dev/infra/` 底下，模組內 `import mcp` 可能解析成自己而不是 SDK（相對 import 規則下通常不會，但測試要真的 import 到 SDK 的 `Client`），**錯了時是 AttributeError 而不是名字衝突的訊息**
- 「各樣可單獨關」與「缺值起不來」交叉：關掉的那樣不能報缺值；測試要有「關掉 MCP、不給 MCP 位址」這一案
- 連線字串的密碼藏在 URL 裡（`postgresql://u:p@h/db`），只遮 key 名含 secret 的欄位會漏掉
- 公開 repo：範例、測試、README 不寫客戶資料、主機位址、真實模型名以外的業務名詞

## 不要做

- 不改既有公開函式與類的簽名、不刪 `dev.infra.mcp_client`
- 不改 faninsights（升 v0.4.0 那張另開，排在別的單之後）
- 不打 tag；發現非破壞既有介面不可就停下來回報協調

## 進度

14:45 backend-ak-autoconfig：做完，3.11 與 3.14 各 430 passed、lint-imports 7 條守住、mypy 與 pre-commit 綠。

新增模組：

- `dev.infra.autoconfig`：`autoconfigure()`（async context manager，回 `Infra(llm, mcp, checkpointer, jwt, log)`）與 `resolve_settings()`（只讀設定、不組物件）。環境變數名表寫在 `infra/README.md`
- `dev.infra.mcp_protocol`：`McpProtocolClient`，失敗一律丟 `McpCallFailed`。trace context 有兩條路：行程有 OpenTelemetry span 時由 SDK 寫進 `_meta`；沒有的引用端傳 `trace_meta`
- `dev.infra.log`：`configure_logging()`
- `dev.infra.llm_fake`：`FakeToolCallingModel`
- `dev.infra.llm_errors`：`LlmFailure` 與 `classify_failure()`

跟參考實作 `llm.py` 比，kit 原本缺的有三項，這次都收進來：

1. 假模型：開關是 `LLM_FAKE=1`
2. 錯誤分類：429 改叫 `RATE_LIMITED`，參考實作叫 `BUDGET_EXCEEDED`，那是閘道預算的業務說法
3. `LLM_*` 讀法：`LLM_BASE_URL` 改成選填，因為直連 provider 時不需要

參考實作寫死 `temperature=0`、`max_retries=0`。kit 沿用 `LlmSpec` 的預設值（0.3、provider 預設），要不同就設 `LLM_TEMPERATURE` 和 `LLM_MAX_RETRIES`。

請協調知道的決定：`mcp` SDK 硬相依 `opentelemetry-api`，既有的 `tests/test_dependency_tree.py` 只准它經 `fastapi` 進來。這支測試沒改，改成把 `mcp` 與 `httpx2` 放進選用安裝 `dev-infra[mcp]`，做法跟 `[google]` 一樣。沒裝 `[mcp]` 時，自動配置層照樣 import 得起來；MCP 開著卻沒裝 SDK 的話，跟缺值一起列在 `InfraConfigError` 裡。faninsights 升 v0.4.0 時，相依要寫 `dev-infra[mcp]`。

diff 審查：開了唯讀子代理。`python-expert` 在本機任何 skill 目錄（`~/.claude/skills`、dave 與本 repo 的 `.claude/skills`、plugins）都找不到，主 session 和子代理都沒載到，所以照一般 Python 實務審。結果必修 1、可修 4，都已修：

- 必修：生效設定表原本沒遮 `MCP_URL`、`LLM_BASE_URL` 裡的 userinfo 與 query 密鑰。現在三個 URL 都經 `mask_conninfo`，query 名字含 password、token、secret、key 的值都遮掉
- 可修：密碼裡有沒編碼的 `#`、`/` 時，`urlsplit` 會切錯而整段漏出。改成用最後一個 `@` 切 userinfo
- 可修：驗收 1 原本要人跑 grep，現在有 `test_only_autoconfig_reads_env` 自動檢查
- 可修：沒裝 `[mcp]` 時原本拖到組裝才丟 `ModuleNotFoundError`，改成在 `resolve_settings` 就併進錯誤清單
- 可修：`.importlinter` 的 `autoconfig-is-top` 註明新增模組要加進 `source_modules`
