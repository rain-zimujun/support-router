import asyncio
from unittest.mock import AsyncMock

import pytest

from support_voice.control import Answer, Conversation, control, question_body


@pytest.mark.parametrize(
    "phrase",
    [
        "等我一下！",
        "请稍等我一会儿",
        "先等等",
        "等人一下",
        "麻烦等我八分钟",
        "你等我一下，我找一下订单",
        "先别挂电话",
        "不要挂断",
        "稍等10分钟",
    ],
)
def test_wait_commands(phrase):
    assert control(phrase) == "hold"


@pytest.mark.parametrize(
    "phrase",
    [
        "还要等多久",
        "已经等了十分钟",
        "等我付款后什么时候发货",
        "不要等我",
        "等一下再退款",
        "等不到快递",
        "不想继续退货",
        "退款要等一下吗",
        "订单取消了还能继续吗",
    ],
)
def test_wait_is_not_a_substring_match(phrase):
    assert control(phrase) is None


def test_control_before_route_and_stale_finals():
    query = AsyncMock()
    state = Conversation(query, lambda *_: False)
    assert not state.hear("等", final=False, item_id="A")
    assert state.hear("等等", final=False, item_id="A") == "hold"
    assert "失效" in asyncio.run(state.answer("退款"))
    assert state.change("resume")
    assert not state.hear("等等。", final=True, item_id="A")
    assert not state.waiting
    assert state.hear("等等", final=True, item_id="B") == "hold"
    for sound in ["嗯", "好", "喂", "", "他在说什么", "我还没回来", "不用继续"]:
        assert not state.hear(sound, final=True)
        assert state.waiting
    assert state.hear("我回来了，查进度", final=True) == "resume"
    assert question_body("我回来了，查进度") == "查进度"
    assert state.hear("别说了", final=True) == "stop"
    assert not state.waiting and not state.closed
    state.change("close")
    assert not state.change("resume")
    assert "失效" in asyncio.run(state.answer("退款"))
    query.assert_not_called()


def test_race_between_late_transcript_and_manual_hold():
    state = Conversation(AsyncMock(), lambda *_: True, names=("小蜂",))
    state.hear("退款进度", final=False, item_id="question")
    state.change("hold", manual=True)
    assert state.hear("退款进度呢", final=True, item_id="question") is None
    assert state.waiting
    assert state.hear("我回来啦", final=True, item_id="return") == "resume"
    assert state.hear("小蜂，等我一下", final=True, item_id="other") == "hold"
    assert state.hear("小蜂，请继续。", final=True, item_id="go") == "resume"


def test_context_is_per_call_and_survives_only_hold():
    async def run():
        query = AsyncMock(
            side_effect=[Answer("办理还是进度？", "topic"), Answer("查记录")]
        )
        state = Conversation(
            query, lambda text, topic: topic == "topic" and text == "查进度"
        )
        other = Conversation(query, lambda *_: False)
        await state.answer("退款")
        assert state.hear("等我一下", final=True) == "hold"
        assert not other.waiting and other.context is None
        assert state.hear("查进度", final=True) == "resume"
        assert (await state.answer("查进度")) == "查记录"
        query.assert_awaited_with("查进度", "topic")
        state.change("close")
        assert state.context is None

    asyncio.run(run())


@pytest.mark.parametrize("command", ["hold", "stop", "close", "correction", "new"])
def test_obsolete_result_cannot_overwrite_newer_context(command):
    async def run():
        ready = asyncio.Event()

        async def query(text, context):
            if text == "新问题":
                return Answer("新回答", "new")
            ready.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # Deliberately emulate a network library delivering a late response.
                return Answer("过期回答", "obsolete")

        state = Conversation(query, lambda *_: False)
        state.hear("老问题", final=False, item_id="first")
        pending = asyncio.create_task(state.answer("老问题"))
        await ready.wait()
        state.hear("老问题。", final=True, item_id="first")
        await asyncio.sleep(0)
        assert not pending.done()
        if command == "new":
            assert await state.answer("新问题") == "新回答"
        elif command == "correction":
            state.hear("说错了", final=True, item_id="second")
        else:
            state.change(command)
            if command == "hold":
                state.change("resume")
        assert "失效" in await asyncio.wait_for(pending, timeout=1)
        assert state.context == ("new" if command == "new" else None)

    asyncio.run(run())


def test_failed_or_incomplete_business_query_never_becomes_an_action():
    async def run():
        query = AsyncMock(side_effect=RuntimeError("private connection error"))
        state = Conversation(query, lambda *_: False)
        for prompt in ["", "好", "等我一下", "我回来了", "字" * 301]:
            assert "执行" in await state.answer(prompt)
        query.assert_not_called()
        reply = await state.answer("取消这笔订单")
        assert "未执行" in reply
        assert "private" not in reply

    asyncio.run(run())
