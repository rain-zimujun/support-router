"""Private, one-turn connection to the existing mall agent. No browser sessions."""

import asyncio
import os
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from livekit import rtc
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from support_voice.control import Answer

from .support_gateway import _redact
from .voice_protocol import STATUS, Lookup, Previous, Result, Snapshot, VoiceTurn


class _Direct(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        # A redirect must never receive the agent service key.
        return exc


@dataclass(frozen=True)
class AgentLink:
    url: str
    key: str = field(repr=False)


def agent_link() -> AgentLink | None:
    url = os.getenv("VOICE_AGENT_URL", "").strip()
    key = os.getenv("VOICE_AGENT_KEY", "").strip()
    if not url:
        return None
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"ws", "wss"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
        or parsed.query
        or (
            parsed.scheme == "ws"
            and parsed.hostname not in {"localhost", "127.0.0.1", "::1", "agent"}
        )
        or parsed.path.rstrip("/") != "/agent/voice"
        or not key.isascii()
        or not key.isprintable()
        or len(key) < 24
        or key
        in {
            os.getenv(k)
            for k in (
                "VOICE_GATEWAY_KEY",
                "VOICE_SPECIALIST_KEY",
                "SUPPORT_ROUTER_KEY",
                "AGENT_SERVICE_KEY",
            )
        }
    ):
        raise ValueError("Configure VOICE_AGENT_URL and a separate VOICE_AGENT_KEY")
    return AgentLink(url.rstrip("/"), key)


async def lookup(room: rtc.Room, caller: str, query: Lookup) -> Snapshot:
    order = query.op == "order"
    try:
        raw = await room.local_participant.perform_rpc(
            destination_identity=caller,
            method="support.order" if order else "support.mall",
            payload=""
            if order
            else query.model_dump_json(exclude_none=True, exclude={"type"}),
            response_timeout=5,
        )
        if raw in {"login", "select", "unavailable"}:
            return Snapshot(error=raw)
        if order:
            return (
                Snapshot(status=raw) if raw in STATUS else Snapshot(error="unavailable")
            )
        return Snapshot.model_validate_json(raw)
    except (rtc.RpcError, TimeoutError, ValueError):
        return Snapshot(error="unavailable")


class MallDelegate:
    def __init__(self, link: AgentLink, room: rtc.Room, caller: str):
        self.link, self.room, self.caller = link, room, caller
        self.history: deque[Previous] = deque(maxlen=3)

    async def __call__(self, text: str, context: str | None) -> Answer | None:
        try:
            turn = VoiceTurn(
                text=_redact(text), context=context, history=list(self.history)
            )
            async with (
                asyncio.timeout(10.6),
                _Direct(
                    self.link.url,
                    additional_headers={"X-Voice-Agent-Key": self.link.key},
                    proxy=None,
                    open_timeout=1.5,
                    close_timeout=0.25,
                    max_size=16384,
                    compression=None,
                ) as socket,
            ):
                await socket.send(turn.model_dump_json(exclude_none=True))
                for _ in range(5):
                    raw = await socket.recv()
                    try:
                        result = Result.model_validate_json(raw)
                    except ValueError:
                        query = Lookup.model_validate_json(raw)
                        data = await lookup(self.room, self.caller, query)
                        await socket.send(data.model_dump_json(exclude_none=True))
                    else:
                        break
                else:
                    return None
        except (TimeoutError, WebSocketException, OSError, ValueError):
            return None
        reply = _redact(result.text)
        if result.remember:
            self.history.append(
                Previous(question=turn.text, answer=reply, products=result.products)
            )
        else:
            self.history.clear()
        return Answer(reply, result.context)
