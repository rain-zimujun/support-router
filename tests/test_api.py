import json
import os
import secrets
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from support_router.api import DEFAULT_DIR, Registry, create_app
from support_router.engine import Turn

KEYS = {project: secrets.token_urlsafe(24) for project in ("academy", "hivemall")}


def auth(project):
    return {"Authorization": f"Bearer {KEYS[project]}"}


@pytest.fixture()
def client():
    with TestClient(create_app(keys=KEYS)) as client:
        yield client


def test_no_unknown_project_or_cross_project_access(client):
    assert client.get("/health").json() == {"status": "ok"}
    for name, headers in [
        ("academy", {}),
        ("hivemall", auth("academy")),
        ("missing", auth("hivemall")),
    ]:
        r = client.post(f"/v1/projects/{name}/route", headers=headers, json={"text": "退款"})
        assert r.status_code == 401
        assert "退课" not in r.text and "售后" not in r.text
    with pytest.raises(ValueError):
        Registry(DEFAULT_DIR, {"hivemall": KEYS["academy"], "academy": KEYS["academy"]})
    with pytest.raises(ValueError):
        Registry(DEFAULT_DIR, {})
    with pytest.raises(ValueError):
        Registry(DEFAULT_DIR, {"../hivemall": KEYS["hivemall"]})


def test_request_schema_does_not_echo_message_or_credentials(client):
    path = "/v1/projects/hivemall/route"
    for body in [
        {"text": " "},
        {"text": "x" * 301},
        {"text": "退款", "token": "dummy-secret"},
        {"text": "退款", "project": "academy"},
        {"text": "退款", "user_id": 3},
    ]:
        r = client.post(path, headers=auth("hivemall"), json=body)
        assert r.status_code == 422
        assert "dummy-secret" not in r.text and "退款" not in r.text


def test_interleaved_turns(client):
    contexts = {}
    for project in ["academy", "hivemall"]:
        reply = client.post(
            f"/v1/projects/{project}/route", headers=auth(project), json={"text": "退款"}
        )
        assert reply.headers["cache-control"] == "no-store"
        assert reply.json()["project"] == project
        contexts[project] = reply.json()["context"]
    for project, expected in [("hivemall", "AFTERSALE"), ("academy", "DROP_PROGRESS")]:
        result = client.post(
            f"/v1/projects/{project}/route",
            headers=auth(project),
            json={"text": "查进度", "context": contexts[project]},
        ).json()
        assert result["intent"] == expected
        assert result["source"] == "followup"


def test_reload_is_per_project_and_invalid_revision_never_replaces_good_one(tmp_path: Path):
    for project in KEYS:
        shutil.copyfile(DEFAULT_DIR / f"{project}.json", tmp_path / f"{project}.json")
    registry = Registry(tmp_path, KEYS)
    mall, school = registry.routers["hivemall"], registry.routers["academy"]
    old_context = school.route(Turn(text="退款")).context
    file = tmp_path / "academy.json"
    data = json.loads(file.read_bytes())
    data["intents"]["WELCOME"]["reply"] = "你好，这里是更新后的课堂。"

    def rewrite(content):
        mtime = file.stat().st_mtime_ns + 2_000_000_000
        file.write_text(content, encoding="utf-8")
        os.utime(file, ns=(mtime, mtime))
        registry.reload_changed()
        assert registry.routers["hivemall"] is mall

    rewrite("invalid")
    assert registry.routers["academy"] is school
    rewrite(json.dumps(dict(data, project="other")))
    assert registry.routers["academy"] is school
    rewrite(json.dumps(data))
    refreshed = registry.routers["academy"]
    assert refreshed.route(Turn(text="你好")).reply == data["intents"]["WELCOME"]["reply"]
    assert refreshed.route(Turn(text="查进度", context=old_context)).kind == "fallback"
    assert refreshed.route(Turn(text="退款")).context != old_context
