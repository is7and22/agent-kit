# dev-docflow

一批文件（一個集合，幾件到上千件）經過遮蔽、分組、逐組摘要、合併、抽取欄位、審稿，產出摘要與欄位；審稿不過就依設定改寫，改寫輪數用完標高風險。業務類型只寫設定，不改結構。

每個部分在圖上是一個節點，讀圖就知道系統在做什麼。下面兩張圖由 `dev-graphdoc` 產生，不是手畫的。

## 依賴

只往 `dev-contracts`、`dev-prompts`、`dev-eval` 依賴，`.importlinter` 的 `docflow-deps` 守著。實測腳本另外要 `dev-infra` 的 checkpointer 與 sqlite checkpointer，放在選用安裝 `[bench]`。

模型、checkpointer、儲存層都由組裝根注入。`DocStore` 的方法全是 `async def`，節點一律 `await`，正式實作可以直接用 async 的資料庫驅動。

## 12 個部分

| 部分 | 介面 | 預設實作 | 節點 |
|---|---|---|---|
| 載入 | `Loader.load(source) -> Collection` | 無。缺的來源寫在 `Collection.missing`，原樣進產出 | `load` |
| 遮蔽 | `Redactor.redact(item) -> Item` | 無。沒設就建不了圖；丟例外或回空字串，集合標 fail，不送原文（重試與略過見「路由設定點」） | `redact` |
| 分組 | `Grouper.group(items) -> list[Group]` | `DefaultGrouper`：小批整批一組；可依欄位分組；依天切段、每段有上限、相鄰小段合併、沒時間的放最後 | `group` |
| 選範例 | `ExampleSelector.select(collection, k, exclude)` | `NoExamples`；`PoolExampleSelector` 從範例池挑。收到的集合只帶遮蔽後的項目、不帶附件，實作拿它算向量也不會送出原文。評估模式節點一律排除本集合，選回來再濾一次。挑到的範例經同一個 Redactor 遮蔽，遮蔽失敗集合標 fail | `select_examples` |
| 摘要 | `Summarizer.run(group, items, prompt, examples) -> Output` | `LlmSummarizer`，提示詞走 `dev.prompts` | `summarize`，每組一個 `Send` 平行跑 |
| 合併 | `Combiner.run(outputs, budget) -> Output` | `TreeCombiner`；另有 `MapReduceCombiner`、`RefineCombiner`、`ConcatCombiner`；`skip_if` 設跳過條件（預設只有一份就不合併）。實作的 `run` 宣告了 `context` 參數，節點另傳 `CombineContext`（載入件數、各組 label） | `combine` |
| 抽取 | `Extractor.run(text, schema, sources) -> Extraction` | `LlmExtractor`：回 JSON，每個值附項目 id 與引文；引文去掉空白後對不回那一件原文，值就清空。回應解析不了時 `Extraction.error` 非空，圖記一條阻擋的 `docflow.extract_parsed`，每輪都算，最後是高風險。實作的 `run` 宣告了 `combined` 參數，節點另傳合併產出的 `Output`（拿得到合併給的 `fields`） | `extract` |
| 規則檢查 | `RuleCheck.check(output) -> CheckResult` | 無 | `rule_check` |
| 模型評審 | `Judge.judge(output, source, rubric) -> list[CheckResult]` | `StepJudge`：固定評估步驟；判定可設二元，或分數加門檻；評審模型可以另外注入。沒回到的項目算不過 | `judge` |
| 彙總 | `Aggregator.decide(results, round) -> Verdict` | `DefaultAggregator`：阻擋項有不過的，還有輪數就 revise，沒有就 high_risk；產出本身是空的就 fail | `aggregate` |
| 改寫 | `Reviser.run(output, failed) -> Output` | `LlmReviser`：只帶不合格項與證據重寫，欄位沿用。輪數 `max_revisions` 0 到 2，預設 1 | `revise`，回到 `rule_check` |
| 實驗 | `ReferenceCheck.compare(result, output, expected)` | `FieldMatch`：欄位逐項比對參考答案，另可比判定 | 外層圖的 `experiment` |

單子原本寫的 `Summarizer.run(group, prompt, examples)`、`Extractor.run(text, schema)` 多了一個參數：摘要要拿到這一組遮蔽後的項目，抽取要拿到原文才驗得了引文。

