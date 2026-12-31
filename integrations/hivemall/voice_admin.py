"""HiveMall administrator authentication; never use a visitor's mall session."""

import asyncio
import os
import re
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from support_voice.configuration import KeyUnavailable, MissingKey, StaleConfig, Update
from support_voice.server import verify_gateway

from .voice_client import agent_link

PATH = "/support/voice/admin"
COOKIE = "hm_voice_admin"
TOKEN = re.compile(r"^[a-zA-Z0-9_-]{32}$")


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    userName: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$")
    passwordMd5: str = Field(pattern=r"^[0-9a-fA-F]{32}$", repr=False)


def address():
    url = os.getenv("HIVEMALL_BASE_URL", "").strip().rstrip("/")
    base = urlsplit(url)
    if (
        base.scheme not in {"http", "https"}
        or not base.hostname
        or base.username is not None
        or base.query
        or base.fragment
    ):
        raise HTTPException(503, "语音服务未配置商城管理接口")
    return url + "/manage-api/v1/"


async def check_browser(request: Request, response: Response):
    verify_gateway(request)
    if request.headers.get("x-voice-admin") != "1":
        raise HTTPException(403, "管理请求未授权")
    response.headers["Cache-Control"] = "no-store"
    address()


router = APIRouter(prefix=PATH, dependencies=[Depends(check_browser)])


async def mall(
    method: str, endpoint: str, *, token: str | None = None, login: Login | None = None
):
    # A fresh client deliberately discards the Java service's Set-Cookie. Refresh
    # cookies must never cross between administrators or replace a shopper login.
    try:
        async with httpx.AsyncClient(
            base_url=address(),
            timeout=4,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            result = await client.request(
                method,
                endpoint,
                headers={"token": token} if token else {},
                json=login.model_dump() if login else None,
            )
        if result.status_code in (401, 403):
            raise HTTPException(401, "请使用商城管理员账号登录")
        result.raise_for_status()
        payload = result.json()
        if not isinstance(payload, dict):
            raise TypeError
    except (httpx.HTTPError, TypeError, ValueError):
        raise HTTPException(503, "暂时无法连接商城管理接口") from None
    if payload.get("resultCode") != 200:
        raise HTTPException(
            401, "管理员账号或密码不正确" if login else "管理员登录已过期，请重新登录"
        )
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


async def profile(token: str):
    if not TOKEN.fullmatch(token):
        raise HTTPException(401, "请先登录管理后台")
    data = await mall("GET", "adminUser/profile", token=token)
    name = data.get("loginUserName")
    admin_id = data.get("adminUserId")
    if (
        not isinstance(name, str)
        or not name.strip()
        or type(admin_id) is not int
        or admin_id <= 0
        or data.get("locked") != 0
    ):
        raise HTTPException(403, "当前账号没有管理权限")
    return name


async def admin(request: Request):
    return await profile(request.cookies.get(COOKIE, ""))


Admin = Annotated[str, Depends(admin)]


@router.post("/login")
async def login(body: Login, request: Request, response: Response):
    data = await mall("POST", "adminUser/login", login=body)
    token = data.get("accessToken")
    if not isinstance(token, str):
        raise HTTPException(401, "登录失败，请检查管理员账号")
    name = await profile(token)
    response.set_cookie(
        COOKIE,
        token,
        httponly=True,
        samesite="strict",
        path=PATH,
        secure=os.getenv("VOICE_ADMIN_INSECURE_LOCAL") != "1",
    )
    return {"admin": name}


@router.post("/logout")
async def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE, "")
    response.delete_cookie(
        COOKIE,
        path=PATH,
        httponly=True,
        samesite="strict",
        secure=os.getenv("VOICE_ADMIN_INSECURE_LOCAL") != "1",
    )
    revoked = False
    if TOKEN.fullmatch(token):
        try:
            await mall("DELETE", "logout", token=token)
            revoked = True
        except HTTPException:
            pass  # Always clear this browser's session even if the mall is offline.
    return {"revoked": revoked}


@router.get("/config")
async def get_config(request: Request, name: Admin):
    engine = request.app.state.voice_store
    return settings(name, await asyncio.to_thread(engine.public))


def settings(name: str, public: dict):
    return {
        "admin": name,
        "delegation": "agent" if agent_link() else "router",
        **public,
    }


@router.put("/config")
async def put_config(change: Update, request: Request, name: Admin):
    engine = request.app.state.voice_store
    try:
        public = await asyncio.to_thread(engine.save, change)
    except StaleConfig:
        raise HTTPException(409, "配置已在其他窗口更新，请重新加载后再修改") from None
    except MissingKey:
        raise HTTPException(422, "请先配置当前方案的 API 密钥") from None
    except KeyUnavailable:
        raise HTTPException(
            422, "密钥无法读写，请检查服务端加密配置或重新填写"
        ) from None
    return settings(name, public)
