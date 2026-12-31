import json
import os
import secrets
from contextlib import AsyncExitStack, asynccontextmanager

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.redis.aio import AsyncRedisSaver
from langgraph.types import Command
from pydantic import BaseModel, Field, StrictBool

from .agent.graph import create_agent
from .agent.voice import router as voice_agent
from .agent.voice_faq import router as voice_faq
from .support_gateway import RouterUnavailable, SupportTurn, route_turn
from .support_gateway import router as support_router

# 用一个普通 dict 装 agent / checkpointer，而不是模块级全局变量，
# 方便在 lifespan 里显式控制它们的创建和销毁时机。
_state: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.getenv("AGENT_REQUIRE_KEY") == "1" and not os.getenv("AGENT_SERVICE_KEY"):
        raise ValueError("Set AGENT_SERVICE_KEY before serving the shopping agent")
    backend = os.getenv("AGENT_CHECKPOINT", "redis")
    async with AsyncExitStack() as stack:
        if backend == "memory":
            checkpointer = InMemorySaver()
        elif backend == "redis":
            redis_url = os.getenv("AGENT_REDIS_URL", "redis://localhost:6380/1")
            checkpointer = await stack.enter_async_context(
                AsyncRedisSaver.from_conn_string(redis_url)
            )
            await checkpointer.asetup()
        else:
            raise ValueError("AGENT_CHECKPOINT must be redis or memory")
        try:
            _state["checkpointer"] = checkpointer
            _state["agent"] = create_agent(checkpointer)
            app.state.voice_graph = _state["agent"].copy({"checkpointer": False})
            yield
        finally:
            app.state.voice_graph = None
            _state.clear()


app = FastAPI(title="HiveMall AI Assistant", lifespan=lifespan)
app.include_router(support_router)
app.include_router(voice_faq)
app.include_router(voice_agent)


def require_service(x_agent_key: str | None = Header(default=None)):
    """购物助手只供可信业务服务调用，网页网关不携带此凭证。"""
    key = os.getenv("AGENT_SERVICE_KEY")
    if key and not secrets.compare_digest(key.encode(), (x_agent_key or "").encode()):
        raise HTTPException(401, "购物助手服务凭证无效")


class Identity(BaseModel):
    user_id: int = Field(gt=0)
    token: str = Field(min_length=1, max_length=4096)


class ChatRequest(Identity):
    message: str = Field(min_length=1, max_length=300)


class ConfirmRequest(Identity):
    approved: StrictBool


def _config_for(user_id: int, token: str) -> dict:
    return {
        "configurable": {
            "thread_id": f"user_{user_id}",
            "user_token": token,
        }
    }


def _pending(state):
    return next(
        (
            item.value
            for task in state.tasks
            for item in getattr(task, "interrupts", ())
        ),
        None,
    )


def _confirm_event(payload):
    return f"data: [CONFIRM] {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _chat_stream(message: str, config: dict):
    """只在新提问时分流。确认恢复不经过分类器，避免聊天文本变成授权。"""
    agent = _state["agent"]
    state = await agent.aget_state(config)
    pending = _pending(state)
    if pending is not None:
        # 普通消息不能覆盖未完成的工具调用，也不能代替明确的同意或拒绝。
        yield "data: 上一项操作还没有执行，请先在确认框里选择确认或拒绝。\n\n"
        yield _confirm_event(pending)
        return

    client = getattr(app.state, "support", None)
    if client is not None:
        messages = state.values.get("messages", [])
        last = messages[-1] if messages else None
        previous = (
            last.response_metadata.get("support_context")
            if isinstance(last, AIMessage)
            else None
        )
        if not 0 < len(message.strip()) <= 300:
            yield "data: 请用 1 到 300 个字描述一个问题。\n\n"
            yield "data: [DONE]\n\n"
            return
        try:
            result = await route_turn(
                client, SupportTurn(text=message, context=previous)
            )
        except RouterUnavailable:
            # 无法判断否定和改口时，绝不自动切到可写购物工具。
            yield "data: 客服暂时无法核对你的意图，请稍后再试。本轮没有执行任何操作。\n\n"
            yield "data: [DONE]\n\n"
            return
        if (
            result.kind in {"answer", "clarify"}
            or result.action == "handoff"
            or (result.intent == "CLARIFY" and result.context)
        ):
            # 写回当前线程，下一轮只带主题标记。服务端建议动作不能触发工具。
            await agent.aupdate_state(
                config,
                {
                    "messages": [
                        HumanMessage(content=message),
                        AIMessage(
                            content=result.reply,
                            response_metadata={"support_context": result.context},
                        ),
                    ]
                },
                as_node="model",
            )
            yield f"data: {result.reply}\n\n"
            yield "data: [DONE]\n\n"
            return

    async for event in _stream(
        {"messages": [{"role": "user", "content": message}]}, config
    ):
        yield event


async def _stream(graph_input, config: dict):
    """
    共享的 SSE 生成逻辑，/agent/chat（首次提问）和 /agent/confirm（二次确认后续跑）都复用它：
    1. 跑 astream_events，把 LLM 输出的 token 逐个吐给前端
    2. 循环结束后检查图是否因为写操作（加购物车/取消订单）调用了 interrupt() 而暂停
       - 暂停：发一条 [CONFIRM] 事件（带结构化的确认信息），前端据此弹确认框，
         等用户选择后调 /agent/confirm 传 approved 续跑
       - 没暂停：发 [DONE]，本轮对话结束
    """
    agent = _state["agent"]
    async for event in agent.astream_events(graph_input, config=config, version="v2"):
        if event["event"] == "on_chat_model_stream":
            chunk = event["data"]["chunk"].content
            if chunk:
                yield f"data: {chunk}\n\n"

    state = await agent.aget_state(config)
    pending = _pending(state)
    if pending is not None:
        yield _confirm_event(pending)
    else:
        yield "data: [DONE]\n\n"


@app.post("/agent/chat", dependencies=[Depends(require_service)])
async def chat(req: ChatRequest):
    config = _config_for(req.user_id, req.token)
    return StreamingResponse(
        _chat_stream(req.message, config), media_type="text/event-stream"
    )


@app.post("/agent/confirm", dependencies=[Depends(require_service)])
async def confirm(req: ConfirmRequest):
    """
    用户对 [CONFIRM] 事件里的写操作做出选择后调用本接口续跑 Agent。
    同一个 thread_id 下，checkpointer 里保存着暂停时的完整状态，
    Command(resume=...) 会把 approved 的值原样传回给 Tool 里等待结果的那次 interrupt() 调用。
    """
    config = _config_for(req.user_id, req.token)
    if _pending(await _state["agent"].aget_state(config)) is None:
        raise HTTPException(409, "当前没有待确认操作")
    graph_input = Command(resume=req.approved)
    return StreamingResponse(
        _stream(graph_input, config), media_type="text/event-stream"
    )


@app.delete("/agent/history/{user_id}", dependencies=[Depends(require_service)])
async def clear_history(user_id: int):
    thread_id = f"user_{user_id}"
    checkpointer = _state.get("checkpointer")
    if checkpointer is not None:
        await checkpointer.adelete_thread(thread_id)
    return {"status": "ok"}


@app.get("/health")
def health():
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("AGENT_PORT", "8001")))