### 資料模型

| 實體 | 欄位 |
|---|---|
| `Collection` | id、kind（業務類型字串）、meta；載入時另帶 items、attachments、missing |
| `Item` | id、collection_id、parent_id、seq、time、text、fields、hash（由內容算出，不含 id） |
| `Attachment` | id、item_id、kind、text、elements。預設不送模型，要送就由 Loader 併進項目文字，這樣才會經過遮蔽 |
| `Group` | id、parent_id、item_ids、label |
| `Output` | level（group／combine／final）、text、fields、evidence（每個值附 item_id 與引文）、round |
| `CheckResult` | check_id、passed、blocking（阻擋或只警告）、reason、evidence、score |
| `Review` | round、output_id、results、verdict（pass／revise／high_risk／fail）、score |
| `Result` | 一個集合的結果：verdict、選用的 output_id、每輪 reviews、missing、error、skipped（遮蔽時略過的件：`Skipped(item_id, reason)`，不含原文） |

冪等鍵是 `(collection hash, step, step_version)`。摘要、合併、抽取在內容與設定都沒變時沿用上次的產出。step_version 由這幾樣組成：`DocflowConfig.step_versions`、實作類別名、實作的 `settings()`（預設實作帶模型名稱、提示詞指紋與參數），以及這一步實際的輸入（遮蔽後的文字、範例內容、各組摘要、抽取用的原文）。產出 id 後面接鍵的指紋，設定來回切換（例如評估模式與正式模式）時各用各的產出。自己寫的實作要把會影響產出的參數放進 `settings()`，否則改了參數會沿用舊產出；不方便的話改 `step_versions`。抽取回應解析不了的那次不記冪等鍵。審稿每次都重跑。`CombineContext` 與合併產出的 `fields` 只在實作宣告了對應參數時才傳，傳了就進冪等鍵。

關卡（`gates_after_*`）、`select_review`、`finalize` 不進冪等鍵：它們都在有冪等鍵的步驟之後，每次重跑都重新執行，不會沿用舊結果；它們也不改摘要、合併、抽取的輸入，所以那幾步的舊產出仍然有效。

## 路由設定點

`DocflowConfig` 的這幾個欄位改圖的走向。預設值等於沒設，沒設的設定點不在圖上加節點，圖跟沒有這些設定時完全相同（`dev-graphdoc --check` 對同一份設定穩定）。

| 設定點 | 預設 | 有設時 | 圖上 |
|---|---|---|---|
| `redact_retries: int` | 0 | 遮蔽某一件丟例外時再試幾次，用完才整個集合 fail | 不加節點 |
| `on_empty_item: "fail" \| "skip"` | `"fail"` | `"skip"`：回空字串的那一件略過，id 與原因記進 `Result.skipped`，其他件照跑。略過的件不進分組、摘要、抽取、評審，也不交給選範例與 `empty_output`。標失敗時已略過的紀錄照樣寫 | 不加節點 |
| `empty_output`（收 `Collection`、回 `Output` 的函式） | None：沒有任何組就 fail | 沒有任何組（含全部被略過）時呼叫它，不呼叫模型，判定 PASS。收到的集合只帶遮蔽後的項目、不帶附件 | `empty`（`docflow.empty`） |
| `gates_after_combine: tuple[RuleCheck, ...]` | `()` | 合併產出先過這些檢查，任一阻擋項不過就 fail，不抽取、不評審。原因寫檢查 id 與理由 | `gate`（`docflow.gate`） |
| `gates_after_revise: tuple[RuleCheck, ...]` | `()` | 改寫產出先過這些檢查，不過就 fail，不再進規則檢查與評審 | 同一個 `gate` 節點 |
| `select_review`（收 `Review` 序列、回其中一筆的函式） | None：通過的版本裡挑，否則全部裡挑 `(score, round)` 最大 | 產出節點用它挑版本；回傳的不是傳入的其中一筆就 raise | 不加節點 |
| `finalize: Finalizer` | None | 挑定版本後 `Finalizer.run(output, review)` 再處理一次，結果經 `gates_after_finalize`，不過就 fail | `finalize`（`docflow.finalize`） |
| `gates_after_finalize: tuple[RuleCheck, ...]` | `()` | 見上；有設就要給 `finalize` | 在 `finalize` 節點裡 |

