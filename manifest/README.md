# dev-manifest

agent 宣告（manifest）：一份 JSON，寫一個 agent 有哪些節點、怎麼接、每個節點叫什麼、可以拿什麼問題試、一輪會有哪幾種結果。執行中的事件只帶節點 id，畫面靠這一份查名字。

本套件收：格式（型別與 JSON Schema）、從已編譯的 LangGraph 圖加標籤檔產生 manifest、版本雜湊、依版本存檔的介面，以及 `GET /agent/{id}/manifest` 端點。執行中的事件由 `dev.chat.core` 送，見最後一節。

## 注入什麼

| 參數 | 誰給 |
|---|---|
| 已編譯的圖、標籤檔、`id`、`name`、`examples`、`outcomes` | agent 自己 |
| 存檔（`ManifestArchive`） | 項目：`dev.record.postgres.PostgresRecordStore` 可直接用，測試用 `InMemoryManifestArchive` |
| `verify_token`、`can_view` | 項目，與對話端點同一套 |

本套件不依賴其他子套件。

## 最小用法

```python
from pathlib import Path

from dev.manifest import archive_manifest, build_manifest, build_manifest_router

manifest = build_manifest(
    agent,                                   # 已編譯圖，或有 get_compiled_graph() 的 agent（IntentRouter）
    labels=Path("node_labels.toml"),
    id="assistant",
    name="助手",
    examples=["怎麼查一筆資料？"],
    outcomes=[{"id": "answered", "label": "已回答"}, {"id": "handoff", "label": "轉人工"}],
)
await archive_manifest(record_store, manifest)          # 啟動時一次：這個版本沒存過才存

app.include_router(
    build_manifest_router(
        manifests={"assistant": manifest},
        verify_token=verify,
        archive=lambda r: r.app.state.record_store,     # 選填：不給時只查得到目前版本
        can_view=lambda identity, agent_id: True,       # 選填：回 False 時 403
    ),
    prefix="/agui",
)
```

不用 LangGraph 或不用標籤檔的 agent，自己組一個 dict 交給 `make_manifest(data)`：它算 `version`、補 `schemaVersion`，跑同一套驗證。

## 格式

```json
{
  "schemaVersion": 3,
  "id": "assistant",
  "name": "助手",
  "version": "3f9c0a1b2c3d4e5f",
  "groups":   [{"id": "intake", "label": "接收"}],
  "nodes":    [{"id": "flow/reply", "metadata": {"label": "回覆", "domain": "N1", "group": "intake", "emits": ["user"]}},
             {"id": "open/model", "metadata": {"label": "開放出口", "open_exit": true}},
             {"id": "open/ModelCallLimitMiddleware.before_model", "metadata": {"label": "ModelCallLimitMiddleware.before_model", "layer": "technical"}}],
  "edges":    [{"source": "classify", "target": "flow", "conditional": true, "data": {"label": "走哪個流程？"}}],
  "examples": ["怎麼查一筆資料？"],
  "outcomes": [{"id": "answered", "label": "已回答"}],
  "tools":    [{"name": "read_ticket", "label": "讀單子", "target": "path"}],
  "effects":  [{"id": "limit_reached", "label": "查到上限，用手上的資料回答"}]
}
```

