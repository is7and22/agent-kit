---
type: ticket
status: closed
session: backend-ak-mcp-injection
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-15T23:53:51
closed_at: 2026-12-16T00:04:17
closed_sha: 8f219e6
---
# MCP 照 LLM 的方式由 infra 注入

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`infra/dev/infra/`（新增 MCP 伺服器的具名設定與注入點，仿 `llm_factory` 的 `LlmGateway`、`via_gateway`、`LlmRoles`）、`autoconfig.py`（多伺服器的環境變數）、`mcp_protocol.py`（每次呼叫帶當前使用者身分）、README 與測試
契約：公開函式只增不改；`MCP_URL` 單一位址的舊設定照樣可用
對應：賦能（共用層；項目改用後權限、重試、稽核才集中在閘道）
風險：中（autoconfig 的環境變數多一組，舊設定要相容）
舊版 app 相容：不適用，函式庫

authorized: 「MCP 要照 LLM 的方式由 infra 注入」（2026-12-16，使用者對協調 mini-16 (3)；回答「要照這兩張單排嗎？先做 agent-kit，打 tag 之後再派第二張」）
解讀（可駁回）：本單只做 kit 側的注入點；閘道路由、PAT 搬家與項目改用是第二張單。重試與工具權限交閘道做，kit 不另寫一套重試。

## 一句話

LLM 已經是 infra 注入、經閘道（`via_gateway`、`LlmRoles`），MCP 只有一個 `MCP_URL`，項目各自連 MCP 伺服器、繞過閘道。這張讓 MCP 也照同樣的形狀：具名的伺服器、統一經閘道、每次呼叫帶使用者身分，agent 只拿注入好的客戶端。

## 資訊與規則

1. 具名伺服器：設定是「名稱 → 伺服器 spec」（例 `github`、`drive`），第一次取用才建、建好快取，與 `LlmRoles` 同形狀
2. 經閘道：有 MCP 閘道設定時，spec 改指向閘道上該伺服器的路由；沒有閘道時原樣直連。與 `via_gateway` 同一個語意：只換送去哪裡與憑證
3. 身分：每次呼叫帶上當前這一輪的使用者身分（交給閘道做每個人、每個工具的授權）。身分從哪來由呼叫端注入，kit 不讀項目的帳號模型；沒有身分時照實不帶，不造一個
4. 重試、工具授權、稽核都在閘道；kit 只有逾時與失敗時的統一錯誤（沿用 `McpCallFailed`）與追蹤（沿用 `trace_meta`）
5. 工具的唯讀宣告沿用 MCP 規格的 `readOnlyHint`（開放出口已在用），注入點把它原樣交出，不另立標記
6. autoconfig：多伺服器的環境變數形狀由你定，寫進 README 的表；舊的 `MCP_URL` 單一設定照樣組得起來（視為一個預設名稱的伺服器）
7. README 寫：LLM 與 MCP 對照的一張表；什麼交閘道、什麼留在領域（例：「負責人只看自己項目」閘道不知道，要領域判斷）

## 最容易漏的地方

- 舊設定斷掉：只認新變數，引用端升版後起不來
- 身分在並行的兩輪之間串錯：用全域或模組層變數存當前使用者，兩個請求同時進來時帶到別人的身分（不會有錯誤訊息）
- 快取把身分一起快取：客戶端快取住第一個使用者的身分

實際路徑：組裝根 → infra 注入具名 MCP 客戶端 → 節點呼叫工具 → 帶當前身分經閘道 → MCP 伺服器
寫入端：注入點本身是唯一建客戶端的地方
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不打 tag（協調打）
- 不改項目 repo、不改 dev-infra 的閘道設定
- 不在 kit 寫重試
- 不寫客戶資料、主機位址、密鑰、業務名詞（本 repo 公開）

## 驗收

1. 兩個具名伺服器，一個經閘道、一個直連，各自送到對的位址與憑證。會紅：閘道改寫套到全部，或名稱對錯伺服器
2. 兩輪並行、身分不同，各自的呼叫帶自己的身分（用替身伺服器記下收到的身分比對）。會紅：串到另一輪的身分
3. 只設舊的 `MCP_URL`，autoconfig 照樣組得起來並呼叫成功。會紅：舊設定起不來
4. 3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 23:53 session-window：派出 backend-ak-mcp-injection
- 23:56 backend-ak-mcp-injection：開工。python-expert skill 在本機找不到（Skill 工具與檔案系統都沒有），照 repo 既有風格寫。暫定：身分用 HTTP header（X-User-Id、X-Tenant-Id）帶，閘道只看 header 就能授權，不必解 JSON-RPC 本文（閘道設定在第二張單，未打 tag 前可改）
- 00:03 backend-ak-mcp-injection：做完。新模組 `dev.infra.mcp_factory`（`McpServerSpec`、`McpGateway`、`via_mcp_gateway()`、`McpServers`）；`McpProtocolClient` 加 `identity`（每次呼叫取一次的 callable，也可單次 `identity=` 覆寫）與 `list_tool_defs()`（`annotations` 原樣交出，含 `readOnlyHint`）；autoconfig 加 `MCP_SERVERS`、`MCP_GATEWAY_URL`、`MCP_GATEWAY_API_KEY`、`MCP_<名稱>_{URL,TOKEN,TIMEOUT,GATEWAY,ROUTE}`，舊 `MCP_URL` 組成直連的 `default`，`Infra.mcp` 照舊、新增 `Infra.mcp_servers`、`autoconfigure(mcp_servers=, mcp_identity=)`；README 加 LLM／MCP 對照表與交閘道／留領域表
- 00:03 backend-ak-mcp-injection：暫定：只有舊 `MCP_URL` 的 `default` 一律直連，有閘道也不改（它是明寫的位址）；經閘道時 `MCP_<名稱>_URL` 可不設。暫定：不提供轉成 LangChain `BaseTool` 的函式（範圍外，項目改用時再看）
- 00:03 backend-ak-mcp-injection：驗收會紅已驗：注入「閘道套到全部」「名稱對錯伺服器」「快取時把身分存住」「只認新變數」四種錯，對應驗收測試都紅
- 00:03 backend-ak-mcp-injection：diff 審查：唯讀子代理，`python-expert` 本機載不到（Skill 工具與檔案系統都沒有），照一般 Python 正確性審。必修 1 項：`resolve_settings().values["mcp"]` 少了舊的 `url`、`timeout` 鍵，已補回並加測試。已修：spec／client／閘道的 repr 會印出 token（改 `repr=False`）、非 ASCII 身分丟 UnicodeEncodeError 而不是 `McpCallFailed`、閘道改寫連非憑證 header 一起丟（改成只換 `Authorization`）、`.importlinter` 補 `mcp_factory`、`mcp_identity` 跟引用端物件同時給改成 ValueError、`gateway_api_key` 列為保留名。未修（小事）：沒閘道時不檢查 `MCP_<名稱>_GATEWAY` 的值；純閘道用法要給 `McpServerSpec` 一個位址；`ToolAnnotations` 規格外的鍵會被 SDK 丟掉
- 00:03 backend-ak-mcp-injection：3.11、3.14 各 828 passed／57 skipped；mypy、lint-imports、pre-commit 綠
- 00:04 session-window：結案 backend-ak-mcp-injection @ 8f219e6
