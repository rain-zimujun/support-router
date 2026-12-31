"""Disposable, local-only WebRTC fixture. No cloud keys, microphones or business APIs."""

import asyncio
import base64
import json
import math
import os
import re
import secrets
import tempfile
import time
from array import array
from contextlib import suppress
from functools import partial
from urllib.parse import urlsplit

import uvicorn
from cryptography.fernet import Fernet
from fastapi import HTTPException, Request, Response, WebSocket, WebSocketDisconnect

from integrations.hivemall.voice import project
from integrations.hivemall.voice_admin import router as admin_router
from support_router.api import DEFAULT_DIR
from support_router.api import create_app as router_app
from support_voice.agent import live_model
from support_voice.pipeline import PipelineModel
from support_voice.server import create_app
from support_voice.tests.local_admin import local_mall

# One 20 ms frame of 24 kHz mono PCM16. This is a test tone, not synthesized speech.
TONE = base64.b64encode(
    array(
        "h", (int(7100 * math.sin(i * math.tau * 550 / 24000)) for i in range(480))
    ).tobytes()
).decode()
SILENCE = base64.b64encode(bytes(960)).decode()


class Peer:
    def __init__(self, ws, index):
        self.ws = ws
        self.start = time.monotonic()
        self.tasks = set()
        self.delegate = None
        self.stats = {
            "idx": index,
            "tools": [],
            "frames": 0,
            "signal": 0,
            "closed": False,
            "result": None,
            "holds": 0,
        }

    def elapsed(self):
        return int((time.monotonic() - self.start) * 1000)

    def speak(self, caption):
        async def play():
            start = self.elapsed()
            with suppress(WebSocketDisconnect, RuntimeError):
                await self.ws.send_json(
                    {
                        "type": "session.output_transcript.delta",
                        "delta": caption,
                        "start_ms": start,
                        "end_ms": start + 800,
                    }
                )
                for i in range(90):
                    await self.ws.send_json(
                        {
                            "type": "session.output_audio.delta",
                            "delta": TONE if i < 40 else SILENCE,
                        }
                    )
                    await asyncio.sleep(0.02)

        task = asyncio.create_task(play())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def response(self, kind, **kwargs):
        await self.ws.send_json(
            {
                "type": "response.event",
                "delegation_id": self.delegate,
                "event": {"type": kind, **kwargs},
            }
        )

    async def receive(self):
        try:
            async for packet in self.ws.iter_json():
                kind = packet["type"]
                if kind == "session.start":
                    delegation = packet["session"]["delegation"]
                    self.stats["model"] = packet["session"]["model"]
                    self.stats["backend"] = delegation["responses"]["model"]
                    self.stats["voice"] = packet["session"]["audio"]["output"]["voice"]
                    assert delegation["type"] == "responses"
                    self.stats["tools"] = [
                        t["name"] for t in delegation["responses"]["tools"]
                    ]
                    await self.ws.send_json(
                        {
                            "type": "session.started",
                            "session": {"id": f"test_{self.stats['idx']}"},
                        }
                    )
                elif kind == "session.input_audio.append":
                    self.stats["frames"] += 1
                    samples = memoryview(base64.b64decode(packet["audio"])).cast("h")
                    self.stats["signal"] += int(max(samples, default=0) > 600)
                elif (
                    kind == "session.thinking.append"
                    and "停止说话" in packet["content"]
                ):
                    self.stats["holds"] += 1
                elif kind == "response.item.create":
                    self.stats["result"] = packet["item"].get("output")
                elif kind == "response.create":
                    await self.response("response.created")
                    await self.response("response.completed")
                    self.speak(self.stats["result"] or "请继续")
                elif kind == "session.close":
                    await self.ws.send_json(
                        {
                            "type": "session.closed",
                            "reason": "close_requested",
                            "usage": {"seconds": self.elapsed() // 1000},
                        }
                    )
                    break
        finally:
            self.stats["closed"] = True
            for task in self.tasks:
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)

    async def inject(self, args):
        if args.get("reconnect"):
            return await self.ws.close(code=1012)
        ms = self.elapsed()
        text = args.get("text")
        if text:
            await self.ws.send_json(
                {
                    "type": "session.input_transcript.delta",
                    "delta": text,
                    "start_ms": ms,
                    "end_ms": ms + 200,
                }
            )
        if args.get("speak"):
            self.speak(args["speak"])
        if args.get("tool"):
            self.delegate = f"d-{ms}"
            self.stats["result"] = None
            await self.ws.send_json(
                {
                    "type": "session.delegation.created",
                    "offset_ms": ms + 250,
                    "delegation": {"id": self.delegate, "target": "responses"},
                }
            )
            await self.response("response.created")
            await self.response(
                "response.output_item.done",
                item={
                    "type": "function_call",
                    "name": "consult_support",
                    "status": "completed",
                    "call_id": f"c-{ms}",
                    "id": f"fc-{ms}",
                    "arguments": json.dumps({"question": text}),
                },
            )
            await self.response("response.completed")