| 欄位 | 意思 |
|---|---|
| `schemaVersion` | 格式版本，整數。目前是 `3`；驗證也收 `1`、`2`（存檔裡的舊版） |
| `id` | agent id，與 `/agent/{id}/...` 路徑上的相同 |
| `name` | 給人看的 agent 名稱 |
| `version` | 內容雜湊，16 個小寫十六進位字元，算法見下一節 |
| `groups[]` | 分組。`id` 給節點引用，`label` 是分組名稱。分組名稱只出現在這裡 |
| `nodes[].id` | 節點 id。子圖內的節點寫成 `外層/內層`，與 `STEP_*` 事件的 `stepName`、紀錄耗時摘要的節點名相同 |
| `nodes[].metadata.label` | 節點名稱，必填 |
| `nodes[].metadata.domain` | 選填：設計上的節點代號 |
| `nodes[].metadata.group` | 選填：`groups[].id` 之一，不放分組名稱 |
| `nodes[].metadata.parallel_group` | 選填：同值的節點會並行跑，畫面可以並排 |
| `nodes[].metadata.emits` | 選填：這個節點會產出給誰看的內容（例 `["user"]`）。內容本身在執行時用 `ACTIVITY_SNAPSHOT` 送，不放 manifest |
| `nodes[].metadata.open_exit` | 選填，只寫 `true` 或不寫（2 版起）：這個節點是 Routing 的開放出口。`build_manifest` 從節點上的宣告產生（`dev.chat.open_exit.build_react_open_exit` 貼的），不從標籤檔讀。這個節點出現在 `STEP_*` 事件或紀錄的 `timing.nodes`，就是這一輪走了出口 |
| `nodes[].metadata.layer` | 選填，只寫 `"technical"` 或不寫（3 版起）：技術層的節點，領域層不顯示。LangChain middleware 的節點（`<名字>.<hook>`，例 `ModelCallLimitMiddleware.before_model`、`kit_loop.after_agent`）一律是技術層，標籤是原名，不必在標籤檔宣告 |
| `edges[]` | `source`、`target` 是節點 id，或保留的 `__start__`、`__end__`（子圖內是 `<外層>/__start__`、`<外層>/__end__`） |
| `edges[].conditional` | 條件邊為 `true`。一個路由函式有幾個去向就有幾條 |
| `edges[].data.label` | 條件邊必填，菱形裡的判斷文字；一般邊有標籤才帶 |
| `examples[]` | 試問提示，對照 A2A Agent Card 的 `skills[].examples` |
| `outcomes[]` | 選填：一輪結束時的結果種類，由 agent 宣告。執行時 agent 送哪一種，見最後一節 |
| `tools[]` | 選填（3 版起）：工具的領域名稱，`{name, label, target?}`。`name` 是工具名，`label` 是領域層寫的「做了什麼」，`target` 是哪個參數當對象（領域層寫成「label：參數值」）。從標籤檔的 `[tools]` 來，收圖上工具節點裡的工具，與寫了 `reported_by` 的自寫節點工具 |
| `effects[]` | 選填（3 版起）：middleware 起作用時領域層寫的句子，`{id, label}`。圖上有 middleware 節點時，`build_manifest` 寫入 kit 內建的那幾句（`dev.manifest.EFFECT_LABELS`） |

驗證分兩層：

- JSON Schema 擋結構錯誤：少欄位、多出未知欄位、條件邊沒有 `data`、`version` 格式不對
- Python 型別另外擋跨欄位的錯誤：節點或分組 id 重複、`group` 指到不存在的分組、邊接到不存在的節點、outcome id、工具名、effect id 重複。`schemaVersion` 是 `1` 卻寫了 `open_exit`，或 `1`、`2` 卻寫了 `layer`、`tools`、`effects`，兩層都擋

### JSON Schema 檔

路徑固定是 `dev/manifest/manifest.schema.json`，跟著 wheel 發布；在 Python 裡用 `dev.manifest.schema_path()` 取。別的 repo 的前端拿這個檔產生 TypeScript 型別（例 `json-schema-to-typescript`）。

手寫的只有 Python 型別（`dev/manifest/model.py`），schema 檔由它產生：

```sh
uv run python -m dev.manifest.schema --write   # 改了型別後重產
uv run python -m dev.manifest.schema --check   # 檔案與型別不一致時結束碼 1
```

`manifest/tests/test_manifest.py` 在兩者不一致時會失敗。

## 兩種版本

### `version`：內容雜湊

節點、邊、標籤、`examples`、`outcomes`、`tools`、`effects`、`id`、`name` 任何一項變了，`version` 就跟著變；同一份內容不論輸入順序，算出來都相同。算法：

1. 去掉 `version`、`schemaVersion`，以及值為 `null` 的欄位（沒寫和寫 `null` 算同一份內容）
2. 排序：`nodes` 依 `id`；`edges` 依（`source`、`target`、`conditional`、`data.label`）；`groups`、`outcomes`、`effects` 依 `id`；`tools` 依 `name`；`emits` 去重後排序。`examples` 保留原順序，順序本身就是內容
3. 序列化：`json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))`，再編成 UTF-8
4. 取 SHA-256 的十六進位字串，留前 16 個字元

`dev.manifest.compute_version(data)` 實作這套算法。manifest 裡沒有浮點數，不必處理浮點表示法。

### `schemaVersion`：格式版本

欄位有任何增減或改變意思就升，包括只多一個選填欄位：schema 與型別都不收未知欄位，用舊 schema 驗證的讀取端會拒收新欄位。升了以後舊版存檔照原樣保留，讀取端依 `schemaVersion` 判斷怎麼讀。

