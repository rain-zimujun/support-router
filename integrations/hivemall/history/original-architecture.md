> 拆分前的设计与实现记录，旧端口、调用路径和目录保留供追溯。现有接口与部署方式见[接入指南](../README.md)。

# Python Agent 架构文档

## 整体架构

```
前端（Vue3 :8080）
    │
    │  POST /agent/chat（SSE 流式）
    │  DELETE /agent/history/{user_id}
    ▼
Python Agent 微服务（FastAPI + LangGraph :8001）
    │
    │  HTTP + 用户 JWT Token
    ▼
HiveMall Java 后端（Spring Boot :28019）
    │
    ▼
MySQL + Redis
```

## LangGraph 图结构

```
     ┌─────────────┐
     │  __start__  │  ← 接收用户消息
     └──────┬──────┘
            │
            ▼
     ┌─────────────┐
 ┌──→│    agent    │  ← LLM 推理（DeepSeek / OpenAI）
 │   └──────┬──────┘
 │          │
 │    ┌─────┴──────────┐
 │    │                │
 │  (有工具调用)    (直接回答)
 │    │                │
 │    ▼                ▼
 │  ┌──────┐      ┌─────────┐
 └──│ tools│      │ __end__ │
    └──────┘      └─────────┘
    执行 Tool
    返回结果
```

**节点说明：**

| 节点 | 类型 | 说明 |
|------|------|------|
| `__start__` | 固定入口 | 接收用户输入，注入到 messages 状态 |
| `agent` | LLM 节点 | 推理决策：直接回答 or 调用工具 |
| `tools` | Tool 执行节点 | 并发执行 LLM 选定的 Tool，结果追加到 messages |
| `__end__` | 固定出口 | 输出最终回答 |

**边说明：**

| 来源 | 目标 | 条件 |
|------|------|------|
| `__start__` | `agent` | 无条件 |
| `agent` | `tools` | LLM 输出包含 tool_calls |
| `agent` | `__end__` | LLM 输出不含 tool_calls（直接回答） |
| `tools` | `agent` | 无条件（执行完工具再让 LLM 继续推理） |

**执行模式：ReAct（Reasoning + Acting）**
- LLM 先思考（Reasoning），决定是否需要行动（Acting）
- 支持多轮工具调用：一次对话可能经过多次 agent → tools → agent 循环

---

## Tool 列表

| Tool | 方法 | Java 接口 | 说明 |
|------|------|-----------|------|
| `search_goods` | GET | `/api/v1/search?keyword=` | 关键词搜索商品 |
| `get_goods_detail` | GET | `/api/v1/goods/detail/{id}` | 获取商品详情 |
| `add_to_cart` | POST | `/api/v1/shop-cart` | 添加商品到购物车 |
| `view_cart` | GET | `/api/v1/shop-cart` | 查看购物车列表 |
| `get_my_orders` | GET | `/api/v1/order` | 查询订单列表 |
| `cancel_order` | PUT | `/api/v1/order/{orderNo}/cancel` | 取消订单 |

**Token 透传机制：**
每个 Tool 通过 `RunnableConfig` 接收用户 JWT Token：
```python
@tool
def search_goods(keyword: str, config: RunnableConfig) -> str:
    token = config["configurable"]["user_token"]  # 从 config 取 token
    # 用 token 调 Java 接口，权限和真实用户一致
```

调用时注入：
```python
agent.astream_events(
    {"messages": [...]},
    config={"configurable": {"thread_id": "user_1", "user_token": "JWT..."}},
)
```

---

## 对话记忆

- 使用 `AsyncRedisSaver`（`langgraph-checkpoint-redis`），持久化在 Redis，进程重启/多实例部署都不丢
  - 需要 Redis 8+（内置 RedisJSON/RediSearch）或 Redis 7 + Redis Stack 模块
  - 由 FastAPI `lifespan` 统一管理连接生命周期：启动时 `async with AsyncRedisSaver.from_conn_string(...) as checkpointer: await checkpointer.asetup()`，关闭时自动释放
  - 与 Java 后端共用同一个 Redis 实例，但用独立 db（`AGENT_REDIS_URL` 里指定，如 db 1），跟 Java 默认用的 db 0 区分，避免 key 冲突
- `thread_id = user_{userId}`，每个用户独立隔离
- 清空接口：`DELETE /agent/history/{user_id}`，调用 `checkpointer.adelete_thread(thread_id)`

