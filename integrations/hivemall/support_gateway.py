"""HiveMall adapter to an independently deployed support-router.

Can be mounted in the shopping agent or run alone without Redis or a model.
"""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class SupportTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=300)
    context: str | None = Field(
        default=None, pattern=r"^hivemall/[a-z0-9]{1,32}/[A-Za-z][A-Za-z0-9._-]{0,63}$"
    )


class SupportResult(BaseModel):
    project: Literal["hivemall"]
    revision: str = Field(pattern=r"^[a-z0-9]{1,32}$")
    intent: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9._-]{0,63}$")
    kind: Literal["answer", "clarify", "action", "fallback"]
    reply: str = Field(min_length=1, max_length=600, pattern=r"^[^\r\n]+$")
    action: (
        Literal[
            "order.status",
            "product.summary",
            "handoff",
            "order.cancel_guide",
            "cart.guide",
            "checkout.guide",
        ]
        | None
    )
    options: list[str] = Field(max_length=8)
    context: str | None = Field(max_length=160)


class RouterUnavailable(Exception):
    pass


def _redact(text: str) -> str:
    text = re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "[邮箱]", text, flags=re.ASCII)
    text = re.sub(r"(?:HM)?\d(?:[ -]?\d){6,}", "[号码]", text, flags=re.IGNORECASE)
    return text


def make_client() -> httpx.AsyncClient | None:
    base = os.getenv("SUPPORT_ROUTER_URL", "").strip()
    key = os.getenv("SUPPORT_ROUTER_KEY", "").strip()
    if not base and not key:
        return None
    if not base or not key:
        raise ValueError("请同时配置 SUPPORT_ROUTER_URL 与 SUPPORT_ROUTER_KEY")
    return httpx.AsyncClient(
        base_url=base.rstrip("/") + "/",
        headers={"Authorization": f"Bearer {key}"},
        timeout=httpx.Timeout(0.65, connect=0.35),
        trust_env=False,
        follow_redirects=False,
    )


@asynccontextmanager
async def _lifespan(app: FastAPI):
    client = make_client()
    app.state.support = client
    try:
        yield
    finally:
        if client is not None:
            await client.aclose()


async def route_turn(client: httpx.AsyncClient, turn: SupportTurn) -> SupportResult:
    # Never forward the login token, browser cookies, user identity, or order object.
    payload = {"text": _redact(turn.text), "context": turn.context}
    try:
        response = await asyncio.wait_for(
            client.post("v1/projects/hivemall/route", json=payload), timeout=0.85
        )
        response.raise_for_status()
        result = SupportResult.model_validate_json(response.content)
        if (result.kind == "action") != bool(result.action):
            raise RouterUnavailable()
        if (
            result.context
            and result.context != f"hivemall/{result.revision}/{result.intent}"
        ):
            raise RouterUnavailable()
        if result.reply.startswith(("[CONFIRM]", "[DONE]")):
            raise RouterUnavailable()
        return result
    except (TimeoutError, httpx.HTTPError, ValidationError) as exc:
        raise RouterUnavailable() from exc


router = APIRouter(lifespan=_lifespan)


@router.post("/support/route", response_model=SupportResult)
async def route(turn: SupportTurn, request: Request, response: Response):
    client = request.app.state.support
    if client is None:
        raise HTTPException(503, "智能客服尚未配置")
    response.headers["Cache-Control"] = "no-store"
    try:
        return await route_turn(client, turn)
    except RouterUnavailable as exc:
        raise HTTPException(503, "智能客服暂时无法连接，请稍后再试") from exc


app = FastAPI(title="HiveMall support gateway")
app.include_router(router)
