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
