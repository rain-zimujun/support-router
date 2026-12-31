"""The config boundary is independent of LiveKit and billable model endpoints."""

import asyncio
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import ValidationError

from integrations.hivemall import voice_admin
from support_voice import server
from support_voice.configuration import (
    Duplex,
    KeyUnavailable,
    Pipeline,
    StaleConfig,
    Update,
    VoiceConfig,
    VoiceStore,
)

URL = "/support/voice/admin"
CONFIG = URL + "/config"
TICKET = "/support/voice/session"
STATUS = "/support/voice/status"


@pytest.fixture
def site(monkeypatch, tmp_path):
    gateway = secrets.token_urlsafe(32)
    token = secrets.token_hex(16)
    refresh = secrets.token_hex(16)
    state = {"active": False, "locked": 0, "requests": [], "calls": [], "token": token}
    for key in (
        "VOICE_OPENAI_API_KEY",
        "VOICE_PIPELINE_API_KEY",
        "VOICE_ADMIN_INSECURE_LOCAL",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in {
        "LIVEKIT_URL": "ws://127.0.0.1:7880",
        "LIVEKIT_API_KEY": secrets.token_hex(10),
        "LIVEKIT_API_SECRET": secrets.token_hex(32),
        "VOICE_GATEWAY_KEY": gateway,
        "VOICE_CONFIG_KEY": Fernet.generate_key().decode(),
        "VOICE_CONFIG_PATH": str(tmp_path / "voice.db"),
        "HIVEMALL_BASE_URL": "https://mall.example.org",
    }.items():
        monkeypatch.setenv(key, value)

    @asynccontextmanager
    async def project():
        yield object()

    async def room(settings, factory, vad, name, caller, joined, builder, call):
        state["calls"].append((builder, call))
        joined.set_result(True)
        await asyncio.Event().wait()

    def java(req: httpx.Request):
        assert req.url.host == "mall.example.org"
        assert "cookie" not in req.headers and "authorization" not in req.headers
        assert "x-voice-key" not in req.headers
        state["requests"].append((req.method, req.url.path))
        if state.get("offline"):
            raise httpx.ConnectError("down")
        if req.url.path == "/manage-api/v1/adminUser/login":
            if json.loads(req.content) == {
                "userName": "admin",
                "passwordMd5": "d" * 32,
            }:
                state["active"] = True
                return httpx.Response(
                    200,
                    headers={"set-cookie": "refreshToken=" + refresh},
                    json={
                        "resultCode": 200,
                        "data": {"accessToken": token, "refreshToken": refresh},
                    },
                )
        elif req.headers.get("token") == token and state["active"]:
            if req.url.path == "/manage-api/v1/logout" and req.method == "DELETE":
                state["active"] = False
                return httpx.Response(200, json={"resultCode": 200})
            assert req.url.path == "/manage-api/v1/adminUser/profile"
            return httpx.Response(
                200,
                json={
                    "resultCode": 200,
                    "data": {
                        "adminUserId": 5,
                        "loginUserName": "admin",
                        "locked": state["locked"],
                    },
                },
            )
        return httpx.Response(200, json={"resultCode": 419})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        voice_admin.httpx,
        "AsyncClient",
        lambda **kw: original(**kw, transport=httpx.MockTransport(java)),
    )
    monkeypatch.setattr(server.silero.VAD, "load", lambda: None)
    monkeypatch.setattr(server, "serve_room", room)
    app = server.create_app(project)
    app.include_router(voice_admin.router)
    with TestClient(app, base_url="https://site.test") as client:
        client.headers.update({"X-Voice-Key": gateway, "X-Voice-Admin": "1"})
        yield client, state


def auth(c):
    result = c.post(URL + "/login", json={"userName": "admin", "passwordMd5": "d" * 32})
    assert result.json() == {"admin": "admin"}
    cookie = result.headers["set-cookie"].lower()
    assert all(
        word in cookie
        for word in ("httponly", "secure", "samesite=strict", "path=" + URL)
    )
    assert "refreshtoken" not in cookie
    return c.get(CONFIG).json()


def payload(current, **overrides):
    return {"version": current["version"], "config": {**current["config"], **overrides}}


def test_separate_gateway_admin_and_visitor(site):
    c, java = site
    for header in ("X-Voice-Key", "X-Voice-Admin"):
        assert c.get(CONFIG, headers={header: "bad"}).status_code == 403
    assert c.get(STATUS, headers={"X-Voice-Key": "bad"}).status_code == 403
    assert c.get(CONFIG, headers={"token": "f" * 32}).status_code == 401
    assert not java["requests"]
    assert (
        c.post(
            URL + "/login", json={"userName": "admin", "passwordMd5": "0" * 32}
        ).status_code
        == 401
    )
    assert c.get(STATUS).json() == {"enabled": False}
    assert c.post(TICKET, json={}).status_code == 503
    current = auth(c)
    assert c.put(CONFIG, json=payload(current, enabled=True)).status_code == 422
    java["locked"] = 1
    assert c.get(CONFIG).status_code == 403
    assert c.put(CONFIG, json=payload(current)).status_code == 403
    java["locked"] = 0
    java["offline"] = True
    assert c.get(CONFIG).status_code == 503
    java["offline"] = False
    java["active"] = False
    assert c.put(CONFIG, json=payload(current)).status_code == 401
    auth(c)
    assert c.post(URL + "/logout").json()["revoked"]
    assert not java["active"] and not c.cookies
    assert c.get(CONFIG).status_code == 401


