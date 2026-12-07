# agent-kit

LangGraph agent 的共用層。本 repo 公開，收什麼、版本與引用見 `README.md`。

## 規則

- 不得出現業務名詞、客戶資料、主機位址、密鑰。測試資料一律用明顯是假的值
- 子套件不自己取外部資源（LLM、checkpointer、DB、MCP 位址），一律由呼叫端注入
- 不依賴 Langfuse、OpenTelemetry；追蹤由呼叫端注入 callbacks
- `dev/` 底下不放 `__init__.py`（命名空間套件）

## 改到哪裡載哪份 skill

| 路徑 | skill |
|---|---|
| `chat/`、`contracts/`、`eval/`、`infra/`、`.github/workflows/` | `python-expert` |
| `docs/tasks/` | 不必載 |

審查上面這些路徑的 diff，審查子代理也載同一份。

## 收尾

測試（3.11 與 3.14）與 `pre-commit run --all-files` 綠才併 main。不打 tag，打 tag 由協調決定。
