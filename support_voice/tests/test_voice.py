"""Tests for the call boundary, project isolation and the read-only tool."""

import asyncio
import json
import secrets
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

from integrations.hivemall import voice
from support_router.api import DEFAULT_DIR
from support_router.api import create_app as router_app
from support_voice import server
from support_voice.agent import Profile, SupportAgent
from support_voice.control import Conversation


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICE_CONFIG_PATH", str(tmp_path / "voice.db"))
    for name, value in {
        "LIVEKIT_URL": "ws://127.0.0.1:7880",
        "LIVEKIT_PUBLIC_URL": "wss://rtc.example.org",
        "LIVEKIT_API_KEY": secrets.token_urlsafe(24),
        "LIVEKIT_API_SECRET": secrets.token_urlsafe(40),
        "VOICE_GATEWAY_KEY": secrets.token_urlsafe(32),
        "VOICE_OPENAI_API_KEY": secrets.token_urlsafe(32),
        "VOICE_MAX_CALLS": "1",
    }.items():
        monkeypatch.setenv(name, value)
    return server.Settings.load()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LIVEKIT_URL", "https://localhost"),
        ("LIVEKIT_PUBLIC_URL", "ws://key@localhost"),
        ("LIVEKIT_PUBLIC_URL", "wss://rtc.example.org/?room=shared"),
        ("VOICE_OPENAI_API_KEY", " "),
        ("VOICE_GATEWAY_KEY", "easy"),
        ("VOICE_MAX_CALLS", "0"),
        ("VOICE_MAX_CALLS", "101"),
    ],
)
def test_invalid_settings(config, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        server.Settings.load()


def test_one_private_room_per_authenticated_ticket(monkeypatch, config):
    @asynccontextmanager
    async def project():
        yield object()

    rooms = []

    async def serve(settings, factory, vad, name, caller, joined, model, call):
        rooms.append((name, caller))
        joined.set_result(True)
        await asyncio.Event().wait()

    monkeypatch.setattr(server, "serve_room", serve)
    monkeypatch.setattr(server.silero.VAD, "load", lambda: None)
    url = "/support/voice/session"
    headers = {"X-Voice-Key": config.gateway_key}
    for _ in range(2):
        with TestClient(server.create_app(project)) as c:
            assert c.post(url, json={}).status_code == 403
            for field in (
                "identity",
                "room",
                "project",
                "token",
                "key",
                "model",
                "tools",
            ):
                assert (
                    c.post(url, json={field: "forged"}, headers=headers).status_code
                    == 422
                )
            assert c.get("/health").json()["calls"] == 0
            result = c.post(url, headers=headers, json={})
            assert result.headers["cache-control"] == "no-store"
            ticket = result.json()
            assert set(ticket) == {"url", "token", "agent"}
            assert ticket["url"] == config.public_url
            assert ticket["agent"] == server.AGENT
            assert not any(
                key in result.text
                for key in (config.gateway_key, config.secret, config.model_key)
            )
            info = jwt.decode(
                ticket["token"], config.secret, algorithms=["HS256"], issuer=config.key
            )
            assert 0 < info["exp"] - time.time() <= server.JOIN_SECONDS
            assert (info["video"]["room"], info["sub"]) == rooms[-1]
            assert info["video"]["canPublishSources"] == ["microphone"]
            assert not info["video"].get("roomAdmin")
            assert info["sub"] != server.AGENT
            assert c.post(url, headers=headers, json={}).status_code == 429
    assert rooms[0][0] != rooms[1][0] and rooms[0][1] != rooms[1][1]


def test_unused_ticket_never_opens_a_model(config, monkeypatch):
    room = Mock()
    room.connect = AsyncMock()
    room.disconnect = AsyncMock()
    monkeypatch.setattr(server.rtc, "Room", lambda: room)
    monkeypatch.setattr(server, "JOIN_SECONDS", 0.01)
    model = Mock()

    async def run():
        joined = asyncio.get_running_loop().create_future()
        await server.serve_room(
            config, Mock(), None, "test", "visitor", joined, model, None
        )
        assert joined.result()

    asyncio.run(run())
    room.disconnect.assert_awaited_once()
    model.assert_not_called()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", "已支付"),
        ("3", "查不到具体物流"),
        ("-2", "超时关闭"),
        ("login", "登录"),
        ("select", "选择一笔订单"),
        ("已退款，金额 ¥500", "无法确认"),
        ("101", "无法确认"),
    ],
)
def test_caller_only_receives_an_empty_status_request(raw, expected):
    rpc = AsyncMock(return_value=raw)
    room = SimpleNamespace(local_participant=SimpleNamespace(perform_rpc=rpc))
    assert expected in asyncio.run(voice.order_status(room, "caller"))
    rpc.assert_awaited_once_with(
        destination_identity="caller",
        method="support.order",
        payload="",
        response_timeout=5,
    )