關卡的結果寫進 `DocStore.checks`：合併後的在第 0 輪、改寫後的在改寫那一輪（全過時也會出現在那一輪的審稿紀錄裡），`finalize` 後的在 `graph.FINALIZE_ROUND`。

四個設定點全設的圖（`tests/graph/docflow_inner_routed.md`）：

<!-- graphdoc:docflow_inner_routed -->
```mermaid
flowchart TB
    n0(["開始"])
    n1["docflow.load 載入"]
    n2["docflow.redact 遮蔽"]
    n3["docflow.group 分組"]
    n4["docflow.select_examples 選範例"]
    n5["docflow.empty 空集合產出"]
    n6["docflow.summarize 摘要"]
    n7["docflow.combine 合併"]
    n8["docflow.gate 關卡"]
    n9["docflow.extract 抽取"]
    n10["docflow.rule_check 規則檢查"]
    n11["docflow.judge 模型評審"]
    n12["docflow.aggregate 彙總"]
    n13["docflow.revise 改寫"]
    n14["docflow.finalize 定稿處理"]
    n15["docflow.output 產出"]
    n16["docflow.fail 標失敗"]
    n17(["結束"])
    n0 --> n1
    n1 --> n2
    n3 --> n4
    n5 --> n17
    n6 --> n7
    n7 --> n8
    n9 --> n10
    n10 --> n11
    n11 --> n12
    n13 --> n8
    n15 --> n17
    n16 --> n17
    d0{"遮蔽成功了嗎"}
    n2 --> d0
    d0 -->|"遮蔽完成"| n3
    d0 -->|"遮蔽失敗"| n16
    d1{"有幾組"}
    n4 --> d1
    d1 -->|"每組平行摘要"| n6
    d1 -->|"沒有任何組（含全部被略過）"| n5
    d1 -->|"範例遮蔽失敗"| n16
    d2{"關卡過了嗎"}
    n8 --> d2
    d2 -->|"合併後關卡全過"| n9
    d2 -->|"改寫後關卡全過"| n10
    d2 -->|"關卡有阻擋項不過"| n16
    d3{"判定是什麼"}
    n12 --> d3
    d3 -->|"阻擋項不過、還有改寫輪數"| n13
    d3 -->|"通過或高風險"| n14
    d3 -->|"產出本身失敗"| n16
    d4{"處理後過關卡了嗎"}
    n14 --> d4
    d4 -->|"處理後關卡全過"| n15
    d4 -->|"處理後關卡有阻擋項不過"| n16
```
<!-- /graphdoc:docflow_inner_routed -->

## 最小用法

```python
from dev.docflow import (
    DocflowConfig, FieldSpec, InMemoryDocStore, LlmExtractor, LlmReviser, LlmSummarizer,
    RubricItem, StepJudge, TreeCombiner, build_inner_graph,
)

config = DocflowConfig(
    loader=MyLoader(),              # 項目的：source → Collection
    redactor=MyRedactor(),          # 項目的：遮蔽規則
    summarizer=LlmSummarizer(model),
    combiner=TreeCombiner(model),
    extractor=LlmExtractor(model),
    schema=(FieldSpec("topic", "討論主題"),),
    judge=StepJudge(judge_model, mode="score", threshold=0.7),
    rubric=(RubricItem("grounded", "每句都有原文依據"),),
    reviser=LlmReviser(model),
    max_revisions=1,
)
store = InMemoryDocStore()           # 正式環境換成項目照 DocStore 寫的實作
graph = build_inner_graph(config, store, checkpointer=checkpointer)
await graph.ainvoke({"source": "batch-17"}, {"configurable": {"thread_id": "docflow:batch-17"}})
result = await store.result("batch-17")    # verdict、選用版本、每輪審稿
```

背景執行：一個集合是一件工作，經 `dev.contracts.submit.TaskSubmitter` 派出。

```python
from dev.docflow import TASK_NAME, collection_task, submit_collection

handlers = {TASK_NAME: collection_task(graph)}   # 執行端：Celery worker，或沒有事件迴圈的執行緒（內部用 asyncio.run）
submit_collection(submitter, "batch-17")         # 派工端，預設 queue="batch"
```

