---
type: ticket
status: dispatched
session: backend-ak-docflow-routing
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-18T11:58:29
---
# dev.docflow：建構器寫死的四處路由改成設定點

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`docflow/`（`graph.py`、`config.py`、`parts.py`、`defaults.py`、README 與測試）。不改其他子套件
契約：不適用（kit 內的程式庫，公開介面寫在子套件 README）
對應：賦能（使用者看不到：讓業務真的只寫設定，不必自己組圖）
風險：中（改既有公開介面的行為；預設值必須維持現在的行為）
authorized: 「先派 agent-kit 單修 docflow 的四個缺口」（2026-12-18，使用者對協調 mini-16 (3)）

## 追加（協調 2026-12-18）

同一張單做，各自補驗收測試：

A. 抽取拿得到合併產出的欄位：現在 extract 只把 combined.text 給 Extractor.run，存檔時 fields 換成 got.fields，Combiner 的 Output.fields 會丟。改成 Extractor 收到合併產出的 Output（或至少 fields），預設實作行為不變。測試：Combiner 給的 fields 在抽取時拿得到
B. 選範例不得拿到原文：ExampleSelector.select 收到的 collection 目前帶未遮蔽 items，實作若拿它算向量就送出原文。改成只給遮蔽後的項目（store.redacted）。這是個資問題，不是選項。測試：選範例替身收到的文字不含埋入的原文字串
C. 標失敗時也寫 Result.skipped（遮蔽先略過 Y、後來 X 重試用完整卷 fail，略過紀錄要在）
D. gates 依位置分三組：gates_after_combine、gates_after_revise、gates_after_finalize，預設都空
E. Combiner 拿得到載入件數（略過的不扣）與每組的 label，用於「件數超過門檻且兩類以上才先同類整合」這類規則；做成 run 的選用參數或 context 物件，不破壞既有實作

不做：從中間節點起跑（業務自己用 checkpointer 包）；實驗外層對參考稿跑審稿（業務自己做）。驗收 1「既有測試不改一行全綠」照舊。

## 一句話

第一個用 docflow 的業務發現 `build_inner_graph` 有四處路由寫死，只好在自己的程式裡重組整張圖。這張單把四處改成 `DocflowConfig` 的設定點，**預設值等於現在的行為**，既有測試不改就要綠。

## 四個缺口與要的設定點

| # | 現在（`graph.py`） | 業務要的 | 設定點 |
|---|---|---|---|
| 1 | `redact`：任何一件丟例外或回空字串，整個集合 fail | 每件可重試幾次；某一件回空字串時略過那一件、記下略過的 id 與原因，其他件照跑；重試用完才整個集合 fail | `redact_retries: int = 0`（每件重試次數）、`on_empty_item: Literal["fail", "skip"] = "fail"`。略過的件寫進 `Result.skipped`（新欄位，id 與原因，不含原文）。全部件都被略過時走第 2 項 |
| 2 | `fan_out`：沒有任何組就 fail | 空集合（含全部被略過）產出一份固定內容，不呼叫任何模型，判定可設 | `empty_output`（收 `Collection`、回 `Output` 的函式），預設 None；有給就走新的 `empty` 收尾節點寫出它（判定 PASS，`Result.skipped` 照留），沒給維持 fail |
| 3 | `combine → extract → rule_check → judge` 固定；`revise` 一律回 `rule_check` | 合併與改寫產出後先過「關卡」檢查（例：長度上限），不過就直接 fail，不進抽取與評審、評審 0 次 | `gates: tuple[RuleCheck, ...] = ()`；新的 `gate` 節點接在 `combine` 與 `revise` 之後，任一阻擋項不過就 fail（原因寫檢查 id 與理由），全過才往下。合併的「重寫幾次」仍是 Combiner 實作自己的事 |
| 4 | `output`：只在 PASS 的版本裡挑，否則全部裡挑 `(score, round)` 最大；產出原樣寫出 | 挑版本的規則可換（例：先比通過項數、再比模型分、同分取較晚的一輪）；選定後可再處理一次（例：強制換掉個資），處理後再過一次關卡，不過就 fail | `select_review`（收 `Review` 序列、回其中一個的函式），預設 None（沒給用現在的規則）；`finalize: Finalizer`，預設 None，`Finalizer.run(output, review) -> Output`，結果經第 3 項的 `gates`，不過走 fail |

## 圖上要看得出來

- 新增的節點用 `FRAMEWORK_TAGS`：`docflow.gate`、`docflow.empty`、`docflow.finalize`；沒設定時節點照樣在圖上但直接通過，或不加進圖，二擇一並在 README 寫明（要讓 `dev-graphdoc --check` 對同一份設定穩定）
- 每條新的條件邊用 `route_labels` 寫中文標籤
- 模組 docstring 的流程圖更新

## 最容易漏的地方

- 預設值改了行為：既有測試會照樣綠的情況是測試沒覆蓋到。每個設定點都要有一條「沒設定時行為與 v0.26.0 相同」的測試
- 略過的件仍被後面節點讀到：`group` 讀 `store.items` 還是遮蔽後清單，要確定略過的件不進任何後續節點，也不進模型。測試：略過的件 id 不出現在任何模型替身的輸入
- 略過紀錄或失敗原因帶了原文：只記 id、類別名與原因
- 關卡不過卻還是呼叫了評審：測試數評審替身呼叫 0 次
- `finalize` 之後沒再過關卡：強制處理後超長仍被產出。測試：finalize 把產出變長到超過上限，結果是 fail
- 冪等鍵：`gates`、`finalize`、`select_review` 改了，舊結果不該被沿用；若不進冪等鍵，README 寫明理由

## 不要做

- 不加任何業務名詞或中文業務規則（長度上限、六類、個資詞表都由業務的設定給）
- 不改 `dev.contracts`、`dev.eval` 的公開介面
- 發現非破壞性改法做不到，停下來回報

實際路徑：業務的組裝根給 `DocflowConfig`（含新設定點）→ `build_inner_graph` → 遮蔽（重試、略過）→ 分組或空集合收尾 → 摘要 → 合併 → 關卡 → 抽取 → 規則檢查 → 評審 → 彙總 →（改寫 → 關卡 → 規則檢查）→ 產出（挑版本 → finalize → 關卡）或標失敗
寫入端：`Result.skipped` 由 `redact` 記、收尾節點寫；關卡結果寫進 `store.checks`；finalize 的產出由產出節點寫
驗收分派：執行者自驗
手冊：不適用（理由：kit 程式庫，README 即說明）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 既有 docflow 測試不改一行全綠；每個設定點有一條「沒設定時與 v0.26.0 相同」的測試
2. 四個設定點各有正反測試：①重試 2 次後成功、某件回空被略過其他照跑、全部被略過走空集合；②`empty_output` 有給時模型呼叫 0 次、判定 PASS；③合併後關卡不過 → fail、評審 0 次；改寫後關卡不過 → fail；④自訂 `select_review` 被採用；`finalize` 後超過關卡 → fail
3. 最容易漏的地方每一條有測試；把對應的修正拿掉那條會紅（逐條試過記在進度）
4. `dev-graphdoc` 對設了全部設定點的圖產文件，新節點與條件邊標籤可見，`--check` 綠
5. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠

diff 審查：中風險，宣稱完成前派審查子代理看 diff，載 `python-expert`
收尾：照 agent-kit 收尾規則，併 main 並 push；打 tag 由協調決定。
技術 skill：`python-expert`

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 11:58 session-window：派出 backend-ak-docflow-routing