def test_resume_requires_address_or_business_question():
    for phrase in ("帮我拿杯水", "请问你几点回来", "等一下好吗", "没找到", "进度"):
        assert not voice.is_question(phrase, None)
    for phrase in ("小蜂", "订单到哪了", "我的订单", "帮我查快递", "退款进度呢"):
        assert voice.is_question(phrase, None)
    assert voice.is_question("查进度", "hivemall/v1/CLARIFY_REFUND")


def test_old_audio_is_suppressed_across_hold_and_resume():
    state = Conversation(AsyncMock(), lambda *_: False)
    agent = SupportAgent(Profile("客服", "只读", state.query, state.is_question), state)

    async def source():
        yield "first"
        state.change("hold")
        agent.playback += 1
        yield "during hold"
        state.change("resume")
        agent.playback += 1
        yield "late tail"

    async def run():
        return [
            frame async for frame in agent.realtime_audio_output_node(source(), None)
        ]

    assert asyncio.run(run()) == ["first"]


@pytest.mark.parametrize("failure", [False, True])
def test_only_unknown_questions_reach_read_only_model(monkeypatch, failure):
    key = secrets.token_urlsafe(24)
    faq_key = secrets.token_urlsafe(24)
    monkeypatch.setenv("VOICE_SPECIALIST_URL", "https://faq.invalid")
    monkeypatch.setenv("VOICE_SPECIALIST_KEY", faq_key)
    router = router_app(DEFAULT_DIR, {"hivemall": key})
    original = httpx.AsyncClient
    calls = []

    def handler(request):
        calls.append(request)
        return (
            httpx.Response(503)
            if failure
            else httpx.Response(200, json={"answer": "只读答复"})
        )

    monkeypatch.setattr(
        voice,
        "make_client",
        lambda: original(
            base_url="https://router.invalid",
            transport=httpx.ASGITransport(app=router),
            headers={"Authorization": "Bearer " + key},
        ),
    )
    monkeypatch.setattr(
        voice.httpx,
        "AsyncClient",
        lambda **options: original(**options, transport=httpx.MockTransport(handler)),
    )

    async def run():
        async with voice.project() as factory:
            profile = factory(None, "visitor")
            ask = profile.query
            first = await ask("退款", None)
            assert "进度" in first.text
            assert "到账" in (await ask("查进度", first.context)).text
            assert "地址簿" in (await ask("修改收货地址", None)).text
            assert "没有替你操作" in (await ask("帮我取消订单", None)).text
            assert not calls
            reply = await ask("甲乙丙 13800000000 sample@example.org", None)
            assert ("你想查订单" if failure else "只读答复") in reply.text

    asyncio.run(run())
    assert len(calls) == 1
    call = calls[0]
    assert call.url.path == "/agent/voice-answer"
    assert call.headers["X-Voice-Specialist-Key"] == faq_key
    assert "authorization" not in call.headers and "cookie" not in call.headers
    data = json.loads(call.content)
    assert set(data) == {"revision", "message"}
    assert data["message"] == "甲乙丙 [号码] [邮箱]"
