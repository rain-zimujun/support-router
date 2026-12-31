"""Exercise the actual media adapter with isolated HTTP requests and no paid models."""

import asyncio
import json
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from livekit import rtc

from integrations.hivemall import voice
from support_router.api import DEFAULT_DIR
from support_router.api import create_app as router_app
from support_voice.configuration import Pipeline
from support_voice.control import Answer, Conversation
from support_voice.pipeline import PipelineAgent, PipelineModel


def model(handler):
    return PipelineModel(
        api_key=secrets.token_urlsafe(24),
        transport=httpx.MockTransport(handler),
        models=Pipeline(asr="TeleAI/TeleSpeechASR", llm="Qwen/Qwen3-14B", voice="anna"),
    )


def test_pipeline_uses_saved_models_normalizes_tags_and_never_follows_redirects():
    seen = []

    def reply(req):
        assert req.url.host == "api.siliconflow.cn"
        seen.append(req.url.path)
        if req.url.path.endswith("transcriptions"):
            assert b"TeleAI/TeleSpeechASR" in req.content and b"RIFF" in req.content
            return httpx.Response(200, json={"text": "<|zh|><|neutral|>等我一下。"})
        body = json.loads(req.content)
        if req.url.path.endswith("completions"):
            assert body["model"] == "Qwen/Qwen3-14B" and "tools" not in body
            assert body["enable_thinking"] is False
            return httpx.Response(
                200, json={"choices": [{"message": {"content": '["ADDRESS"]'}}]}
            )
        assert body["model"] == "FunAudioLLM/CosyVoice2-0.5B"
        assert body["voice"] == body["model"] + ":anna"
        assert body["sample_rate"] == 24000 and body["input"] == "你好"
        return httpx.Response(
            200, content=bytes(4800), headers={"Content-Type": "audio/pcm"}
        )

    async def run():
        client = model(reply)
        try:
            event = await client.recognize(rtc.AudioFrame.create(16000, 1, 16000))
            assert event.alternatives[0].text == "等我一下。"
            assert await client.classify("选择", "问题") == '["ADDRESS"]'
            parts = [frame async for frame in client.audio("你好", 0)]
            assert len(parts) == 5 and all(p.sample_rate == 24000 for p in parts)
            async for frame in client.audio("你好", 0):
                assert client.epoch == 0
                client.epoch += 1
            assert not [p async for p in client.audio("你好", 0)]
            assert not client.failed.is_set()
        finally:
            await client.aclose()

    asyncio.run(run())
    assert seen == [
        "/v1/audio/transcriptions",
        "/v1/chat/completions",
        "/v1/audio/speech",
        "/v1/audio/speech",
    ]


@pytest.mark.parametrize("data", [b"{}", bytes(513), b""])
def test_reject_non_audio_and_aborted_responses(data):
    async def run():
        client = model(
            lambda req: httpx.Response(
                200,
                content=data,
                headers={
                    "content-type": "application/json" if data == b"{}" else "audio/pcm"
                },
            )
        )
        try:
            assert not [p async for p in client.audio("你好", 0)]
            assert client.failed.is_set()
        finally:
            await client.aclose()

    asyncio.run(run())


def test_late_asr_cannot_override_manual_hold():
    async def reply(request):
        provider.epoch += 1
        return httpx.Response(200, json={"text": "我回来了"})

    provider = model(reply)

    async def run():
        try:
            event = await provider.recognize(rtc.AudioFrame.create(16000, 1, 16000))
            assert not event.alternatives[0].text
        finally:
            await provider.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("bad", ["等一下", "停", "嗯", "", "小蜂，别说了"])
def test_never_speak_control_or_tool_instructions(bad):
    conversation = Conversation(AsyncMock(), lambda *_: False, ("小蜂",))
    assert asyncio.run(conversation.direct_reply(bad)) is None
    conversation.query.assert_not_called()


