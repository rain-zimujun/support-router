"""No API keys, network services or shopping actions are needed for this suite."""

import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from integrations.hivemall.agent import voice_faq


@pytest.fixture
def api(monkeypatch):
    app = FastAPI()
    app.include_router(voice_faq.router)
    monkeypatch.delenv("AGENT_SERVICE_KEY", raising=False)
    key = secrets.token_urlsafe(32)
    monkeypatch.setenv("VOICE_SPECIALIST_KEY", key)
    kb = app.state.voice_kb = voice_faq.load_kb()
    app.state.voice_llm = AsyncMock()
    with TestClient(app, headers={"X-Voice-Specialist-Key": key}) as client:
        yield (
            client,
            {"message": "联系 13912340000 或 a@b.com", "revision": kb.revision},
        )


def test_specialist_does_not_accept_shopping_credentials(api, monkeypatch):
    client, data = api
    url = "/agent/voice-answer"
    assert (
        client.post(
            url, headers={"X-Voice-Specialist-Key": "wrong"}, json=data
        ).status_code
        == 403
    )
    for key in ("user_id", "token", "tools", "order", "approved"):
        assert client.post(url, json={**data, key: "forbidden"}).status_code == 422
    assert client.post(url, json={**data, "revision": "0" * 12}).json() == {
        "answer": None
    }
    monkeypatch.setenv("AGENT_SERVICE_KEY", client.headers["X-Voice-Specialist-Key"])
    assert client.post(url, json=data).status_code == 503
    monkeypatch.delenv("VOICE_SPECIALIST_KEY")
    assert client.post(url, json=data).status_code == 503
    client.app.state.voice_llm.ainvoke.assert_not_awaited()


def test_specialist_only_returns_published_faq(api):
    client, data = api
    call = client.app.state.voice_llm.ainvoke
    call.return_value = SimpleNamespace(content='["ADDRESS","AFTERSALE"]')
    result = client.post("/agent/voice-answer", json=data)
    assert result.headers["cache-control"] == "no-store"
    choices = client.app.state.voice_kb.spec.intents
    assert (
        result.json()["answer"] == choices["ADDRESS"].reply + choices["AFTERSALE"].reply
    )
    assert call.await_args.args[0][1] == ("human", "联系 [号码] 或 [邮箱]")


def test_specialist_refreshes_when_deployed_knowledge_changes(api, monkeypatch):
    client, data = api
    published = client.app.state.voice_kb
    client.app.state.voice_kb = SimpleNamespace(revision="stale")
    monkeypatch.setattr(voice_faq, "load_kb", lambda: published)
    client.app.state.voice_llm.ainvoke.return_value = SimpleNamespace(
        content='["ADDRESS"]'
    )
    result = client.post("/agent/voice-answer", json=data)
    assert result.json()["answer"] == published.spec.intents["ADDRESS"].reply


@pytest.mark.parametrize(
    "content",
    [
        "退款已经到账",
        '["CANCEL_REQUEST"]',
        '["ADDRESS","UNKNOWN"]',
        '["STOP"]',
        "[]",
        "{}",
        '[["ADDRESS"]]',
        '["ADDRESS","MISSING","ORDER_GUIDE"]',
        None,
        TimeoutError(),
    ],
)
def test_refuses_unknown_actions_free_text_and_errors(api, content):
    client, data = api
    call = client.app.state.voice_llm.ainvoke
    if isinstance(content, Exception):
        call.side_effect = content
    else:
        call.return_value = SimpleNamespace(content=content)
    assert client.post("/agent/voice-answer", json=data).json() == {"answer": None}
