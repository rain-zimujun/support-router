"""A private ticket issuer and an in-process LiveKit participant per active call."""

import asyncio
import logging
import os
import secrets
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from livekit import api, rtc
from livekit.plugins import silero
from pydantic import BaseModel, ConfigDict

from .agent import Profile, converse, live_model
from .configuration import CallConfig, Duplex, KeyUnavailable, VoiceStore, check_key
from .pipeline import PipelineModel

LOG = logging.getLogger("support.voice")
AGENT = "support-agent"
JOIN_SECONDS = 90
ProfileFactory = Callable[[rtc.Room, str], Profile]


@dataclass(frozen=True, repr=False)
class Settings:
    url: str
    public_url: str
    key: str
    secret: str
    gateway_key: str
    model_key: str
    model: str = "gpt-live-1.1"
    backend: str = "gpt-6-luna"
    voice: str = "marin"
    capacity: int = 4

    @classmethod
    def load(cls):
        url = os.environ["LIVEKIT_URL"]
        config = cls(
            url=url,
            public_url=os.getenv("LIVEKIT_PUBLIC_URL") or url,
            key=os.environ["LIVEKIT_API_KEY"],
            secret=os.environ["LIVEKIT_API_SECRET"],
            gateway_key=os.environ["VOICE_GATEWAY_KEY"],
            model_key=os.getenv("VOICE_OPENAI_API_KEY", ""),
            model=os.getenv("VOICE_MODEL", cls.model),
            backend=os.getenv("VOICE_BACKEND_MODEL", cls.backend),
            voice=os.getenv("VOICE_NAME", cls.voice),
            capacity=int(os.getenv("VOICE_MAX_CALLS", cls.capacity)),
        )
        for address in (config.url, config.public_url):
            parsed = urlsplit(address)
            if (
                parsed.scheme not in {"ws", "wss"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("Invalid LiveKit URL")
        if config.model_key:
            check_key(config.model_key)
        if (
            not all(
                s.strip()
                for s in (
                    config.key,
                    config.secret,
                    config.model,
                    config.backend,
                    config.voice,
                )
            )
            or len(config.gateway_key.strip()) < 24
            or not config.gateway_key.isascii()
            or not config.gateway_key.isprintable()
            or config.gateway_key != config.gateway_key.strip()
            or not 1 <= config.capacity <= 100
        ):
            raise ValueError("Check voice credentials and capacity")
        return config

    def token(self, room: str, identity: str) -> str:
        agent = identity == AGENT
        grants = api.VideoGrants(
            room_join=True,
            room=room,
            can_publish=True,
            can_publish_sources=["microphone"],
            can_publish_data=True,
            can_subscribe=True,
            can_update_own_metadata=agent,
        )
        return (
            api.AccessToken(self.key, self.secret)
            .with_identity(identity)
            .with_kind("agent" if agent else "standard")
            .with_ttl(timedelta(seconds=JOIN_SECONDS))
            .with_grants(grants)
            .to_jwt()
        )


class TicketRequest(BaseModel):
    # Never accept a client-supplied identity, tenant, room, tool list or model.
    model_config = ConfigDict(extra="forbid")
    # A caller may refuse a change of processor, but can never select a provider.
    expected_provider: Literal["openai", "siliconflow"] | None = None


def provider(call: CallConfig) -> str:
    return "openai" if call.config.mode == "duplex" else "siliconflow"


def verify_gateway(request: Request):
    key = request.headers.get("x-voice-key", "")
    if not secrets.compare_digest(
        key.encode(), request.app.state.settings.gateway_key.encode()
    ):
        raise HTTPException(403, "通话未授权")


async def serve_room(
    settings: Settings,
    project: ProfileFactory,
    vad: silero.VAD,
    room_name: str,
    caller: str,
    joined: asyncio.Future,
    make_model: Callable,
    call: CallConfig,
):
    room = rtc.Room()
    present = asyncio.Event()
    stopped = asyncio.Event()
    departure = None

    @room.on("participant_connected")
    def on_join(participant):
        nonlocal departure
        if participant.identity == caller:
            if departure:
                departure.cancel()
                departure = None
            present.set()

    @room.on("participant_disconnected")
    def on_leave(participant):
        nonlocal departure
        if participant.identity != caller:
            return
        if participant.disconnect_reason == rtc.DisconnectReason.CLIENT_INITIATED:
            stopped.set()
        elif departure is None:
            # Real loss of transport has its own grace period. Silence never starts it.
            departure = asyncio.get_running_loop().call_later(120, stopped.set)

    @room.on("disconnected")
    def disconnected(reason):
        stopped.set()
        present.set()

    try:
        await room.connect(
            settings.url,
            settings.token(room_name, AGENT),
            rtc.RoomOptions(connect_timeout=5),
        )
        if joined.cancelled() or stopped.is_set():
            return
        joined.set_result(True)
        # Don't open a billable model socket for a ticket nobody used.
        try:
            await asyncio.wait_for(present.wait(), timeout=JOIN_SECONDS)
        except TimeoutError:
            return
        if stopped.is_set():
            return
        profile = project(room, caller)
        if call.config.mode == "duplex":
            model = make_model(
                profile, api_key=call.key, **call.config.duplex.model_dump()
            )
        else:
            model = make_model(api_key=call.key, models=call.config.pipeline)
        try:
            await converse(room, caller, profile, model, vad, stopped)
        finally:
            await model.aclose()
    except Exception as exc:  # noqa: BLE001 - provider failures must stay inside this room
        LOG.warning("Voice room unavailable (%s)", type(exc).__name__)
    finally:
        if not joined.done():
            joined.set_result(False)
        if departure is not None:
            departure.cancel()
        await room.disconnect()


def create_app(project_lifespan, *, make_model=live_model, make_pipeline=PipelineModel):
    tasks: set[asyncio.Task] = set()

    @asynccontextmanager
    async def lifespan(app):
        settings = Settings.load()
        app.state.voice_store = VoiceStore.load(
            Duplex(
                model=settings.model, backend=settings.backend, voice=settings.voice
            ),
            settings.model_key,
        )
        vad = silero.VAD.load()
        async with project_lifespan() as factory:
            app.state.settings = settings
            app.state.vad = vad
            app.state.project = factory
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        # FastAPI normally includes the submitted value, which may contain a secret.
        return JSONResponse(
            {"detail": "请检查账号、模型名称、音色和密钥格式"},
            status_code=422,
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(HTTPException)
    async def failed(request, exc):
        return JSONResponse(
            {"detail": exc.detail},
            status_code=exc.status_code,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/health")
    async def health():
        return {"status": "ok", "calls": len(tasks)}

    async def current_call(request: Request):
        verify_gateway(request)
        try:
            return await asyncio.to_thread(request.app.state.voice_store.snapshot)
        except KeyUnavailable:
            return None

    @app.get("/support/voice/status")
    async def status(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        call = await current_call(request)
        return (
            {"enabled": True, "provider": provider(call)}
            if call
            else {"enabled": False}
        )

    @app.post("/support/voice/session")
    async def issue(
        body: TicketRequest,
        request: Request,
        response: Response,
    ):
        settings = request.app.state.settings
        call = await current_call(request)
        if call is None:
            raise HTTPException(503, "语音客服尚未开启")
        if body.expected_provider and body.expected_provider != provider(call):
            raise HTTPException(409, "语音服务商已切换，请重新确认")
        if len(tasks) >= settings.capacity:
            raise HTTPException(429, "当前语音客服繁忙")
        room_name = "call-" + secrets.token_hex(16)
        caller = "visitor-" + secrets.token_hex(12)
        joined = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(
            serve_room(
                settings,
                app.state.project,
                app.state.vad,
                room_name,
                caller,
                joined,
                make_model if call.config.mode == "duplex" else make_pipeline,
                call,
            )
        )
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        try:
            connected = await asyncio.wait_for(joined, timeout=10)
        except TimeoutError:
            # Let the native connect callback finish. A cancelled 'joined' future
            # makes serve_room disconnect immediately without starting a model.
            connected = False
        if not connected:
            raise HTTPException(503, "暂时无法建立通话")
        response.headers["Cache-Control"] = "no-store"
        return {
            "url": settings.public_url,
            "token": settings.token(room_name, caller),
            "agent": AGENT,
        }

    return app
