"""對話歷史唯讀讀取器。

守三件：**唯讀是結構保證**、中斷通道名沒有被 LangGraph 升級改掉、訊息的 id 是
checkpointer 的穩定 UUID 而不是新造的。
"""
import inspect

import pytest

from dev.chat.history import (
    INTERRUPT_CHANNEL,
    ThreadHistoryReader,
    _as_wire_messages,
    _pending_interrupt,
)


class _Msg:
    """最小的 LangChain 訊息替身：只有讀取器真的會讀的那三個屬性。"""

    def __init__(self, type_, content, id_=None):
        self.type = type_
        self.content = content
        self.id = id_


class _FakeCheckpointer:
    """只實作 `aget_tuple`。

    它**刻意不實作任何寫入方法**：讀取器若哪天開始呼叫 `aput`，這裡會
    `AttributeError` 而不是靜默寫進去。替身的能力就是契約。
    """

    def __init__(self, tup):
        self._tup = tup

    async def aget_tuple(self, config):
        assert "configurable" in config and "thread_id" in config["configurable"]
        return self._tup


class _Tuple:
    def __init__(self, channel_values, pending_writes=None):
        self.checkpoint = {"channel_values": channel_values}
        self.pending_writes = pending_writes or []


def test_constructor_takes_only_the_checkpointer():
    """🔑 唯讀的結構保證：建構子只收 checkpointer。

    有人為了多回一個欄位而注入 runner／graph／service 的那一刻，這條會紅，
    而不是等到某次讀取觸發了圖的執行才有人發現。結構上碰不到，比記得別呼叫強。
    """
    params = list(inspect.signature(ThreadHistoryReader.__init__).parameters)[1:]
    assert params == ["checkpointer"], (
        f"建構子參數變成 {params}：多收的那個是不是會寫入？唯讀就不該拿得到它"
    )


@pytest.mark.asyncio
async def test_messages_carry_the_checkpointer_id():
    """🔑 id 用 checkpointer 的穩定 UUID，不是新造的。

    串流那側的 `messageId` 是每次執行另造的，歷史若也自己造一個，前端會有兩個
    id 空間而無法去重。
    """
    cp = _FakeCheckpointer(_Tuple({
        "messages": [
            _Msg("human", "你好", "39f3e9b5-a448-4344-a599-62b8f33b3226"),
            _Msg("ai", "您好，我是助理", "043d217d-cda9-4073-bc96-30a0d315d7ae"),
        ],
    }))
    out = await ThreadHistoryReader(cp).read("t-1")

    assert [m["id"] for m in out["messages"]] == [
        "39f3e9b5-a448-4344-a599-62b8f33b3226",
        "043d217d-cda9-4073-bc96-30a0d315d7ae",
    ]
    assert [m["role"] for m in out["messages"]] == ["user", "assistant"]
    assert [m["index"] for m in out["messages"]] == [0, 1]


@pytest.mark.asyncio
async def test_tool_and_system_messages_are_not_sent():
    """配對：不是所有訊息都給使用者看，而過濾之後人與助理那些還在。

    只驗「工具訊息不見了」會被「什麼都不回」通過。
    """
    cp = _FakeCheckpointer(_Tuple({
        "messages": [
            _Msg("system", "你是助理", "s1"),
            _Msg("human", "你好", "h1"),
            _Msg("tool", '{"ok":true}', "t1"),
            _Msg("ai", "您好", "a1"),
        ],
    }))
    out = await ThreadHistoryReader(cp).read("t-1")
    assert [m["id"] for m in out["messages"]] == ["h1", "a1"]


@pytest.mark.asyncio
async def test_form_slots_are_returned_raw():
    """`form_slots` 原樣回傳：哪個決定已經回答過由領域層解讀，不在這裡判。"""
    slots = {"acknowledged": True, "answers": {"topic": "範例答案"}}
    cp = _FakeCheckpointer(_Tuple({"messages": [], "form_slots": slots}))
    out = await ThreadHistoryReader(cp).read("t-1")
    assert out["formSlots"] == slots


@pytest.mark.asyncio
async def test_missing_thread_is_empty_not_an_error():
    """新開的對話還沒有 checkpoint：那是正常狀態，不是錯誤。"""
    out = await ThreadHistoryReader(_FakeCheckpointer(None)).read("never-seen")
    assert out == {"messages": [], "formSlots": {}, "pendingInterrupt": None}


class _Interrupt:
    def __init__(self, value):
        self.value = value


@pytest.mark.asyncio
async def test_pending_interrupt_is_returned():
    """🔑 還在等回答的中斷要回出來：它是唯一可互動的那張卡片。"""
    payload = {"type": "acknowledge_card", "payload": {"text": "請確認以下說明"}}
    cp = _FakeCheckpointer(_Tuple(
        {"messages": []},
        pending_writes=[("task-1", INTERRUPT_CHANNEL, (_Interrupt(payload),))],
    ))
    out = await ThreadHistoryReader(cp).read("t-1")
    assert out["pendingInterrupt"] == payload


@pytest.mark.asyncio
async def test_other_pending_writes_are_not_mistaken_for_interrupts():
    """配對：別的 pending write 不算中斷。

    只驗「有中斷時讀得到」會被「把第一筆 pending write 當中斷」通過。
    """
    cp = _FakeCheckpointer(_Tuple(
        {"messages": []},
        pending_writes=[("task-1", "messages", [_Msg("ai", "x", "a1")])],
    ))
    out = await ThreadHistoryReader(cp).read("t-1")
    assert out["pendingInterrupt"] is None


def test_interrupt_channel_name_matches_langgraph():
    """🔑 釘住中斷的通道名：LangGraph 升級改掉它時要紅。

    模組刻意不 import `langgraph.constants.INTERRUPT`（已轉為私有、之後會移除），
    所以寫死，並由這條測試承擔代價。名字不符時不會報錯，只會回
    `pendingInterrupt: None`，畫面上那張卡片靜默不見。

    這裡用 `getattr` 取那個私有常數，取不到就 skip 而不是假綠：那一天到了要有人
    改寫這條，不是讓它悄悄不跑。
    """
    import langgraph.constants as lc
    actual = getattr(lc, "INTERRUPT", None)
    if actual is None:
        pytest.skip("langgraph 已移除 INTERRUPT 常數：改寫這條測試，不要刪掉它")
    assert INTERRUPT_CHANNEL == actual, (
        f"LangGraph 的中斷通道名變成 {actual!r}，而我們寫死的是 "
        f"{INTERRUPT_CHANNEL!r}。不改的話待回答的卡片會靜默消失"
    )


def test_message_text_handles_block_content():
    """LangChain 的 `content` 可能是多段清單，不是只有字串。"""
    msgs = _as_wire_messages([
        _Msg("ai", [{"type": "text", "text": "前段"}, {"type": "text", "text": "後段"}], "a1"),
    ])
    assert msgs[0]["content"] == "前段後段"


def test_pending_interrupt_tolerates_short_writes():
    """`pending_writes` 的形狀由 LangGraph 決定，少於三元素時不得炸。"""
    assert _pending_interrupt([("task-1",)]) is None
    assert _pending_interrupt(None) is None