實驗：資料集用 `dev.eval` 的案例檔（`cases.v{n}.json`，給目錄就挑版本號最大的那份），每筆案例：

```json
{"id": "c1", "input": {"source": "batch-17", "collection_id": "batch-17"},
 "expected_output": {"verdict": "pass", "fields": {"topic": "..."}}, "metadata": {"title": "..."}}
```

```python
graph = build_experiment_graph(config, store, report_dir=Path("evals/results"))
state = await graph.ainvoke({"dataset_path": "evals/docflow"})
# state["run_tag"]、state["total"]、state["passed"]；報告寫成 <run_tag>.json
```

## 內層圖：處理一個集合

<!-- graphdoc:docflow_inner -->
```mermaid
flowchart TB
    n0(["開始"])
    n1["docflow.load 載入"]
    n2["docflow.redact 遮蔽"]
    n3["docflow.group 分組"]
    n4["docflow.select_examples 選範例"]
    n5["docflow.summarize 摘要"]
    n6["docflow.combine 合併"]
    n7["docflow.extract 抽取"]
    n8["docflow.rule_check 規則檢查"]
    n9["docflow.judge 模型評審"]
    n10["docflow.aggregate 彙總"]
    n11["docflow.revise 改寫"]
    n12["docflow.output 產出"]
    n13["docflow.fail 標失敗"]
    n14(["結束"])
    n0 --> n1
    n1 --> n2
    n3 --> n4
    n5 --> n6
    n6 --> n7
    n7 --> n8
    n8 --> n9
    n9 --> n10
    n11 --> n8
    n12 --> n14
    n13 --> n14
    d0{"遮蔽成功了嗎"}
    n2 --> d0
    d0 -->|"遮蔽完成"| n3
    d0 -->|"遮蔽失敗"| n13
    d1{"有幾組"}
    n4 --> d1
    d1 -->|"每組平行摘要"| n5
    d1 -->|"沒有任何項目，或範例遮蔽失敗"| n13
    d2{"判定是什麼"}
    n10 --> d2
    d2 -->|"阻擋項不過、還有改寫輪數"| n11
    d2 -->|"通過或高風險"| n12
    d2 -->|"產出本身失敗"| n13
```
<!-- /graphdoc:docflow_inner -->

- 每個非邊界節點的 `NodeSpec.semantic_tag` 是 `docflow.<部分>`（`describe(graph)` 讀得到），`kind` 用固定的 `NodeKind`：會呼叫模型的五個部分是 LLM，其他是 COMPUTE。產出與標失敗兩個收尾節點標 `docflow.output`、`docflow.fail`
- 節點用 `node_io` 宣告讀寫的 state key
- state 只放 id、hash 與短的值。項目全文、遮蔽後全文、各層產出、檢查結果、審稿紀錄都在 `DocStore`，節點要用時自己讀。每個節點回傳前檢查 state 字串，超過 `max_state_chars`（預設 512）就 raise；輸入的 `source` 也照同一個上限檢查
- 遮蔽有三道：建圖時沒有 `redactor` 就 raise；項目或範例遮蔽失敗走標失敗，後面呼叫模型的節點都不會跑；`DocStore.redacted()` 找不到遮蔽後的版本就 raise，不退回原文
- 改寫回到規則檢查，不回摘要。彙總的實作就算判 revise，輪數用完時路由一律改判 high_risk
- 產出節點選分數最好的一版：有通過的就從通過的版本裡挑，沒有就從全部版本挑

## 外層圖：實驗

