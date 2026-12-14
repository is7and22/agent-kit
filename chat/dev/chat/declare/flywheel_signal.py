"""`@flywheel_signal`：節點宣告「我會送出哪幾種系統訊號」。

系統訊號是程式判斷「這一輪可疑」時留下的記號（例：工具回了空結果、模型的信心低），
跟使用者的倒讚一起進待確認佇列，讓人挑出來轉成評估案例。種類固定是 `system`，子類由
項目在節點上宣告：

    @flywheel_signal("empty_result")
    async def search(state):
        rows = await run_query(...)
        if not rows:
            emit_flywheel_signal("empty_result", note="查無資料")
        ...

## 驗證：宣告了卻沒送出

`check_flywheel_signals(graph)` 讀每個帶宣告的節點的原始碼（AST），確認每個宣告的子類
在節點本體裡都有 `emit_flywheel_signal("<子類>")` 呼叫，也沒有送出未宣告的子類。

選 AST 不選執行時檢查：系統訊號本來就是有條件才送，某一輪沒送出是正常的。執行時只看得
到「這一輪沒送」，分不出「這次條件沒成立」與「根本沒接上」；後者正是要抓的。AST 看的是
程式有沒有那條路。代價是送出呼叫要寫在節點本體、子類用字串字面值；包進 helper 或用變數
傳子類，驗證會紅，要改成直接寫。

AST 驗證抓不到的情況（會是假綠）：

- 送出呼叫寫在不會執行的分支（`if False:`）或從沒被呼叫的巢狀函式裡，也算有送出
- 節點包成 `functools.partial`、`RunnableLambda`，或包它的裝飾器沒用 `functools.wraps`，
  取不到原始函式上的宣告，這個節點整個不檢查

## 送出的訊號怎麼寫進紀錄

`emit_flywheel_signal` 只把訊號放進這一輪的暫存（`contextvars`），不碰資料庫。
`dev.chat.record.record_turns` 在這一輪結束、回答寫入之後，把暫存的訊號連到那筆回答
寫進去。沒有接 `record_turns` 的 agent 呼叫它不會出錯，訊號直接丟掉（記 debug log）。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from loguru import logger

if TYPE_CHECKING:
    from langgraph.pregel import Pregel

from dev.chat.declare._node_markers import _subgraph_of, node_callable

_MARKER = "__flywheel_signals__"
_EMIT_NAME = "emit_flywheel_signal"
_SUBTYPE = re.compile(r"[a-z][a-z0-9_]*")
_NOTE_MAX_LEN = 500

F = TypeVar("F", bound=Callable[..., Any])


@dataclass(frozen=True)
class PendingSignal:
    """這一輪節點送出、還沒寫進紀錄的系統訊號。"""

    subtype: str
    note: str | None
    node: str


_PENDING: ContextVar[list[PendingSignal] | None] = ContextVar("dev_chat_flywheel_signals", default=None)


def flywheel_signal(*subtypes: str) -> Callable[[F], F]:
    """宣告：這個節點可能送出這幾種系統訊號子類。不改被裝飾函式的行為，只掛屬性。"""
    if not subtypes:
        raise ValueError("@flywheel_signal 至少要宣告一個子類")
    for subtype in subtypes:
        if not isinstance(subtype, str) or not _SUBTYPE.fullmatch(subtype):
            raise ValueError(f"系統訊號子類只收 [a-z][a-z0-9_]*：{subtype!r}")

    def mark(fn: F) -> F:
        setattr(fn, _MARKER, frozenset(subtypes))
        return fn

    return mark


def declared_signals(fn: Callable[..., Any]) -> frozenset[str]:
    """這個函式宣告的子類；沒宣告回空集合。"""
    value = getattr(fn, _MARKER, None)
    return value if isinstance(value, frozenset) else frozenset()


def emit_flywheel_signal(subtype: str, note: str | None = None) -> None:
    """在節點裡送出一個系統訊號。要寫在帶 `@flywheel_signal` 宣告的節點本體裡，子類用字串字面值。"""
    if not _SUBTYPE.fullmatch(subtype):
        raise ValueError(f"系統訊號子類只收 [a-z][a-z0-9_]*：{subtype!r}")
    if note is not None and len(note) > _NOTE_MAX_LEN:
        raise ValueError(f"備註最多 {_NOTE_MAX_LEN} 字，收到 {len(note)} 字")
    pending = _PENDING.get()
    node = _current_node()
    if pending is None:
        logger.debug("[flywheel] 沒有接紀錄，系統訊號丟掉 | subtype={} | node={}", subtype, node)
        return
    pending.append(PendingSignal(subtype=subtype, note=note, node=node))


def _current_node() -> str:
    """送出訊號的節點名，當系統訊號的行為者。不在 LangGraph 節點裡執行時回 `unknown`。"""
    try:
        from langgraph.config import get_config

        metadata = get_config().get("metadata") or {}
    except RuntimeError:  # 不在 runnable context 裡
        return "unknown"
    return str(metadata.get("langgraph_node") or "unknown")


@contextmanager
def collect_pending_signals() -> Iterator[list[PendingSignal]]:
    """開一輪的訊號暫存。給 `dev.chat.record` 用；項目不必直接呼叫。

    暫存是可變的 list：LangGraph 的節點在複製出來的 context 裡跑，拿到的是同一個 list，
    所以節點 append 的東西這裡看得到。
    """
    bucket: list[PendingSignal] = []
    token = _PENDING.set(bucket)
    try:
        yield bucket
    finally:
        try:
            _PENDING.reset(token)
        except ValueError:  # 跨 context 收尾（async generator 被別的 task 關掉）時 reset 不了
            _PENDING.set(None)


# ── 驗證 ─────────────────────────────────────────────────────────────


def check_flywheel_signals(compiled_graph: Pregel) -> list[str]:
    """回傳宣告與送出對不上的問題清單；空清單代表都對得上。往下走進 subgraph。

    問題有四種：宣告了但節點本體沒有送出、送出了未宣告的子類、子類不是字串字面值、
    讀不到原始碼。
    """
    problems: list[str] = []
    for name, fn in _declared_nodes(compiled_graph):
        problems.extend(f"節點 {name!r}：{p}" for p in check_function(fn))
    return problems


def assert_flywheel_signals(compiled_graph: Pregel) -> None:
    """`check_flywheel_signals` 有問題就 raise。放在組裝根或測試裡。"""
    problems = check_flywheel_signals(compiled_graph)
    if problems:
        raise AssertionError("@flywheel_signal 宣告與送出對不上：\n" + "\n".join(problems))


def check_function(fn: Callable[..., Any]) -> list[str]:
    """單一函式的檢查，見 `check_flywheel_signals`。"""
    declared = declared_signals(fn)
    if not declared:
        return []
    try:
        source = textwrap.dedent(inspect.getsource(inspect.unwrap(fn)))
    except (OSError, TypeError) as e:
        return [f"讀不到原始碼，無法確認宣告的 {sorted(declared)} 有送出（{type(e).__name__}）"]
    emitted, problems = _emitted_in(ast.parse(source))
    for subtype in sorted(declared - emitted):
        problems.append(f"宣告了 {subtype!r}，但節點本體沒有 {_EMIT_NAME}({subtype!r})")
    for subtype in sorted(emitted - declared):
        problems.append(f"送出了未宣告的 {subtype!r}，要加進 @flywheel_signal")
    return problems


def _emitted_in(tree: ast.AST) -> tuple[set[str], list[str]]:
    emitted: set[str] = set()
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name != _EMIT_NAME:
            continue
        arg = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "subtype"), None)
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            emitted.add(arg.value)
        else:
            problems.append(f"第 {node.lineno} 行的 {_EMIT_NAME} 子類不是字串字面值，驗證讀不出來")
    return emitted, problems


def _declared_nodes(graph: Any) -> list[tuple[str, Callable[..., Any]]]:
    found: list[tuple[str, Callable[..., Any]]] = []
    visited: set[int] = set()

    def walk(g: Any) -> None:
        if g is None or id(g) in visited:
            return
        visited.add(id(g))
        for name, node in (getattr(g, "nodes", None) or {}).items():  # 動態取值：LangGraph 內部結構
            if name.startswith("__"):
                continue
            fn = node_callable(node)
            if fn is not None and declared_signals(fn):
                found.append((name, fn))
                continue
            walk(_subgraph_of(node))

    walk(graph)
    return found
