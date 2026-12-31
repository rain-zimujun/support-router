"""Private exchange, data minimization and fail-closed checks, without public services."""

import asyncio
import json
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from websockets.asyncio.server import serve

from integrations.hivemall.voice_client import AgentLink, MallDelegate, agent_link
from support_voice.configuration import Duplex


def test_legacy_backend_not_sent_to_livekit():
    config = Duplex(model="gpt-live-1", backend="old-backend")
    assert config.model_dump() == {"model": "gpt-live-1", "voice": "marin"}


@pytest.mark.parametrize(
    "url",
    [
        "https://agent/agent/voice",
        "ws://public.invalid/agent/voice",
        "wss://user:pass@example.invalid/agent/voice",
        "ws://agent:8001/agent/chat",
        "wss://example.invalid/agent/voice?token=a",
        "ws://localhost/agent/voice#foo",
    ],
)
def test_invalid_destination_rejected(monkeypatch, url):
    monkeypatch.setenv("VOICE_AGENT_URL", url)
    monkeypatch.setenv("VOICE_AGENT_KEY", secrets.token_urlsafe(32))
    with pytest.raises(ValueError):
        agent_link()


def test_dedicated_credentials_required(monkeypatch):
    key = secrets.token_urlsafe(32)
    monkeypatch.delenv("VOICE_AGENT_URL", raising=False)
    assert agent_link() is None
    monkeypatch.setenv("VOICE_AGENT_URL", "ws://agent:8001/agent/voice")
    for value in ("", "weak", key):
        monkeypatch.setenv("VOICE_AGENT_KEY", value)
        monkeypatch.setenv("VOICE_GATEWAY_KEY", key)
        with pytest.raises(ValueError):
            agent_link()
    monkeypatch.delenv("VOICE_GATEWAY_KEY")
    assert key not in repr(agent_link())


def test_temporary_history_and_lookup_allowlist():
    async def run():
        key = secrets.token_urlsafe(32)
        received = []
        rpc = AsyncMock(return_value='{"items":[{"id":3,"name":"耳机","price":88}]}')
        room = SimpleNamespace(local_participant=SimpleNamespace(perform_rpc=rpc))

        async def server(ws):
            assert ws.request.headers["x-voice-agent-key"] == key
            request = json.loads(await ws.recv())
            received.append(request)
            assert not {"token", "user_id", "orderNo"}.intersection(request)
            if request["text"] == "错误操作":
                await ws.send('{"type":"lookup","op":"cancel_order","orderNo":"123"}')
                return
            if request["text"] == "中断":
                return
            if request["text"] == "查耳机":
                await ws.send('{"type":"lookup","op":"search","keyword":"耳机"}')
                result = json.loads(await ws.recv())
                assert result["items"][0]["id"] == 3
            await ws.send('{"type":"answer","remember":true,"text":"请核对商品。"}')

        async with serve(server, "127.0.0.1", 0) as local:
            link = AgentLink(
                f"ws://127.0.0.1:{local.sockets[0].getsockname()[1]}/agent/voice", key
            )
            a, b = MallDelegate(link, room, "a"), MallDelegate(link, room, "b")
            for q in ["查询13800000000", "发货", "查耳机", "这件呢", "订单"]:
                assert (await a(q, None)).text == "请核对商品。"
            assert [len(r["history"]) for r in received] == [0, 1, 2, 3, 3]
            assert "13800000000" not in str(received)
            await b("第一次问", None)
            assert not received[-1]["history"]
            assert await b("错误操作", None) is None
            assert await a("中断", None) is None
            rpc.assert_awaited_once()
            params = rpc.await_args.kwargs
            assert (
                params["method"] == "support.mall"
                and params["destination_identity"] == "a"
            )
            assert json.loads(params["payload"]) == {"op": "search", "keyword": "耳机"}

    asyncio.run(run())