def test_keys_encrypted_without_echo_and_active_call_is_pinned(site):
    c, java = site
    first = auth(c)
    dkey, pkey = (secrets.token_urlsafe(30) for _ in range(2))
    initial = payload(first, enabled=True)
    initial["keys"] = {"duplex": dkey, "pipeline": pkey}
    saved = c.put(CONFIG, json=initial)
    assert saved.status_code == 200
    assert saved.headers["cache-control"] == "no-store"
    assert saved.json()["sources"] == {"duplex": "saved", "pipeline": "saved"}
    assert c.get(STATUS).json() == {"enabled": True, "provider": "openai"}
    assert c.post(TICKET, json={"expected_provider": "siliconflow"}).status_code == 409
    assert c.post(TICKET, json={}).status_code == 200
    assert c.put(CONFIG, json=initial).status_code == 409
    updated = c.put(CONFIG, json=payload(saved.json(), mode="pipeline"))
    assert c.get(STATUS).json() == {"enabled": True, "provider": "siliconflow"}
    assert c.post(TICKET, json={"expected_provider": "openai"}).status_code == 409
    assert c.post(TICKET, json={"expected_provider": "siliconflow"}).status_code == 200
    for r in (saved, updated, c.get(CONFIG), c.get(STATUS), c.get("/health")):
        assert dkey not in r.text and pkey not in r.text and java["token"] not in r.text
    storage = c.app.state.voice_store.path.read_bytes()
    assert dkey.encode() not in storage and pkey.encode() not in storage
    remove = payload(updated.json())
    remove["keys"] = {"pipeline": None}
    assert c.put(CONFIG, json=remove).status_code == 422
    remove["config"]["enabled"] = False
    assert c.put(CONFIG, json=remove).json()["sources"]["pipeline"] == "empty"
    assert c.post(TICKET, json={}).status_code == 503
    assert len(java["calls"]) == 2
    (make1, live), (make2, flow) = java["calls"]
    assert make1 is server.live_model and make2 is server.PipelineModel
    assert live.key == dkey and live.version == 1 and live.config.mode == "duplex"
    assert flow.key == pkey and flow.version == 2 and flow.config.mode == "pipeline"
    assert live.config.enabled and flow.config.enabled
    assert c.get("/health").json()["calls"] == 2


def test_reject_invalid_params_and_mask_request_bodies(site):
    c, _ = site
    base = auth(c)
    secret = "sk-" + secrets.token_hex(18)
    for bad in (
        {"mode": "random"},
        {"enabled": 1},
        {"duplex": {"model": secret}},
        {"pipeline": {"asr": "https://untrusted.local/"}},
        {"pipeline": {"voice": "bogus"}},
        {"duplex": {"backend": "sk-secret"}},
        {"duplex": {"model": "gpt-live-transcribe"}},
        {"pipeline": {"llm": "a\nb"}},
        {"pipeline": {"base_url": secret}},
        {"tools": ["checkout"]},
    ):
        change = payload(base, **bad)
        change["keys"] = {"duplex": secret}
        response = c.put(CONFIG, json=change)
        assert response.status_code == 422
        assert secret not in response.text
    for key in ("abc", " " * 40, "aa\r\nbb" * 5, "不是密钥" * 10):
        assert (
            c.put(CONFIG, json={**payload(base), "keys": {"duplex": key}}).status_code
            == 422
        )
    assert c.get(CONFIG).json()["version"] == 0


def test_reopens_and_does_not_fall_back_on_lost_encryption_key(tmp_path):
    path = tmp_path / "private" / "voice.db"
    config = VoiceConfig(
        mode="duplex", enabled=True, duplex=Duplex(), pipeline=Pipeline()
    )
    env = {"duplex": secrets.token_hex(16), "pipeline": ""}
    key = Fernet.generate_key().decode()
    store = VoiceStore(path, config, env, key)
    new = secrets.token_urlsafe(26)
    change = Update(config=config, version=0, keys={"duplex": new})
    assert new not in repr(change)
    store.save(change)
    assert VoiceStore(path, config, env, key).snapshot().key == new
    for wrong in ("", Fernet.generate_key().decode()):
        other = VoiceStore(path, config, env, wrong)
        assert other.public()["sources"]["duplex"] == "locked"
        with pytest.raises(KeyUnavailable):
            other.snapshot()
    restored = store.save(Update(config=config, version=1, keys={"duplex": None}))
    assert restored["sources"]["duplex"] == "environment"
    assert store.snapshot().key == env["duplex"]
    no_box = VoiceStore(path, config, env, "")
    with pytest.raises(KeyUnavailable):
        no_box.save(Update(config=config, version=2, keys={"pipeline": new}))
    assert no_box.public()["version"] == 2


def test_two_editors_cannot_overwrite_each_other(tmp_path):
    config = VoiceConfig(
        mode="duplex", enabled=False, duplex=Duplex(), pipeline=Pipeline()
    )
    store = VoiceStore(
        tmp_path / "voice.db", config, {"duplex": "", "pipeline": ""}, ""
    )

    def write(value):
        try:
            store.save(
                Update(version=0, config=config.model_copy(update={"mode": value}))
            )
        except StaleConfig:
            return "stale"
        return value

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(write, ["duplex", "pipeline"]))
    assert results.count("stale") == 1
    assert store.public()["config"]["mode"] in results
    with pytest.raises(ValidationError):
        config.enabled = True
