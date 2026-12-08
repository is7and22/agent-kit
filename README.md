# agent-kit

LangGraph agent 的共用層：對話端點（AG-UI）、interrupt 與 resume、意圖路由、節點宣告、評估，以及 agent 端接外部資源的轉接（JWT、checkpointer、LLM、MCP client）。沒有業務程式。

本 repo 公開，授權 Apache-2.0。真實的使用者資料、主機位址、網域、帳號、密鑰與任何業務名詞都不得放進來；pre-commit 擋常見的幾種。

## 收什麼

整個 repo 一個版本號，底下是五個子套件，import 前綴都是 `dev`（命名空間套件）：

| 子套件 | import | 內容 |
|---|---|---|
| `chat/` | `dev.chat` | AG-UI 端點、事件轉換、interrupt 與 resume、對話歷史、thread_id、狀態基底、意圖路由、flow 建構器 |
| `contracts/` | `dev.contracts` | 節點與工具的宣告詞彙 |
| `eval/` | `dev.eval` | 評估機制；Langfuse 同步是選用安裝 `[langfuse]` |
| `graphdoc/` | `dev.graphdoc` | 由宣告產生 agent 說明文件的命令列工具，`--check` 比對文件與程式有沒有分岔 |
| `infra/` | `dev.infra` | JWT 驗證、checkpointer、LLM 建構、MCP client、log 接線，以及照環境變數組好這幾樣的自動配置層 |

共用層不自己取外部資源，也不依賴任何追蹤套件：LLM、checkpointer、callbacks 都由項目的組裝根注入。整個 repo 只有 `dev.infra.autoconfig` 讀環境變數，它照約定的變數名替組裝根把五樣組好；不用它的項目照舊自己組。

## 版本

照 semver 打 tag（`v0.1.0`）。項目引用時指定 tag，不跟 main。打 tag 由協調決定。

## 引用

```toml
dependencies = [
    "dev-chat @ git+https://github.com/is7and22/agent-kit@v0.1.0#subdirectory=chat",
    "dev-contracts @ git+https://github.com/is7and22/agent-kit@v0.1.0#subdirectory=contracts",
]
```

子套件之間的相依（例：`dev-chat` 依賴 `dev-contracts`）在本 repo 裡由 uv workspace 解析；從 git 引用時要把用到的每個子套件都寫出來、指同一個 tag，否則安裝工具會去 PyPI 找，找不到或裝到別人的同名套件。相依關係：`dev-chat` → `dev-contracts`；`dev-graphdoc` → `dev-chat`、`dev-contracts`；`dev-contracts`、`dev-eval`、`dev-infra` 不依賴其他子套件。

連不到 GitHub 的環境先在能連的地方打成 wheel 帶進去。

項目根目錄不得有 `dev.py` 或帶 `__init__.py` 的 `dev/`，會蓋掉命名空間。

## 支援的 Python

3.11 以上。CI 跑 3.11 與 3.14。

## 開發

uv workspace，五個子套件各自是一個發行套件。

```sh
uv sync
uv run pytest
uv run lint-imports   # import 邊界，設定在 .importlinter
uv run mypy
pre-commit run --all-files
```

各子套件的用法見各自的 README。

## 相容性變更

### v0.5.0：`GraphIntrospectable` 只剩一份定義

`dev.chat.declare.GraphIntrospectable` 改為 `dev.contracts.graph.GraphIntrospectable` 的別名，舊 import 路徑照用。語意變了：它現在要求 `graph_nodes()`、`graph_edges()`、`flow_names`。原本只實作 `flow_names`、`get_flow_graph()`、`get_compiled_graph()` 三個成員的類別，`isinstance(x, GraphIntrospectable)` 會從 True 變 False。這類類別改實作新的 `dev.chat.declare.FlowGraphs`（就是原本那三個成員），或補上 `graph_nodes()` 與 `graph_edges()`。`IntentRouter` 兩個都滿足。
