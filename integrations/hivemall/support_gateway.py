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
            "product.search",
            "cart.view",
            "handoff",
            "order.cancel_guide",
            "cart.guide",
            "checkout.guide",
        ]
        | None
    )
    options: list[str] = Field(max_length=8)
    context: str | None = Field(max_length=160)
    keyword: str | None = Field(default=None, max_length=32)


class RouterUnavailable(Exception):
    pass


_ACTION_INTENTS = {
    "order.status": "STATUS",
    "cart.view": "CART_VIEW",
    "product.summary": "PRODUCT",
    "product.search": "PRODUCT_SEARCH",
    "handoff": "HANDOFF",
}


def _redact(text: str) -> str:
    text = re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "[邮箱]", text, flags=re.ASCII)
    text = re.sub(r"(?:HM)?\d(?:[ -]?\d){6,}", "[号码]", text, flags=re.IGNORECASE)
    return text


_SEARCH = re.compile(
    r"(?:小蜂[，, ]*)?(?:请|麻烦|给我|帮我|能不能|可以|我想|帮忙){0,4}"
    r"(?:搜(?:索|一搜|一下|下)?|找一?下)(?:一下)?[ ]*"
    r"(?P<keyword>[\w][\w +.-]{1,31}?)(?:吗|吧|呢|嘛)?[。.!！?？]*"
)
_QUALIFIER = re.compile(
    r"条件|推荐|更|比较|便宜|贵|元|块钱|价格|多少钱|以内|以下|以上|左右|最好|适合|"
    r"不要|不想|别|取消|退款|查询|我的|订单|密码|电话|地址|付款|购物车|"
    r"然后|或者|以及|但是|有没有|几款|一[件款台双个副]|那[个款件]|这[个款件]|的$"
)


def search_keyword(text: str) -> str | None:
    """Only extract an explicit, simple search. Keep comparisons and filters intact."""
    hit = _SEARCH.fullmatch(text)
    if not hit:
        return None
    keyword = hit["keyword"].strip()
    if len(keyword) < 2 or _QUALIFIER.search(keyword) or _redact(keyword) != keyword:
        return None
    return keyword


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
            result.action in _ACTION_INTENTS
            and result.intent != _ACTION_INTENTS[result.action]
        ):
            raise RouterUnavailable()
        if result.context is not None:
            # Only the current intent and an optional bounded topic label.
            expected = f"hivemall/{result.revision}/{result.intent}"
            if len(result.context.rsplit("/", 1)[-1]) > 64 or not re.fullmatch(
                re.escape(expected) + r"(?:\.[a-z][a-z0-9_]{0,23})?", result.context
            ):
                raise RouterUnavailable()
        if result.reply.startswith(("[CONFIRM]", "[DONE]")):
            raise RouterUnavailable()
        # Never accept a tool argument from a generated reply or the remote project.
        result.keyword = (
            search_keyword(payload["text"])
            if result.action == "product.search"
            else None
        )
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
