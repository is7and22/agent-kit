"""意圖分類器：LLM 版與 embedding 版，介面可替換。

實作：
    LLMIntentClassifier       — LLM zero-shot 分類，也適合當 cascade 的後備
    EmbeddingIntentClassifier — embedding kNN 分類，適合當主分類器

**分工**：兩個 class 都只回答「這句話最像哪個 intent、分數多少」，不懂表單、不知道
`active_flow`、不自己決定要不要升級呼叫另一個分類器。cascade（embedding 模糊時
升級 LLM）與表單內的離開判斷都是 `IntentRouter`（有狀態的 policy）的事。把後備
邏輯藏進分類器，會讓表單內的每一句填答都誤觸 LLM：只有 policy 看得到「現在是不是
在表單裡」。

使用方式：
    classifier = LLMIntentClassifier.from_intents_file(INTENTS_PATH, llm=classifier_llm)
    result = await classifier.classify("幫我查一下上週的紀錄")
    # IntentResult(name="query_records", confidence=0.95, scores=None)

    classifier = EmbeddingIntentClassifier.from_intents_file(INTENTS_PATH, embeddings=embedding_model)
    result = await classifier.classify("幫我查一下上週的紀錄")
    # IntentResult(name="query_records", confidence=0.91, scores={"create_record": 0.42, "query_records": 0.91, ...})
"""
from __future__ import annotations

import hashlib
import json
import queue
import threading
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Protocol

from langchain_core.messages import HumanMessage
from loguru import logger

from dev.contracts.external_call import ExternalDataFlow
from dev.contracts.llm import extract_text
from dev.prompts import RenderedPrompt, load_prompt

#: 隨套件發行的提示詞目錄。用套件資源載入：從 wheel 安裝後也找得到
PROMPTS_DIR = files("dev.chat") / "prompts"
INTENT_CLASSIFIER_PROMPT = load_prompt("chat.intent_classifier", PROMPTS_DIR)

# 分類失敗（LLM 沒回出可解析的 JSON）時的 name。刻意不是任何一個真 intent：回一個
# 真名字會讓「分類失敗」在 log 與 state 裡偽裝成一次正常分類。confidence=0.0 必定
# 低於門檻，`IntentRouter.route` 一定轉去 default_flow。開頭的底線避免與 intents
# 設定檔裡的 intent name 撞名。
UNCLASSIFIED = "_unclassified"


class EmbeddingBuildError(RuntimeError):
    """`EmbeddingIntentClassifier` 建構時（embed 參考例句）逾時或底層 provider 拋例外。

    網路被丟包時 TCP connect 會一直卡住而不是被拒絕；embed 呼叫沒有逾時的話，
    整個 app 的啟動會永久卡住。

    組裝根應該捕捉這個型別並降級（例如改用 `LLMIntentClassifier` 當主分類器），
    而不是讓例外炸穿整個啟動流程。不管哪個 provider 都該有這層保護，本地模型
    一樣可能載入失敗。"""


@dataclass
class IntentResult:
    name: str        # 對應 DSL 中的 intent name（分類失敗時為 UNCLASSIFIED）
    confidence: float  # 0.0 ~ 1.0（該 classifier 對 `name` 這個答案的信心）
    # 全部 intent 的分數。embedding 分類器才有意義；LLM 分類器只知道自己選的那個
    # intent 的信心，留 None。policy 層算 top1-top2 margin 靠這個，所以 embedding
    # 分類器必須填滿，不能只填贏家。
    scores: dict[str, float] | None = field(default=None)


class IntentClassifier(Protocol):
    async def classify(self, message: str) -> IntentResult: ...