def build_fixture(port=15815):
    url = os.getenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    parsed = urlsplit(url)
    if parsed.scheme != "ws" or parsed.hostname not in {
        "127.0.0.1",
        "localhost",
        "::1",
    }:
        raise ValueError("Use a local LiveKit test server")
    address = f"http://127.0.0.1:{port}"
    private = tempfile.TemporaryDirectory(prefix="voice-test-")
    os.environ.update(
        LIVEKIT_URL=url,
        LIVEKIT_PUBLIC_URL=url,
        VOICE_OPENAI_API_KEY="local-fixture-only",
        VOICE_PIPELINE_API_KEY="",
        VOICE_CONFIG_PATH=os.path.join(private.name, "voice.db"),
        VOICE_CONFIG_KEY=Fernet.generate_key().decode(),
        VOICE_ADMIN_INSECURE_LOCAL="1",
        HIVEMALL_BASE_URL=address + "/test-mall",
        VOICE_SPECIALIST_URL="",
        SUPPORT_ROUTER_URL=address + "/test-router",
        SUPPORT_ROUTER_KEY=secrets.token_urlsafe(32),
        VOICE_MAX_CALLS="1",
    )
    app = create_app(
        project,
        make_model=partial(live_model, base_url=address + "/v1"),
        make_pipeline=partial(PipelineModel, base_url=address + "/v1"),
    )
    app.state.scratch = private
    app.mount("/test-mall", local_mall("local-test-only"))
    app.include_router(admin_router)
    app.mount(
        "/test-router",
        router_app(DEFAULT_DIR, keys={"hivemall": os.environ["SUPPORT_ROUTER_KEY"]}),
    )
    peer = None
    pipeline = {"asr": [], "llm": [], "tts": []}
    transcripts = asyncio.Queue()

    @app.middleware("http")
    async def mark_test_ticket(request, call_next):
        response = await call_next(request)
        response.headers["X-Voice-Fixture"] = "local-only"
        return response

    @app.websocket("/v1/live/sessions")
    async def model(ws: WebSocket):
        nonlocal peer
        if ws.headers.get("authorization") not in {
            "Bearer local-fixture-only",
            "Bearer local-duplex-only",
        }:
            return await ws.close(code=1008)
        await ws.accept()
        peer = Peer(ws, peer.stats["idx"] + 1 if peer else 1)
        await peer.receive()

    @app.get("/stats")
    async def stats():
        return {
            "fixture": True,
            "peer": peer.stats if peer else None,
            "pipeline": pipeline,
        }

    @app.post("/transcript")
    async def enqueue(request: Request):
        if (
            request.headers.get("origin")
            or request.headers.get("content-type") != "application/json"
        ):
            raise HTTPException(400)
        transcripts.put_nowait((await request.json())["text"])
        return {"ok": True}

    @app.post("/v1/{endpoint:path}")
    async def cascade(request: Request, endpoint: str):
        if request.headers.get("authorization") != "Bearer local-pipeline-only":
            raise HTTPException(403)
        if endpoint == "audio/transcriptions":
            raw = await request.body()
            name = re.search(rb'name="model"\r\n\r\n([^\r]+)', raw)
            if not name or b"RIFF" not in raw or b"WAVE" not in raw or len(raw) < 2000:
                raise HTTPException(400)
            pipeline["asr"].append(name.group(1).decode())
            return {"text": transcripts.get_nowait() if not transcripts.empty() else ""}
        body = await request.json()
        if endpoint == "chat/completions":
            assert "tools" not in body
            pipeline["llm"].append(body["model"])
            return {"choices": [{"message": {"content": '["ADDRESS"]'}}]}
        if endpoint == "audio/speech":
            assert body["sample_rate"] == 24000 and body["response_format"] == "pcm"
            pipeline["tts"].append(body)
            return Response(base64.b64decode(TONE) * 55, media_type="audio/pcm")
        raise HTTPException(404)

    @app.post("/inject")
    async def inject(request: Request):
        if (
            not peer
            or peer.stats["closed"]
            or request.headers.get("origin")
            or request.headers.get("content-type") != "application/json"
        ):
            raise HTTPException(400)
        await peer.inject(await request.json())
        return {"ok": True}

    return app


if __name__ == "__main__":
    port = int(os.getenv("VOICE_TEST_PORT", "15815"))
    uvicorn.run(build_fixture(port), host="127.0.0.1", port=port, access_log=False)
