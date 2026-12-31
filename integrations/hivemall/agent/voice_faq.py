"""Optional semantic fallback. There is no path to a shopping tool or chat history."""

import asyncio
import os
import secrets

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from support_router.engine import Router

from ..faq_selection import load_kb, options, validated_reply
from ..support_gateway import _redact
from .graph import create_model

router = APIRouter()


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=300)
    revision: str = Field(pattern=r"^[a-f0-9]{12}$")


async def select_answer(model, kb: Router, text: str) -> str | None:
    choices, instructions = options(kb)
    async with asyncio.timeout(7):
        response = await model.ainvoke(
            [("system", instructions), ("human", _redact(text))]
        )
    return validated_reply(choices, response.content)


@router.post("/agent/voice-answer")
async def voice_answer(
    body: Question,
    request: Request,
    response: Response,
    x_voice_specialist_key: str | None = Header(default=None),
):
    key = os.getenv("VOICE_SPECIALIST_KEY", "")
    if len(key.strip()) < 24 or key == os.getenv("AGENT_SERVICE_KEY"):
        raise HTTPException(503, "尚未配置只读咨询")
    if not secrets.compare_digest(
        key.encode(), (x_voice_specialist_key or "").encode()
    ):
        raise HTTPException(403, "只读咨询未授权")
    response.headers["Cache-Control"] = "no-store"
    state = request.app.state
    try:
        kb = getattr(state, "voice_kb", None)
        if kb is None or kb.revision != body.revision:
            kb = state.voice_kb = await asyncio.to_thread(load_kb)
        if body.revision != kb.revision:
            return {"answer": None}
        if not hasattr(state, "voice_llm"):
            state.voice_llm = create_model(streaming=False)
        answer = await select_answer(state.voice_llm, kb, body.message)
    except Exception:  # noqa: BLE001 - model vendors can raise their own exceptions
        # A failed retrieval must leave the caller's original clarification intact.
        answer = None
    return {"answer": answer}