class LLMIntentClassifier:
    """LLM zero-shot 意圖分類器，適合用小而快的模型。

    可單獨當主分類器，也可當 `EmbeddingIntentClassifier` 模糊時的後備。誰呼叫它、
    什麼時候呼叫是 `IntentRouter` 的 policy。
    """

    def __init__(self, intents: list[dict], llm):
        """`llm` **必填**，由組裝根注入。刻意沒有「不傳就自己去拿」的預設值：留那條
        後門，就會有人用到。"""
        if llm is None:
            raise ValueError("llm 不可為 None —— 由組裝根注入")
        self._intents = intents
        # 不用 `llm.with_structured_output(schema)`：部分 OpenAI 相容 provider 在
        # thinking mode 下 `json_schema` 與 `function_calling` 兩種 method 都回 400，
        # 分類器每次都失敗、全部退化成 UNCLASSIFIED。手動 prompt 加 parse 對所有
        # provider 都成立。
        self._llm = llm
        self._system_prompt = self._build_system_prompt()

    def _build_system_prompt(self) -> RenderedPrompt:
        """固定的部分在 `prompts/chat.intent_classifier.prompt`，意圖清單是執行時代入的變數。
        指紋算在代入前的原檔上，換一份意圖清單不會換指紋。"""
        intent_lines = "\n".join(
            f"- {i['name']}: {i['description']}（例如：{', '.join(i['examples'][:3])}）"
            for i in self._intents
        )
        names = ", ".join(i["name"] for i in self._intents)
        return INTENT_CLASSIFIER_PROMPT.render(intent_lines=intent_lines, names=names)

    async def classify(self, message: str) -> IntentResult:
        response = await self._system_prompt.traced(self._llm).ainvoke([
            self._system_prompt.message(),
            HumanMessage(content=message),
        ])
        # `response.content` 不保證是字串：有些 provider 回 content block 清單，
        # OpenAI 相容 API 回字串。`extract_text` 統一處理。
        text = extract_text(response.content).strip()
        # 模型偶爾會把 JSON 包在 ``` 圍欄裡（即使 system prompt 明講只回傳 JSON），
        # 所以先拆圍欄。
        if text.startswith("```"):
            text = text.split("```")[1] if text.count("```") >= 2 else text.lstrip("`")
            if text.startswith("json"):
                text = text[4:]
            text = text.strip()
        try:
            data = json.loads(text)
            return IntentResult(
                name=data.get("intent", UNCLASSIFIED),
                confidence=float(data.get("confidence", 0.5)),
            )
        except (json.JSONDecodeError, ValueError) as exc:
            # 涵蓋「LLM 沒照格式回話」：模型換版、prompt 漂移、confidence 給了非數字。
            # 靜默吞掉的話分類器實質失效也沒有訊號，所以帶上實際內容前 200 字。
            logger.warning(
                f"[IntentClassifier] 無法解析分類結果 → {UNCLASSIFIED} | {type(exc).__name__}: {exc} "
                f"| raw={text[:200]!r}"
            )
            return IntentResult(name=UNCLASSIFIED, confidence=0.0)

    @classmethod
    def from_intents_file(cls, config_path, llm) -> LLMIntentClassifier:
        """從 intents 設定檔建立分類器。路徑與 `llm` 都由呼叫端給，這個 class
        不知道任何領域的檔案位置。"""
        data = json.loads(Path(config_path).read_text(encoding="utf-8"))
        return cls(intents=data["intents"], llm=llm)


def _cosine(a: list[float], b: list[float]) -> float:
    # 維度不同代表參考向量與查詢向量不是同一個 embedding 模型產的。截斷照算會得到
    # 一個看起來正常、其實沒有意義的分數，所以直接丟例外。
    if len(a) != len(b):
        raise ValueError(
            f"向量維度不同（{len(a)} vs {len(b)}）——參考向量與查詢向量不是同一個 embedding 模型，"
            "請重建 intent 參考向量"
        )
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


# 對外資料流宣告（見 `dev.contracts.external_call`）放在 `EmbeddingIntentClassifier`
# 的**類別屬性**上，不是模組級：這個模組有兩個分類器，只有 embedding 那個每輪把
# 使用者訊息送去 embedding 供應商。模組級宣告會讓文件產生器把這條資料流算到所有
# 用了本模組的 agent 頭上；類別屬性讓宣告跟著實際被接上的物件走。


