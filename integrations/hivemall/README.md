# HiveMall 客服接入

本目录把 [HiveMall 网页端](https://github.com/rain-zimujun/hivemall-web)、通用客服路由与 [商城 API](https://github.com/rain-zimujun/hivemall-api) 连接起来。所有命令从 **support-router 仓库根目录**运行。各服务通过 HTTP 通信，无须把仓库放在相邻目录。

| 进程 | 默认端口 | 职责 |
| --- | --- | --- |
| `support_router` | 8002 | 识别意图、处理多轮主题、返回项目知识库答复与建议 |
| `integrations.hivemall.support_gateway` | 8003 | 接收网页问题、过滤字段、遮挡常见号码和邮箱、用服务端密钥请求路由 |
| `integrations.hivemall.voice` | 8004 | 可选的 [LiveKit 语音客服](../../docs/voice.md)，支持双模式配置、等待、恢复和只读咨询 |
| `integrations.hivemall.main` | 8001 | 可选的 LangGraph 购物助手，支持模型、工具、确认、对话记忆及同一个网关接口 |
| 外部商城 API | 28019 | 登录、商品、地址、购物车、订单及权限校验 |

```mermaid
flowchart LR
    Web["hivemall-web"] -->|"/api/v1/*"| API["hivemall-api"]
    Web -->|"POST /support/route"| Gateway["商城网关"]
    Gateway --> Router["support-router"]
    Router --> KB["projects/hivemall.json"]
    Service["受信任的业务服务"] -->|"/agent/chat、/agent/confirm"| Agent["可选购物助手"]
    Agent --> Router
    Agent -->|工具调用| API
    Agent -->|会话| Redis["专用 Redis"]
    Agent -->|按需| Model["模型与向量检索"]
```

## 先运行网页客服

使用 Python 3.11+。两个终端激活同一虚拟环境，第三个终端在网页仓库运行 `npm ci` 和 `npm run dev:support`。这条链路只依赖路由与网关，使用示例商品即可体验。

```sh
python -m pip install -r integrations/hivemall/requirements-gateway.txt
python -m support_router --check
python -m support_router --demo --watch
```

第二个终端使用 PowerShell。下列公开演示密钥只在本机演示模式使用。

```powershell
$env:SUPPORT_ROUTER_URL = 'http://127.0.0.1:8002'
$env:SUPPORT_ROUTER_KEY = 'local-demo-hivemall'
python -m uvicorn integrations.hivemall.support_gateway:app --host 127.0.0.1 --port 8003 --no-access-log
```

网页仅需同源 `POST /support/route`，请求体包含 `text` 和可选的 `context`。网关固定向 `/v1/projects/hivemall/route` 请求。每次只传回上一条已展示回复的主题标记，换用户、清空会话或转人工时丢弃标记。查单由网页用当前用户的登录凭证请求 Java。网关断开时不猜测操作，前端也不自动重试写入。

线上使用[独立部署配置](../../docs/guide.md)，为每个项目分配单独的密钥。仅在服务端保存 `SUPPORT_ROUTER_KEY`。其他系统可直接调用通用路由，自行实现业务适配。

## 可选购物助手

运行带购物工具的助手时，先启动商城后端和路由服务。安装完整依赖，复制本目录的 [.env.example](.env.example) 为同目录的 `.env`，只填本机开发配置。生产环境通过平台注入凭证。网关进程单独启动时从进程环境读取配置。

```sh
python -m pip install -r integrations/hivemall/requirements.txt
python -m uvicorn integrations.hivemall.main:app --host 127.0.0.1 --port 8001 --no-access-log
```

- `HIVEMALL_BASE_URL` 指向商城根地址，工具自动添加 `/api/v1`。同时填写 `SUPPORT_ROUTER_URL` 与 `SUPPORT_ROUTER_KEY` 开启规则优先。保留旧版独立聊天模式时同时移除两项。
- 使用 `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` 配置兼容的聊天模型。仍支持原来的 `DEEPSEEK_BASE_URL` 和 `DEEPSEEK_API_KEY`。先检查待确认操作，再做路由。标准回答、澄清和转人工建议直接返回。动态购物需求和未命中问题进入模型。路由不可用时停止本轮，避免误执行。
- `AGENT_CHECKPOINT=redis` 为默认值。通过 `AGENT_REDIS_URL` 连接带 JSON 和搜索模块的专用 Redis 8 实例。单进程调试可选 `AGENT_CHECKPOINT=memory`，重启会丢失历史与待确认操作。
- 可信业务服务通过请求头 `X-Agent-Key` 发送独立的 `AGENT_SERVICE_KEY`。容器强制要求配置该密钥。直接运行时可设 `AGENT_REQUIRE_KEY=1` 强制检查。未配置密钥时仅限回环地址本机开发。调用方从已验证的登录会话提取 `user_id` 与商城 `token`，不能让浏览器指定身份。仅将网页的问答路径加入公共反向代理。

| 接口 | 调用约定 |
| --- | --- |
| `POST /agent/chat` | 传 `user_id`、`token` 和 `message`，以 SSE 接收文本、`[CONFIRM]` 或 `[DONE]` |
| `POST /agent/confirm` | 用同一用户的 `user_id` 和 `token`，传布尔值 `approved`。没有待确认操作时返回 409 |
| `WS /agent/voice` | 私网只读委派。须单独配置 `VOICE_AGENT_KEY`，不接收浏览器登录凭证、账号或订单号。[接入说明](../../docs/voice.md#接入现有购物智能体) |
| `DELETE /agent/history/{user_id}` | 清理该用户的会话和待确认操作 |
| `GET /health` | 检查进程是否运行 |

加购和取消订单由工具暂停，用户必须在可信页面核对并单独确认。聊天文字不会恢复暂停的写操作。会话存储和模型可能接触业务信息，请按项目隔离并限制访问。

语音使用同一份购物智能体和知识库。每次调用单独限制工具，禁用文字会话的历史和确认流程。简单搜索、购物车摘要、所选商品与订单状态由网页用当前登录态查询。复杂商品问题可以调用 `search_goods`、`get_goods_detail`，知识问题可以调用 `rag_search`。商品工具在语音通道通过受限的网页查询获取资料，不传用户令牌。语音不会调用 `get_my_orders`、加购或取消工具。

## 知识库与可选向量检索

常见问题维护在 [projects/hivemall.json](../../projects/hivemall.json)，路由无需向量数据库。启用 RAG 前配置 `MILVUS_URI`、`SILICONFLOW_API_KEY` 及向量接口地址。执行 `python -m integrations.hivemall.rag.indexer` 将当前项目的标准回答与例句写入空集合。默认只读取 `kind=answer` 的内容。原有示例数据 `data/faq.example.json` 仅供参考，未经审核不会自动入库。

私有资料在 `HIVEMALL_FAQ_FILE` 指定的 JSON 数组中提供，每项含 `category`、`content` 两个字符串。更新时选择新的 `HIVEMALL_COLLECTION`，验证后让助手使用同一集合。入库会调用配置的向量服务。请先确认数据可发送给该服务。

## 容器运行

根目录的 [compose.yaml](../../compose.yaml) 面向商城接入。将 `SUPPORT_ROUTER_KEY` 设为至少 16 位的独立随机字母数字串。启用助手时还需配置 `AGENT_SERVICE_KEY` 和模型环境变量，由当前 shell 或 Compose 的根目录 `.env` 提供。助手默认通过宿主机 28019 端口访问 Java，可覆盖 `HIVEMALL_BASE_URL`。Milvus 和模型服务需自行提供。

```sh
# 只启动路由和网页网关
docker compose up -d --build

# 需要购物助手时，同时启动专用 Redis
docker compose --profile agent up -d --build
```

## 验证

```sh
python -m pip install -r requirements-dev.txt -r integrations/hivemall/requirements.txt
python -m pytest -q tests integrations/hivemall/tests
```

常规测试使用模拟的模型与外部存储，包含网关、会话隔离、确认流程、商城工具及知识入库校验。若要实际调用运行中的助手，使用隔离测试账户设置 `HIVEMALL_TOKEN`、`HIVEMALL_USER_ID`、`AGENT_SERVICE_KEY` 和可选的 `HIVEMALL_AGENT_URL`，再执行 `python -m integrations.hivemall.tests.integration_test`。这会触发模型调用，脚本不提交写操作确认。

完整的注册、下单与客服查单联调见 [网页端接入指南](https://github.com/rain-zimujun/hivemall-web/blob/main/docs/support/integration.md)。[架构草案](../../docs/architecture/README.md) 与 `history/` 保留历史方案，部分规划尚未实现。