@pytest.mark.parametrize("interrupt", ["hold", "withdraw"])
def test_interruption_cancels_slow_lookup_and_prevents_late_tts(monkeypatch, interrupt):
    pending = asyncio.Event()

    async def query(text, context):
        pending.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            return Answer("旧结果")

    async def run():
        conv = Conversation(query, lambda *_: True)
        mock = SimpleNamespace(epoch=0, audio=Mock())
        agent = PipelineAgent(conv, mock)
        session = Mock()
        monkeypatch.setattr(PipelineAgent, "session", property(lambda self: session))
        conv.hear("查订单", final=True, item_id="first")
        job = asyncio.create_task(
            agent.on_user_turn_completed(None, SimpleNamespace(text_content="查订单"))
        )
        await pending.wait()
        if interrupt == "hold":
            conv.change("hold")
            agent.playback += 1
            conv.change("resume")
        else:
            conv.hear("算了先不要了", final=True, item_id="next")
        await job
        session.say.assert_not_called()
        mock.audio.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize(
    "answer",
    ['["ADDRESS"]', '["UNKNOWN"]', '["CANCEL_REQUEST"]', "已经操作", TimeoutError()],
)
def test_classifier_is_only_used_on_misses_and_can_only_select_faq(monkeypatch, answer):
    key = secrets.token_urlsafe(24)
    app = router_app(DEFAULT_DIR, {"hivemall": key})
    monkeypatch.delenv("VOICE_SPECIALIST_URL", raising=False)
    monkeypatch.setattr(
        voice,
        "make_client",
        lambda: httpx.AsyncClient(
            base_url="https://router.invalid",
            transport=httpx.ASGITransport(app=app),
            headers={"Authorization": "Bearer " + key},
        ),
    )
    classify = AsyncMock(return_value=answer)
    if isinstance(answer, Exception):
        classify.side_effect = answer

    async def run():
        async with voice.project() as factory:
            rpc = AsyncMock(return_value="1")
            profile = factory(
                SimpleNamespace(local_participant=SimpleNamespace(perform_rpc=rpc)),
                "buyer",
            )
            conv = Conversation(
                profile.with_classifier(classify), profile.is_question, profile.names
            )
            assert "退款进度" in await conv.direct_reply("退款")
            assert conv.hear("等一下", final=True) == "hold"
            assert await conv.direct_reply("去拿个包") is None
            assert conv.hear("查进度", final=True) == "resume"
            assert "到账时间" in await conv.direct_reply("查进度")
            assert "已支付" in await conv.direct_reply("查一下订单")
            assert "没有替你操作" in await conv.direct_reply("帮我取消订单")
            assert "查物流和开发票" in await conv.direct_reply("我想查物流还想开票")
            assert "快递所在城市" in await conv.direct_reply("第一件")
            assert "可靠信息" in await conv.direct_reply("能不能退款")
            assert "撤回售后" in await conv.direct_reply("那怎么取消")
            classify.assert_not_called()
            classify.assert_not_called()
            unknown = await conv.direct_reply("甲乙丙 13800000000 a@b.com")
            assert classify.await_count == 1
            assert classify.await_args.args[1] == "甲乙丙 [号码] [邮箱]"
            if answer == '["ADDRESS"]':
                assert "地址簿" in unknown
            else:
                assert "你想查订单" in unknown
            rpc.assert_awaited_once()

    asyncio.run(run())


def test_mismatched_faq_revision_preserves_clarification(monkeypatch):
    key = secrets.token_urlsafe(24)
    app = router_app(DEFAULT_DIR, {"hivemall": key})
    monkeypatch.delenv("VOICE_SPECIALIST_URL", raising=False)
    monkeypatch.delenv("VOICE_AGENT_URL", raising=False)
    monkeypatch.setattr(
        voice,
        "make_client",
        lambda: httpx.AsyncClient(
            base_url="https://router.invalid",
            transport=httpx.ASGITransport(app=app),
            headers={"Authorization": "Bearer " + key},
        ),
    )
    outdated = Mock(return_value=SimpleNamespace(revision="another-version"))
    monkeypatch.setattr(voice, "load_kb", outdated)
    classify = AsyncMock(return_value='["ADDRESS"]')

    async def run():
        async with voice.project() as factory:
            result = await factory(SimpleNamespace(), "buyer").with_classifier(
                classify
            )("甲乙丙", None)
            assert "你想查订单" in result.text
            classify.assert_not_called()
            outdated.assert_called_once()

    asyncio.run(run())