def intents_content_hash(intents: list[dict]) -> str:
    """參考向量的內容指紋——產生端與載入端共用同一支，兩邊算法不可能漂移。

    **口徑：只涵蓋 `(intent name, example)` 配對，排序後正規化。**

    為什麼不是整份 JSON 的 hash：intents 檔還有 `description`、`negation_markers`
    等欄位，它們不參與 embedding。把它們算進去，補一句說明文字就會讓啟動失敗，
    這種無謂的失敗很快會讓人想繞過整套機制。

    為什麼包含 intent name：向量的歸屬由它決定（`_reference` 是
    `(name, example, vec)`，`classify()` 依 name 分組取最高分）。改名等於改變
    分類結果，必須觸發重算。

    為什麼排序：向量檔存的是顯式三元組，配對不依賴位置，所以「只調換例句順序」
    在結果上完全等價，不該被判定為失效。
    """
    pairs = sorted(
        [it["name"], ex]
        for it in intents
        for ex in (it.get("examples") or [])
    )
    canonical = json.dumps(pairs, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PrecomputedVectorsError(RuntimeError):
    """預算向量檔與執行期環境不符。

    一律 fail fast，不靜默重算也不靜默沿用。

    靜默重算看似安全，但會讓「忘了在建置期產生向量」永遠不被發現；靜默沿用更糟：
    向量是特定 embedding 空間裡的座標，拿 A 供應商算的參考向量去跟 B 供應商算的
    使用者向量比 cosine，數值算得出來、不報錯，結果沒有意義。
    """


class EmbeddingIntentClassifier:
    """Embedding kNN 意圖分類器。

    機制：intents 設定檔裡每個 intent 的每句例句在建構時 embed 一次並快取；
    `classify(message)` 把訊息 embed 後跟全部參考例句算 cosine，每個 intent 取其
    例句裡分數最高的那句（nearest neighbor），彙整成 `scores` 回傳。**不在這裡
    決定「要不要信」，那是 policy 的事。**
    """

    # 對外資料流宣告（理由見上方註解）。供應商由組裝根注入，這裡不寫死名字。
    EXTERNAL_DATA_FLOWS = (
        ExternalDataFlow(
            provider="注入的 embedding 供應商",
            sends="每輪使用者訊息",
            why="意圖分類的 embedding（cosine kNN 主分類器，每回合呼叫一次）",
        ),
    )


    def __init__(self, intents: list[dict], embeddings, *, embed_timeout: float = 10.0):
        """`embeddings` **必填**，由組裝根注入：任何實作同步
        `embed_query(text) -> list[float]` 的物件，介面不寫死型別。

        建構時就把全部參考例句 embed 完（同步阻塞，但只發生一次，在組裝根跑）。

        `embed_timeout`：每次 `embed_query` 的逾時秒數。逾時或底層拋例外都轉成
        `EmbeddingBuildError`，不讓呼叫端的啟動流程卡死。用
        `threading.Thread(daemon=True)`：`signal.alarm` 只在主執行緒有效，會跟
        事件迴圈的訊號處理衝突；`ThreadPoolExecutor` 的 worker 不是 daemon，逾時後
        卡住的背景執行緒會讓整個行程退不出。

        已知取捨：逾時後背景執行緒仍卡在那個呼叫上，Python 沒有安全終止執行緒的
        手段，所以會洩漏一條執行緒直到行程結束。建構在第一次逾時就中止，只會洩漏
        一條，而失敗本身代表該走降級路徑，代價可接受。
        """
        if embeddings is None:
            raise ValueError("embeddings 不可為 None —— 由組裝根注入")
        if not intents:
            raise ValueError("intents 不可為空——沒有參考例句就沒有東西可以比對")
        self._embeddings = embeddings
        self._intent_names = [i["name"] for i in intents]
        # reference: [(intent_name, example_text, vector), ...]
        self._reference: list[tuple[str, str, list[float]]] = []
        for it in intents:
            examples = it.get("examples") or []
            if not examples:
                raise ValueError(f"intent {it['name']!r} 沒有任何 examples——無法建立參考向量")
            for ex in examples:
                vec = self._embed_with_timeout(ex, embed_timeout)
                self._reference.append((it["name"], ex, vec))
        logger.info(
            f"[EmbeddingIntentClassifier] built | intents={len(intents)} "
            f"| reference_examples={len(self._reference)}"
        )

    def _embed_with_timeout(self, text: str, timeout: float) -> list[float]:
        """`self._embeddings.embed_query(text)` 加逾時，見 `__init__` docstring：
        用 daemon 執行緒，逾時後行程仍能正常結束。"""
        outcome: queue.Queue = queue.Queue(maxsize=1)

        def _run() -> None:
            try:
                outcome.put(("ok", self._embeddings.embed_query(text)))
            except Exception as exc:  # noqa: BLE001 — 底層 provider 例外一律轉譯
                outcome.put(("error", exc))

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            raise EmbeddingBuildError(
                f"embed_query 逾時（{timeout}s）| provider={type(self._embeddings).__name__} "
                f"| example={text[:50]!r}"
            )
        kind, payload = outcome.get_nowait()
        if kind == "error":
            raise EmbeddingBuildError(
                f"embed_query 失敗 | provider={type(self._embeddings).__name__} "
                f"| example={text[:50]!r} | {type(payload).__name__}: {payload}"
            ) from payload
        return payload

    async def classify(self, message: str) -> IntentResult:
        # embed_query 是同步 API，用 to_thread 避免卡住事件迴圈。
        import asyncio
        vec = await asyncio.to_thread(self._embeddings.embed_query, message)

        # 每個 intent 取「它所有例句裡分數最高的那句」而不是平均：例句本來就涵蓋
        # 不同講法，像其中一種就該算數，平均會被不像的例句拉低。
        best_per_intent: dict[str, float] = {name: -1.0 for name in self._intent_names}
        for intent_name, _example, ref_vec in self._reference:
            score = _cosine(vec, ref_vec)
            if score > best_per_intent[intent_name]:
                best_per_intent[intent_name] = score

        top_name = max(best_per_intent, key=lambda name: best_per_intent[name])
        top_score = best_per_intent[top_name]
        return IntentResult(name=top_name, confidence=top_score, scores=dict(best_per_intent))

    @classmethod
    def from_intents_file(
        cls, config_path, embeddings, *, embed_timeout: float = 10.0
    ) -> EmbeddingIntentClassifier:
        """從 intents 設定檔建立分類器，簽名慣例同 `LLMIntentClassifier.from_intents_file`。

        這條路徑會在建構時對每個例句各打一次 embedding API。正式環境建議用
        `from_precomputed()`；本路徑適合評估時注入假 embedding，或產生向量檔本身。
        """
        data = json.loads(Path(config_path).read_text(encoding="utf-8"))
        return cls(intents=data["intents"], embeddings=embeddings, embed_timeout=embed_timeout)

    @classmethod
    def from_precomputed(
        cls,
        vectors_path,
        intents_path,
        embeddings,
        *,
        provider: str,
        model: str,
    ) -> EmbeddingIntentClassifier:
        """載入建置期算好的參考向量，啟動路徑上不打任何 embedding API。

        `embeddings` 仍然必填：`classify()` 對使用者輸入的那一次呼叫沒辦法預先算。
        這裡省掉的只有參考例句那 N 次。

        `provider`／`model` 由組裝根傳入，這個 class 不讀設定。

        任何一項對不上一律 raise `PrecomputedVectorsError`，理由見該例外的 docstring。
        """
        vpath = Path(vectors_path)
        if not vpath.exists():
            raise PrecomputedVectorsError(
                f"找不到預算參考向量檔：{vpath}\n"
                f"這是建置期產物，請先以 {intents_path} 產生參考向量檔。\n"
                f"（不會退回執行期即時計算：那樣會讓「忘了在建置期產生」永遠不被發現）"
            )

        payload = json.loads(vpath.read_text(encoding="utf-8"))
        meta = payload.get("meta") or {}
        intents = json.loads(Path(intents_path).read_text(encoding="utf-8"))["intents"]
        expected_hash = intents_content_hash(intents)

        mismatches = []
        if meta.get("provider") != provider:
            mismatches.append(f"provider：向量檔為 {meta.get('provider')!r}，執行期為 {provider!r}")
        if meta.get("model") != model:
            mismatches.append(f"模型 id：向量檔為 {meta.get('model')!r}，執行期為 {model!r}")
        if meta.get("intents_hash") != expected_hash:
            mismatches.append(
                f"intents 內容：向量檔為 {meta.get('intents_hash')!r}，"
                f"目前的 {intents_path} 算出 {expected_hash!r}"
            )
        if mismatches:
            raise PrecomputedVectorsError(
                "預算參考向量與執行期環境不符，拒絕啟動：\n  - "
                + "\n  - ".join(mismatches)
                + "\n請重新執行產生步驟後再啟動。"
                  "\n（provider 不符時特別危險：向量是特定 embedding 空間的座標，"
                  "混用不會報錯但分類結果沒有意義）"
            )

        obj = cls.__new__(cls)
        obj._embeddings = embeddings
        obj._intent_names = [it["name"] for it in intents]
        obj._reference = [
            (r["intent"], r["example"], r["vector"]) for r in payload["reference"]
        ]
        # 不需要 embed_timeout：它只用在建構時的例句迴圈，這條路徑不跑那個迴圈。
        logger.info(
            f"[EmbeddingIntentClassifier] loaded precomputed | provider={provider} "
            f"| model={model} | intents={len(obj._intent_names)} "
            f"| reference_examples={len(obj._reference)} | 啟動未呼叫 embedding API"
        )
        return obj
