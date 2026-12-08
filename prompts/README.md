# dev-prompts

提示詞管理：提示詞放成獨立檔，跟程式一起進 git；每次模型呼叫的 trace 帶上提示詞名稱與指紋；推上主幹前，指紋跟鎖檔不同就停下來，二選一：跑評估，或直接更新成新版（記為「未評估」）。

本套件不讀環境變數（命令列的 `DEV_PROMPTS_ACCEPT` 除外），不依賴任何追蹤套件。

## 提示詞檔

一支一個 `<名稱>.prompt`。開頭一段 YAML（`---` 包住），欄位沿用 Dotprompt（`name`、`model`、`config`、`input`），全部選填；`name` 寫了就要跟檔名相同。其後是本文，變數寫成 `{{today}}`，只做簡單代入，不支援 Handlebars 的其他語法。

```text
---
model: some-model
---
你是範例助手。今天是 {{today}}。
```

```python
from pathlib import Path
from dev.prompts import PromptLibrary

PROMPTS = PromptLibrary(Path(__file__).parent / "prompts")
prompt = PROMPTS.load("aide.system")       # 或 load_prompt("aide.system", 目錄)
rendered = prompt.render(today="2026-12-08")   # 缺變數 raise MissingVariablesError，不留空
```

隨套件發行的提示詞用 `importlib.resources.files("你的套件") / "prompts"` 當目錄，從 wheel 安裝後也找得到。

### 指紋

`prompt.sha` 是 sha256 前 16 碼，算在**代入前的整份原檔**上（YAML 段加本文，換行統一成 `\n`）。代入不同變數，指紋不變；改 `model` 或 `config`，指紋會變。鎖檔、`graphdoc` 文件、trace 用的是同一個值。

## trace

指紋走 LangChain 的 metadata，鍵是 `prompt.name`、`prompt.sha`。項目用 callbacks 接的追蹤（Langfuse、OpenTelemetry 的 LangChain instrumentation）會把 metadata 放上那次模型呼叫的 span。

| 呼叫點 | 怎麼帶 |
|---|---|
| `dev.chat` 的 `build_react_subgraph(system_prompt=prompt)` | 給 `Prompt` 或 `RenderedPrompt` 就自動帶 |
| `dev.chat` 的 `LLMIntentClassifier` | 自動帶（kit 自己的提示詞 `chat.intent_classifier`） |
| 項目直接呼叫模型 | 用 `traced()`，見下 |

**直接呼叫模型要用 `traced()`，不然 trace 不帶指紋。** LangChain 只從 config 把 metadata 帶進模型呼叫，訊息本身帶不過去。

```python
reply = await rendered.traced(model).ainvoke([rendered.message(), HumanMessage(content=text)])
```

`traced(model)` 是 `model.with_config(metadata=…)`，跟 LangGraph 節點自己的 metadata 合併，不會蓋掉。

## 鎖檔與二選一

項目根目錄放設定檔 `dev-prompts.toml`，路徑都相對於它：

```toml
directories = ["agent/prompts"]   # 放 .prompt 的目錄，不含子目錄
lock = "prompts.lock.json"        # 選填，預設 prompts.lock.json
main_branch = "main"              # 選填，推到這個分支才檢查

[eval]                            # 一支提示詞對一條評估指令
"aide.system" = "uv run python -m tests.aide.run_eval"
```

鎖檔每支提示詞記：指紋、狀態（`評估過`／`評估不過`／`未評估`）、run tag、通過數、更新時間，直接更新時另記 `approved_by`。只有 `eval` 與 `accept` 寫它。

| 命令 | 做什麼 |
|---|---|
| `dev-prompts check` | 所有提示詞的指紋跟鎖檔一致才回 0；不一致時列出哪幾支，印出 `eval`、`accept` 兩個指令。只讀 |
| `dev-prompts eval <名稱>` | 跑登記的評估指令；結束碼 0 記 `評估過`，其他記 `評估不過`，連同 run tag 寫進鎖檔。評估不過也寫，提交不擋，由人決定 |
| `dev-prompts accept <名稱>` | 不跑評估，新指紋寫進鎖檔，狀態 `未評估` |

`DEV_PROMPTS_ACCEPT=deny` 時 `accept` 拒絕，要帶 `--approved-by "<誰、原話>"` 才放行，那段文字一起記進鎖檔。執行 session 用這個變數跑，直接更新就一定經過人。

`eval` 傳給評估指令的環境變數：

| 變數 | 內容 |
|---|---|
| `DEV_PROMPTS_NAME` | 提示詞名稱 |
| `DEV_PROMPTS_SHA` | 指紋。評估程式用 `dev.eval.run_tag.build_run_tag(..., prompt_sha=os.environ["DEV_PROMPTS_SHA"])`，結果檔與 experiment 名稱看得出是哪一版 |
| `DEV_PROMPTS_RUN_TAG` | 預設的 run tag，可以照用 |
| `DEV_PROMPTS_RESULT` | 一個檔案路徑。評估程式可以寫 `{"passed": 18, "total": 20, "run_tag": "…"}`，鎖檔照記；沒寫就只記結束碼與預設 run tag |

### 推主幹時檢查（pre-commit 的 pre-push hook）

```yaml
# 項目的 .pre-commit-config.yaml
default_install_hook_types: [pre-commit, pre-push]
default_stages: [pre-commit]       # 既有的 hook 不要在 pre-push 再跑一次
repos:
  - repo: https://github.com/is7and22/agent-kit
    rev: v0.6.0
    hooks:
      - id: dev-prompts-check
```

hook 的指令是 `uv run --no-sync dev-prompts check --pre-push`，只在推到主幹時檢查。設定檔不在 git 根目錄時，hook 加 `args: [--config, 子目錄/dev-prompts.toml]`；鎖檔改了名字的，`files:` 也要跟著改。

- 分支看 pre-commit 給的遠端 ref（`PRE_COMMIT_REMOTE_BRANCH`），不看本地分支名。`git push origin HEAD:main` 從別的分支推，一樣會檢查
- 比對的是要推上去的那個 commit（`PRE_COMMIT_TO_REF`），不是工作目錄。`accept` 寫了鎖檔卻沒提交，會在這裡紅，並提示把鎖檔提交
- 只有 `.prompt`、`prompts.lock.json`、`dev-prompts.toml` 有變才觸發；只改程式不觸發。只刪一支 `.prompt`、沒動鎖檔時 pre-commit 不觸發（它濾掉已不存在的檔案），靠 CI 的 `check` 補
- 本機提交、推其他分支都不檢查；非互動，不問問題
- 一次推多個 ref 時，pre-commit 只拿第一個 ref 跑 hook。推主幹請單獨推

`--no-verify` 會跳過 hook，所以 CI 在主幹另跑一次：

```yaml
- name: 提示詞指紋
  run: uv run --no-sync dev-prompts check
```

### 流程

1. 改 `.prompt`，提交幾次都不檢查
2. 推主幹，hook 紅，印出兩個指令
3. 二選一：`dev-prompts eval aide.system`（跑評估、寫鎖檔），或 `dev-prompts accept aide.system`（寫鎖檔、未評估）。直接更新由人決定
4. 提交鎖檔，再推，綠
5. CI 的 `check` 綠