---

## 写操作二次确认（Human-in-the-loop）

`add_to_cart` / `cancel_order` 这两个会改变用户数据的 Tool，在真正发起 HTTP 请求之前会调用 LangGraph 的 `interrupt()`：

```python
from langgraph.types import interrupt


@tool
def add_to_cart(goods_id: int, count: int, config: RunnableConfig) -> str:
    approved = interrupt(
        {
            "action": "add_to_cart",
            "goods_id": goods_id,
            "count": count,
            "message": "...",
        }
    )
    if not approved:
        return "已取消该操作"
    # 用户同意后才真正调用 Java 接口
```

`interrupt()` 触发时，图会把当前状态存进 checkpointer 并暂停执行（这就是需要 Redis 持久化 checkpointer 的原因——暂停可能跨请求，甚至跨进程重启）。

FastAPI 侧：
- `/agent/chat` 的流式循环结束后，检查 `agent.aget_state(config)` 里是否有未完成的 `interrupts`；有的话不发 `[DONE]`，改发 `[CONFIRM] {...}` 事件
- 前端弹出确认框，用户选择后调 `/agent/confirm`，构造 `Command(resume=approved)` 传回同一个 `thread_id`，图从暂停点继续跑
- `approved=False` 时，`interrupt()` 返回 `False`，Tool 直接返回"已取消"，不会调用 Java 接口

---

## API 接口

### POST /agent/chat
发起对话，SSE 流式返回

```json
// 请求
{ "message": "帮我搜索手机", "user_id": 1, "token": "用户JWT" }

// 响应（text/event-stream）
data: 好的
data: ，我来帮你搜索
data: ...
data: [DONE]
```

遇到 `add_to_cart` / `cancel_order` 等写操作时，不发 `[DONE]`，改发：
```
data: [CONFIRM] {"action": "add_to_cart", "goods_id": 1, "count": 2, "message": "确认将商品 1 加入购物车 x2 件吗？"}
```

### POST /agent/confirm
收到 `[CONFIRM]` 后，用户选择完调用本接口续跑，响应格式与 `/agent/chat` 相同

```json
{ "user_id": 1, "token": "用户JWT", "approved": true }
```

### DELETE /agent/history/{user_id}
清空指定用户的对话上下文（同时清前端 localStorage）

### GET /health
健康检查，返回 `{"status": "ok"}`

---

## 后续可扩展方向

### 1. 意图分类路由（中期）
```
__start__ → intent_node → search_subgraph
                        → order_subgraph
                        → cart_subgraph
```
按意图路由到专属子图，每个子图有独立 prompt 和工具集，提升准确率。

### 2. Human-in-the-loop ✅ 已完成
见上文"写操作二次确认"章节：`interrupt()` + `/agent/confirm` + `Command(resume=...)`。

### 3. Supervisor 多 Agent（高级）
```
supervisor → planner → executor_1（并行）
                     → executor_2（并行）
          → summarizer
```
适合复杂多步骤任务，如"帮我买3件最便宜的运动装备"。

### 4. 持久化存储 ✅ 已完成
`MemorySaver` → `AsyncRedisSaver`，实现跨进程/跨重启的记忆持久化，见上文"对话记忆"章节。

---

## 关键工程决策

| 决策 | 选择 | 原因 |
|------|------|------|
| Agent 框架 | LangGraph `create_react_agent` | 快速启动，结构清晰，后续可替换为自定义 StateGraph |
| LLM | DeepSeek-chat（via OpenAI 兼容接口） | 成本低，中文效果好，支持 Function Calling |
| Token 传递 | `RunnableConfig["configurable"]` | LangGraph 标准模式，线程安全，不污染全局状态 |
| 记忆存储 | `AsyncRedisSaver`（Redis 8） | 跨进程/跨重启持久化，与 Java 后端共用 Redis 实例但独立 db，成本为零 |
| 写操作安全 | `interrupt()` + `/agent/confirm` 二次确认 | 加购物车/取消订单等有实际业务影响的操作，避免 AI 误判后直接执行 |
| Tool 容错 | `tools/_http.py` 统一封装 | 网络异常/token 失效/业务失败都转成中文提示，不让异常炸穿 Agent 回合 |
| 跨域 | FastAPI `CORSMiddleware allow_origins=["*"]` | 开发环境，生产应限定具体域名 |