| 版 | 變了什麼 |
|---|---|
| 1 | 初版 |
| 2 | 節點宣告加選填的 `metadata.open_exit` |
| 3 | 節點宣告加選填的 `metadata.layer`；頂層加選填的 `tools`、`effects`。迴圈層改用 create_agent，開放出口的模型節點從 `<flow>/exit_agent` 改名 `<flow>/model` |

新產的 manifest 一律帶目前的版號（`dev.manifest.SCHEMA_VERSION`），不論有沒有用到新欄位；驗證收 `dev.manifest.SUPPORTED_SCHEMA_VERSIONS` 裡的每一版。

## 標籤檔

與 `dev-graphdoc` 共用同一份 TOML，解析在 `dev.manifest.labels`。節點 id 用圖上的寫法，子圖內是 `外層:內層`；manifest 裡會換成 `外層/內層`。

```toml
[groups.intake]                 # 選填：寫了這張表，節點的 group 就必須是這裡的 id
label = "接收"

[nodes."flow:reply"]
label = "回覆"                  # 必填
domain = "N1"                   # 選填
group = "intake"                # 選填
parallel_group = "fetch"        # 選填
emits = ["user"]                # 選填：字串清單

[routes.route_after_classify]   # 路由函式名
label = "走哪個流程？"           # 必填

[tools.read_ticket]             # 工具名
label = "讀單子"                # 必填：領域層的名字
target = "path"                 # 選填：當對象的參數名
reported_by = ["flow:fetch"]    # 選填：哪幾個自寫節點回報這個工具（圖節點 id）
```

自寫節點呼叫的工具（`report_tool_call` 回報的，或節點裡直接呼叫的 LangChain tool）從圖上讀不到，宣告時寫 `reported_by`，列出呼叫它的節點；節點 id 不在圖上就 raise（改了節點名字而沒改標籤檔）。寫了 `reported_by` 的工具進 `tools[]`，回報時照它的 `target` 取對象。同一個工具 ToolNode 與自寫節點都用，仍只寫一節，`tools[]` 只有一列。`reported_by` 只用來對照圖，不進 manifest。沒宣告的工具照舊只記名字。

框架的節點與路由不必宣告：LangChain middleware 的節點自動標成技術層；create_agent 的路由函式（`model_to_tools`、`tools_to_model`、`model_to_model`、`jump_edge`）沒宣告時用 `dev.manifest.ROUTE_LABELS` 的判斷文字。圖上的工具沒寫 `[tools]`，`build_manifest` 不擋（領域層改寫工具名），擋在 `graphdoc --require-declared`。

沒寫 `[groups]` 時，分組 id 和分組名稱都取節點 `group` 的值。圖上有、標籤檔沒宣告的節點或路由函式，`build_manifest` 會直接 raise 並列出是哪幾個（正式環境的畫面每個名字都要有）。

## 端點與存檔

`GET /agent/{id}/manifest` 回目前版本；`?version=` 回那一版。檢查順序：

| 情況 | 回應 |
|---|---|
| 身分驗不過（`verify_token` 丟的） | 401 |
| 沒有這個 agent | 404 |
| `can_view(identity, agent_id)` 回 `False` | 403 |
| 版本不是目前版本，存檔裡也沒有 | 404 |

存檔只增不改：同一個 agent 的同一版只存一份，`save_manifest` 對已存的版本回 `False`、不改內容。Postgres 實作是 `manifest_versions` 表，見 `record/README.md`。

## 領域層與技術層

同一輪給兩種讀者看。`dev.manifest.domain_lines(manifest, steps)` 把步驟（`STEP_FINISHED` 用 `step_from_event` 換，或紀錄的 `timing.nodes`）換成領域層的句子，規則依序：

1. manifest 沒有的節點不出現
2. 有 `toolCalls` 的步驟：每個工具一句，「`tools[].label`：對象」；沒宣告領域名稱的寫工具名
3. `layer` 不是 `technical` 的節點寫節點的 `label`；`technical` 的不寫（沒起作用的 middleware 節點就是這樣消失的）
4. 有 `effect` 的步驟：接著寫 `effects[].label`。非技術層節點（例 子圖的模型節點記了 `context_trimmed`）標籤照出，結果接在後面

技術層照舊讀節點 id、middleware 原名、耗時與 token，不經這個函式。

## 執行中的事件與 manifest 的對應

事件由 `dev.chat.core.run_turn` 產生，串流、同步、MCP 三種入口共用。`build_copilot_router(manifest=...)` 給了 manifest 才送下面這些新欄位；沒給時，事件和以前完全相同。