<!-- graphdoc:docflow_experiment -->
```mermaid
flowchart TB
    n0(["開始"])
    n1["docflow.dataset 讀資料集"]
    subgraph n2["docflow.run 跑內層圖"]
        n3(["開始"])
        n4["docflow.load 載入"]
        n5["docflow.redact 遮蔽"]
        n6["docflow.group 分組"]
        n7["docflow.select_examples 選範例"]
        n8["docflow.summarize 摘要"]
        n9["docflow.combine 合併"]
        n10["docflow.extract 抽取"]
        n11["docflow.rule_check 規則檢查"]
        n12["docflow.judge 模型評審"]
        n13["docflow.aggregate 彙總"]
        n14["docflow.revise 改寫"]
        n15["docflow.output 產出"]
        n16["docflow.fail 標失敗"]
        n17(["結束"])
        n3 --> n4
        n4 --> n5
        n6 --> n7
        n8 --> n9
        n9 --> n10
        n10 --> n11
        n11 --> n12
        n12 --> n13
        n14 --> n11
        n15 --> n17
        n16 --> n17
        d0{"遮蔽成功了嗎"}
        n5 --> d0
        d0 -->|"遮蔽完成"| n6
        d0 -->|"遮蔽失敗"| n16
        d1{"有幾組"}
        n7 --> d1
        d1 -->|"每組平行摘要"| n8
        d1 -->|"沒有任何項目，或範例遮蔽失敗"| n16
        d2{"判定是什麼"}
        n13 --> d2
        d2 -->|"阻擋項不過、還有改寫輪數"| n14
        d2 -->|"通過或高風險"| n15
        d2 -->|"產出本身失敗"| n16
    end
    n18["docflow.experiment 對照參考答案"]
    n19["docflow.report 彙整報告"]
    n20(["結束"])
    n0 --> n1
    n2 --> n18
    n18 --> n19
    n19 --> n20
    d3{"有幾筆案例"}
    n1 --> d3
    d3 -->|"每筆案例平行跑內層圖"| n2
    d3 -->|"資料集是空的"| n18
```
<!-- /graphdoc:docflow_experiment -->

外層一律用評估模式建內層圖，選範例時排除本集合。排除靠 `Example.collection_id` 跟 Loader 回的集合 id 相同；範例池的 id 寫法要跟 Loader 一致，不然排不掉。內層圖當子圖用，每筆案例一個 `Send`。報告的形狀照 `dev.eval`（`run_at`、`cases_version`、`summary`、`results`），檔名用 `dev.eval.run_tag.build_run_tag`。

## 重產圖

```sh
PYTHONPATH=docflow/tests uv run python -m docflow_docs
```

先由 `labels_toml(graph)` 產標籤檔（節點的中文名加 `docflow.<部分>`），再跑 graphdoc 產文件，最後把流程圖貼進本檔上面兩段。文件在 `tests/graph/`，測試跑 graphdoc `--check`，並核對標籤檔、本檔的圖跟程式一致。

facts 記了用到的 kit 子套件的內容雜湊，改了 `contracts`、`docflow`、`eval`、`prompts` 任何一個也要重產。

## 實測：拆成 12 個節點的代價

`python -m dev.docflow.bench_nodes`。同一個 1200 件的假集合，模型換成每次固定延遲 20 ms 的假模型，checkpointer 用 Postgres 17，每組跑 3 次取中位數：

<!-- bench -->
| 組 | 圖上節點 | 總時間（秒） | checkpoint 寫入（KB） | checkpoint 次數 | 模型呼叫 |
|---|---|---|---|---|---|
| 3 節點（部分併在函式裡） | 3 | 0.45 | 103 | 5 | 70 |
| 12 節點（build_inner_graph） | 13 | 0.47 | 64 | 13 | 70 |
| 12 節點、全文進 state | 11 | 0.61 | 33,662 | 13 | 70 |
<!-- /bench -->

- 拆成 12 個節點，總時間比 3 個節點多約 4%（0.02 秒）：checkpoint 次數多了，每次寫的都只是 id。模型延遲一拉長，這個差距就被蓋過
- 3 節點那組寫得比較多，因為它把每組的項目 id 清單整包放在 state；12 節點只放組 id 與產出 id
- 全文放進 state，checkpoint 寫入是 500 倍以上，時間多約 35%。測試 `test_docflow_bench.py` 用小集合重跑一次，對照組不比正式的圖大十倍以上就紅
- 3 節點與全文對照組沒有 `Send`，每組摘要在一個節點裡用 `asyncio.gather` 平行跑；「圖上節點」數的是 LangGraph 圖上的節點，12 節點那組含產出與標失敗兩個收尾節點

沒有 Postgres 時用 `--sqlite <檔>`（或不給，用記憶體裡的 sqlite），報告第一行會寫是哪一種。

## 範例業務

`tests/docflow_fixtures.py` 是虛構的「會議紀錄」集合與依提示詞名稱回答的假模型，全流程與各項測試都跑在它上面，沒有任何真實資料。
