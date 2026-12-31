"""Model events can precede, follow or overlap the caller's transcripts."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from support_voice.control import Answer, Conversation
from support_voice.delegation import Delegations


def event(uid="turn", text="", mode="client"):
    return SimpleNamespace(id=uid, mode=mode, pending_transcript=text)


def call(query):
    state = Conversation(query, lambda *_: False)
    speak = Mock()
    return state, Delegations(state, speak), speak


@pytest.mark.parametrize("first", ["id", "speech", "both"])
def test_correlate_transcripts_and_deduplicate(first):
    async def run():
        query = AsyncMock(return_value=Answer("查到了。"))
        _, queue, speak = call(query)
        if first == "speech":
            queue.transcript("查", "abc")
        queue.created(event(text="查" if first == "both" else ""))
        queue.created(event())
        queue.transcript("查订单", "abc")
        queue.created(event("duplicate", "查订单"))
        await asyncio.sleep(0.15)
        query.assert_awaited_once_with("查订单", None)
        speak.assert_called_once_with("查到了。", delegation_id="turn")
        await queue.close()

    asyncio.run(run())


def test_missing_speech_or_wrong_mode_never_replays_an_old_answer():
    async def run():
        query = AsyncMock()
        _, queue, speak = call(query)
        queue.created(event("other", "查订单", "responses"))
        queue.created(event("blank"))
        await asyncio.sleep(0.7)
        await queue.close()
        query.assert_not_awaited()
        speak.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("command", ["hold", "stop", "close", "new", "correct"])
def test_superseded_lookup_cannot_change_context_or_speak(command):
    async def run():
        started = asyncio.Event()

        async def query(text, _):
            if text == "查订单":
                started.set()
                try:
                    await asyncio.sleep(5)
                except asyncio.CancelledError:
                    return Answer(
                        "旧答案", "old"
                    )  # Even a slow, uncooperative adapter.
            return Answer("新答案", "new")

        state, queue, speak = call(query)
        queue.transcript("查订单", "one")
        queue.created(event())
        await asyncio.wait_for(started.wait(), 1)
        if command == "correct":
            queue.transcript("查订单不对我要退款", "one")
        elif command == "new":
            queue.transcript("查退款", "two")
            queue.created(event("two"))
        else:
            state.change(command)
            queue.reset()
        await asyncio.sleep(0.18)
        await queue.close()
        if command in {"correct", "new"}:
            speak.assert_called_once_with(
                "新答案", delegation_id="turn" if command == "correct" else "two"
            )
            assert state.context == "new"
        else:
            speak.assert_not_called()
            assert state.context is None

    asyncio.run(run())


@pytest.mark.parametrize("same_item", [True, False])
def test_withdrawal_drops_late_account_response_even_without_a_new_tool_call(same_item):
    async def run():
        started, cancelled, replied = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def query(text, _):
            if text == "帮我查订单":
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    return Answer("订单已发货", "old-order")
            assert text == "帮我查订单现在不用了"
            return Answer("好的，先停在这里。")

        state, queue, speak = call(query)
        speak.side_effect = lambda *_a, **_kw: replied.set()
        state.hear("帮我查订单", final=not same_item, item_id="one")
        queue.transcript("帮我查订单", "one")
        queue.created(event())
        await asyncio.wait_for(started.wait(), 1)
        text = "帮我查订单现在不用了" if same_item else "现在不用了"
        item = "one" if same_item else "two"
        state.hear(text, final=True, item_id=item)
        queue.transcript(text, item)
        await asyncio.wait_for(cancelled.wait(), 1)
        if same_item:
            await asyncio.wait_for(replied.wait(), 1)
        await queue.close()
        if same_item:
            speak.assert_called_once_with("好的，先停在这里。", delegation_id="turn")
        else:
            speak.assert_not_called()
        assert state.context is None

    asyncio.run(run())


def test_controller_ignores_late_events_on_hold_and_after_hangup():
    async def run():
        query = AsyncMock(return_value=Answer("好的"))
        state, queue, speak = call(query)
        state.change("hold")
        queue.transcript("查订单", "during")
        queue.created(event("during", "查订单"))
        state.change("resume")
        queue.transcript("查物流", "back")
        queue.created(event("back"))
        await asyncio.sleep(0.18)
        state.change("close")
        queue.created(event("closed", "查订单"))
        await queue.close()
        query.assert_awaited_once_with("查物流", None)
        speak.assert_called_once_with("好的", delegation_id="back")

    asyncio.run(run())
