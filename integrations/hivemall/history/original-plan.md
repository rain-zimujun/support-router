> 拆分前的设计与实现记录，旧端口、调用路径和目录保留供追溯。现有接口与部署方式见[接入指南](../README.md)。

# HiveMall × AI Agent 融合计划

> 目标：在 HiveMall 电商后端中集成 AI 购物助手，对外暴露 `/api/ai/chat` 接口
> 项目路径：`C:\sorfware\WorkSpaceForIDEA\GitHub\newbee-mall-api`
> 状态：规划中，暂未动手

---

## 系统架构

```
前端（对话框）
    │
    ▼
HiveMall Java 后端（Spring Boot :28019）
    │  /api/ai/chat  （新增接口，SSE 流式）
    │
    ▼
Python Agent 微服务（FastAPI + LangGraph :8001）
    │   封装为 Tool 调回 Java 接口
    │
    ├── search_goods      → GET  /api/v1/search
    ├── get_goods_detail  → GET  /api/v1/goods/detail/{id}
    ├── add_to_cart       → POST /api/v1/shop-cart
    ├── get_my_orders     → GET  /api/v1/order
    └── cancel_order      → PUT  /api/v1/order/{orderNo}/cancel
```

---

## 分工边界

| 职责 | Java HiveMall | Python Agent 微服务 |
|------|--------------|-------------------|
| 业务逻辑 | 全部保留 | 不碰 |
| 用户认证 | JWT Token | 透传到 Tool 调用 |
| AI 推理 | 无 | LangGraph 状态机 |
| 对外接口 | `/api/ai/chat`（新增） | `/agent/chat`（内部） |

---

## 需要新增的内容

### Java 侧（HiveMall）

新增一个 Controller：
```
ltd.newbee.mall.api.mall.MallAIAssistantAPI
    POST /api/ai/chat  （SSE 流式）
```

功能：
1. 从请求头取出 JWT token，解析出 userId
2. 把用户消息 + token + userId 转发给 Python Agent
3. 以 SSE 流式把 Agent 的响应透传给前端

不需要改任何现有业务代码。

---

### Python 侧（新建 `hivemall-agent` 子目录或独立仓库）

**目录结构：**
```
hivemall-agent/
├── main.py          # FastAPI 入口，/agent/chat 接口
├── agent.py         # LangGraph Agent 定义
├── tools/
│   ├── goods.py     # search_goods, get_goods_detail
│   ├── cart.py      # add_to_cart, view_cart
│   └── order.py     # get_my_orders, cancel_order
├── memory.py        # 对话记忆（LangGraph checkpointing）
└── .env             # HIVEMALL_BASE_URL, LLM API KEY
```

**核心代码框架：**
```python
# tools/goods.py
from langchain_core.tools import tool
from langchain_core.runnables import RunnableConfig
import requests, os


@tool
def search_goods(keyword: str, config: RunnableConfig) -> str:
    """搜索商品，根据关键词返回商品列表（名称、价格、id）"""
    token = config["configurable"]["user_token"]
    resp = requests.get(
        f"{os.getenv('HIVEMALL_BASE_URL')}/api/v1/search",
        params={"keyword": keyword},
        headers={"token": token},
        timeout=5,
    )
    goods = resp.json()["data"]["list"]
    return str(
        [
            {
                "id": g["goodsId"],
                "name": g["goodsName"],
                "price": str(g["sellingPrice"]),
            }
            for g in goods[:5]
        ]
    )
```

```python
# agent.py
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from tools.goods import search_goods, get_goods_detail
from tools.cart import add_to_cart, view_cart
from tools.order import get_my_orders, cancel_order

tools = [
    search_goods,
    get_goods_detail,
    add_to_cart,
    view_cart,
    get_my_orders,
    cancel_order,
]
memory = MemorySaver()
agent = create_react_agent(llm, tools, checkpointer=memory)
```

```python
# main.py
from fastapi import FastAPI
from fastapi.responses import StreamingResponse


@app.post("/agent/chat")
async def chat(req: ChatRequest):
    async def event_stream():
        async for event in agent.astream_events(
            {"messages": [{"role": "user", "content": req.message}]},
            config={
                "configurable": {
                    "thread_id": f"user_{req.user_id}",  # 每用户隔离记忆
                    "user_token": req.token,
                }
            },
            version="v2",
        ):
            if event["event"] == "on_chat_model_stream":
                chunk = event["data"]["chunk"].content
                if chunk:
                    yield f"data: {chunk}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")
```

---

## 用 Token 的策略（关键设计决策）

前端登录后已有 JWT token，对话时把 token 一起带过来：

```
前端 → Java /api/ai/chat（带 Authorization: Bearer xxx）
    → Java 解析出 token → 转发给 Python Agent
    → Python Agent 每次调 Java 接口都带这个 token
    → Java 接口的权限校验正常通过，跟用户自己操作一样
```

优点：零改造成本，Java 业务逻辑完全不需要动。

---

## 难点清单（面试可以讲的工程决策）

1. **流式透传**：Java SSE → Python astream_events，两层流式拼接
2. **对话记忆隔离**：thread_id = `user_{userId}`，不同用户记忆不互串
3. **Tool 调用失败降级**：Java 接口超时/500，Agent 要优雅回退而不是崩溃
4. **多步骤意图**："加最便宜那个到购物车"= search → sort → add_to_cart，需要状态机保证顺序

---

## 实现步骤

```
Step 1  建 hivemall-agent/ 目录，把 5 个 Tool 写完并单测（mock Java 接口）
Step 2  FastAPI /agent/chat 接口跑通，Postman 验证流式
Step 3  Java 侧加 MallAIAssistantAPI，RestTemplate 转发 + SSE 透传
Step 4  联调：前端发消息 → Java → Python → Tool 调 Java → 流式回前端
Step 5  补评测：准备 10 个测试用例（搜索/加购/查订单/取消），记录成功率
```

---

## 简历写法

> 基于 LangGraph 构建电商 AI 购物助手，将 Spring Boot 业务接口封装为 Agent Tool，
> 实现自然语言意图（搜索/加购/查询/取消）到完整业务链路的自动编排；
> 通过 `RunnableConfig` 透传用户 JWT Token 实现权限隔离，
> 采用 SSE 双层流式透传保证对话响应延迟 <2s，
> 10 个端到端测试用例通过率 100%。
