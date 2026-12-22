"""Only pre-registered projects can be routed. A caller never selects a file path."""

import asyncio
import json
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Response, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import TypeAdapter

from .engine import Project, Result, Router, Turn

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "projects"
AUTH = HTTPBearer(auto_error=False)
LOG = logging.getLogger("uvicorn.error")


class Registry:
    def __init__(self, directory: Path, keys: dict[str, str]):
        self.keys = TypeAdapter(dict[Project, str]).validate_python(keys)
        if not keys or any(
            len(k) < 16 or not k.isascii() or not k.isprintable() or " " in k for k in keys.values()
        ):
            raise ValueError("请为每个项目配置独立的服务密钥，至少 16 个非空格 ASCII 字符")
        if len(set(keys.values())) != len(keys):
            raise ValueError("项目之间不能共用服务密钥")
        self.paths = {name: directory / f"{name}.json" for name in keys}
        self.routers = {name: Router.load(path) for name, path in self.paths.items()}
        self.stamps = {name: path.stat().st_mtime_ns for name, path in self.paths.items()}

    def reload_changed(self):
        for name, path in self.paths.items():
            try:
                stamp = path.stat().st_mtime_ns
                if self.stamps[name] == stamp:
                    continue
                self.stamps[name] = stamp
                updated = Router.load(path)
            except (OSError, ValueError, re.error, OverflowError, RecursionError) as exc:
                # Never print submitted text, credentials, or a full private knowledge file.
                LOG.warning("Project %s kept previous revision (%s)", name, type(exc).__name__)
                continue
            self.routers[name] = updated
            LOG.info("Loaded project %s revision %s", name, updated.revision)

    def authorized(self, name: str, bearer: HTTPAuthorizationCredentials | None) -> Router:
        key = self.keys.get(name)
        if (
            not key
            or not bearer
            or not secrets.compare_digest(key.encode(), bearer.credentials.encode())
        ):
            raise HTTPException(401, "项目凭证无效", headers={"WWW-Authenticate": "Bearer"})
        return self.routers[name]


async def _watch(registry: Registry):
    while True:
        await asyncio.sleep(1)
        await asyncio.to_thread(registry.reload_changed)


def create_app(
    directory: Path | None = None, keys: dict[str, str] | None = None, watch: bool = False
):
    if keys is None:
        keys = json.loads(os.getenv("SUPPORT_PROJECT_KEYS", "{}"))
    registry = Registry(directory or Path(os.getenv("SUPPORT_PROJECT_DIR", DEFAULT_DIR)), keys)

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(_watch(registry)) if watch else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="Support Router", version="1.0.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        return JSONResponse(status_code=422, content={"detail": "请检查请求字段和消息长度"})

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/v1/projects/{project}/route", response_model=Result)
    async def route(
        project: str,
        turn: Turn,
        response: Response,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Security(AUTH)],
    ):
        response.headers["Cache-Control"] = "no-store"
        return registry.authorized(project, bearer).route(turn)

    return app