| 事件 | 欄位 | 對到 manifest 的哪裡 |
|---|---|---|
| `RUN_STARTED` | `metadata.version` | `version`。之後的事件不再重複帶，前端拿它查 `/manifest?version=` |
| `STEP_STARTED` | `stepName`；`metadata: {stepIndex, startedAt}` | `stepName` 等於 `nodes[].id` |
| `STEP_FINISHED` | `stepName`；`metadata: {stepIndex, status, durationMs, modelCalls, inputTokens, outputTokens, errorCode?, toolCalls?, effect?}` | 同上；`toolCalls[].name` 對 `tools[].name`，`effect` 對 `effects[].id` |
| `ACTIVITY_SNAPSHOT` | `activityType`（`step_input`／`step_result`）、`content: {stepName, stepIndex, data}` | 內容級只送 `metadata.emits` 有值的節點 |
| `RUN_FINISHED` | `result: {status, outcome, totalMs, modelCalls, inputTokens, outputTokens, stepCount, version, answerId?, traceId?}` | `outcome` 是 `outcomes[].id` 之一，或是預設的終結種類 |
| `RUN_ERROR` | `metadata: {stepCount, version, traceId?}` | |

- `RUN_STARTED`、`STEP_STARTED`、`STEP_FINISHED`、`RUN_ERROR` 的額外欄位放在事件的 `metadata`，不放事件本身，也沒有另外送 `CUSTOM`。JS 的 `@ag-ui/client`（`runAgent` 與 `connect`，CopilotKit Runtime 轉送時也用它）會剝掉事件上它認不得的欄位，沒有選項可關；`metadata` 是協定留給呼叫端的開放物件，轉送後還在。`metadata` 不用 `ag-ui` 這個鍵（協定保留）。`RUN_FINISHED` 的 `outcome` 欄在 AG-UI 已有固定型別（成功或中斷），所以摘要放在 `result`；`ACTIVITY_SNAPSHOT` 的欄位本來就在 `content` 裡
- 事件不帶任何標籤文字，名稱一律由前端查 manifest
- `stepIndex` 是這一輪的第幾步，從 1 起算；同一節點走兩次，兩步的 `stepIndex` 不同。只送 manifest 裡有的節點
- `status`：`success`、`error`、`interrupted`、`cancelled`。`errorCode` 只放例外類別名，不帶內文與堆疊。節點丟例外或被中斷時，還沒結束的步驟在終結事件前一定會補上 `STEP_FINISHED`
- `durationMs`、`modelCalls`、token 與寫進紀錄的耗時摘要是同一份資料（`TurnTimingCollector`）
- `toolCalls`：工具節點這一步跑了哪些工具，`[{name, target?}]`；`target` 是 `tools[].target` 指的參數值。`effect`：middleware 節點這一步真的起作用才有（`limit_reached` 上限擋下迴圈、`thread_limit_reached` 整段對話到上限、`tool_limited` 單一工具到上限、`context_trimmed` 前文被精簡）。`context_trimmed` 也會落在子圖的模型節點（`<flow>/model`）：呼叫端的 middleware 裁剪了這次送出的內容。外層的上下文管理節點（`ThreadTurnLimit.before_agent`、`SummarizationMiddleware.before_agent`，見 `dev.chat.thread_context`）是 middleware 的形狀，同樣當框架節點。紀錄的 `timing.nodes[]` 帶同樣的 `tool_calls`、`effect`
- outcome：迴圈被上限 middleware 擋下、或整段對話到上限，而 agent 沒宣告別的結果時是 `limit_reached`（哪一種看 `effect`）。agent 在串流裡送 `{"event": "outcome", "data": {"id": "<outcomes[].id>"}}` 宣告；沒宣告時是 `done`、`interrupt`、`error`、`cancelled`、`incomplete` 之一。目前只有自己實作 `ChatAgent` 的 agent 送得出這個事件，`IntentRouter` 的節點還沒有宣告管道，結果只會是預設種類

### 詳細程度

只影響串流入口。由項目注入 `detail_of(identity, entry)` 決定這一輪用哪一級：

| 級 | `ACTIVITY_SNAPSHOT` |
|---|---|
| `status`（預設） | 不送 |
| `content` | `emits` 有值的節點，每步結束送一則 `step_result` |
| `full` | 每一步開始送 `step_input`、結束送 `step_result`，內容是 LangGraph `tasks` 串流給的輸入與結果 |

沒注入、判斷丟例外或回了不認得的值，一律用 `status`。判斷要看已驗身分，不能只看入口：入口通常來自請求標頭，用戶端自己就能改。同步入口只回最後結果，MCP 入口只送進度，兩者都不受分級影響。
