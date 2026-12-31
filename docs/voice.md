# LiveKit 双模式语音客服

网页与 Python 客服各作为一名参与者加入私有 LiveKit 房间，持续双向传输音频。用户可以插话、离开片刻再续问，无需电话号码或运营商线路。语音服务、文字路由和购物助手可以单独部署。不开通语音时，现有文字服务的依赖和启动方式不变。

## 在管理后台选择方案

打开商城前端的 `/#/admin/voice`，使用 HiveMall 管理员账号登录。选择方案、配置模型和相应的 API 密钥，开启语音客服后点击“保存设置”。顾客从同一个客服面板发起通话。保存、切换和关闭都只影响此后签发的通话票据，已经接通的用户可以继续使用原方案。

| 方案 | 默认配置 | 问题处理 |
| --- | --- | --- |
| 实时全双工 | OpenAI 的 `gpt-live-1.1`，音色 Marin | 语音模型持续收发音频。业务问题由应用直接交给现有购物智能体，按需查询商城或知识库。 |
| 分段语音 | 硅基流动的 `FunAudioLLM/SenseVoiceSmall`、`Qwen/Qwen3-8B`、`FunAudioLLM/CosyVoice2-0.5B`，音色 Claire | 本机 Silero VAD 划分语音，每段发给 ASR。意图路由命中后直接合成语音，只有未知或多意图兜底才请求语言模型。 |

两套方案独立保留模型、音色与密钥。可选择预设或手填兼容当前接口的模型 ID，不能从网页改变服务商地址。保存只检查格式、版本和所需密钥，不消耗模型额度，也不能验证账号是否有相应权限。分段语音使用同一条双向媒体连接，识别在短暂停顿后开始，合成结果按 24 kHz 单声道 PCM 分帧播放。它与全双工模型的轮次处理和插话时机不同。

分段方案的语言模型只从当前版本已发布的公开 FAQ 中挑选最多两条答案。请求会先遮盖常见长号码和邮箱。模型不能执行购物操作，也不能把自由生成的文本直接播给用户。模型超时、返回非法条目或本地知识库版本不一致时沿用路由器的澄清话术。接口格式见硅基流动的[语音转文字](https://docs.siliconflow.cn/docs/api/audio-transcriptions-post)、[对话接口](https://docs.siliconflow.cn/docs/api/chat-completions-post)和[语音合成](https://docs.siliconflow.cn/docs/userguide/capabilities/text-to-speech)。

## 全双工委派和两种模式的通话控制

| 一轮对话 | 处理方式 |
| --- | --- |
| 问候、短确认、让出话头 | 只有 GPT-Live 的音轨向用户说话。没有第二个合成器，也没有固定循环的等待话术。 |
| 问订单或售后 | GPT-Live 采用 `delegation="client"`。应用把委派编号与当轮转写配对，通过 `append_commentary` 将核实后的结果交还给同一个语音模型。 |
| 常见问题和上下文追问 | 先走 HTTP 意图路由。命中后直接使用已发布话术，保留当前通话的主题标记。用户改口、打断或切换话题时丢弃旧结果。 |
| 查单 | 通过房间 RPC 请原网页用现有登录态读取用户选中的那笔订单。只返回状态码。没有选单时先提示选择。 |
| 找商品、查购物车 | 明确的搜索和购物车摘要能直接查询。接入智能体后，可根据最近列出的商品回答「第二款多少钱」。预算、比较等复杂条件交给购物模型。 |
| 政策与未识别问题 | 智能体可调用已有的知识库检索工具。若检索到的内容明显偏离问题，或者答案里的具体天数、费用等在资料里找不到，回退到标准话术。规则只能拦截部分错误，仍需审核知识库和抽查实际答复。 |
| 回答「第一个」「第二件」 | 优先采用上一轮澄清选项的顺序。刚刚介绍过商品时才按介绍顺序查详情。切换到其他话题后清除无关的商品选择。 |
| 用户说“等我一下” | 控制逻辑优先，撤销旧查询、停止播放并丢弃迟到的音频。网页也会暂停播放。等待中可以静音。 |
| 用户说“我回来了”或接着问“查进度” | 继续使用原话题。挂断后释放连接，丢弃本次通话的主题。 |

全双工始终使用实时语音模型。直接命中能省去额外的购物模型推理。委派时机、转写是否保留否定词和实际首音时延，仍需用真实模型和语音样本评测。

## 接入现有购物智能体

1. 启动[购物助手](../integrations/hivemall/README.md#可选购物助手)和路由。购物助手和语音服务都要配置相同的 `SUPPORT_ROUTER_URL` 与 `SUPPORT_ROUTER_KEY`。聊天模型沿用助手的 `OPENAI_MODEL` 等配置，检索沿用已有的 Milvus 集合及向量服务。
2. 用 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 生成独立随机密钥，在两个服务的私有环境中填入同一个 `VOICE_AGENT_KEY`。至少 24 个字符，不能复用聊天、FAQ、语音网关或意图路由凭证。仅在语音端配置 `VOICE_AGENT_URL=ws://127.0.0.1:8001/agent/voice`。Compose 内可用 `ws://agent:8001/agent/voice`，跨主机使用 `wss://`。不要把这个地址代理给浏览器。
3. 重启两个服务。管理后台的「任务委派」显示「商城购物智能体 · 只读」代表已配置。用一通测试电话核实数据与模型连通性。旧版 `duplex.backend` 配置可继续读取，保存后移除。没有配置委派地址时，语音仍可使用意图路由和网页只读查询。

**一次通话，一份临时上下文。** LiveKit 媒体连接跨轮次保持。每次业务委派单独建立一条带 `X-Voice-Agent-Key` 的私有 WebSocket，传递脱敏问题、主题标记和最多三轮临时问答。通话结束即释放，不挂载文字聊天的 Redis 历史，也不会恢复待确认操作。委派服务不可达时回退到项目路由。两种模式都不会通过语音办理加购、取消、退款或支付。

**按问题开放读取。** 模型绑定工具和实际调用前都会检查权限。商品查询只接受搜索词或本次已展示的商品编号。购物车摘要和所选订单状态只由明确的查询意图触发。网页通过 `support.mall` 和 `support.order` 返回必要字段，账号令牌留在网页。知识库检索使用原有的 `rag_search`。未经审核的样例政策不会自动进入知识库。

## 本机接通真实模型

在仓库根目录使用 Python 3.11 或 3.12 的独立虚拟环境。打开多个终端时，记得在每个 Python 终端中激活同一环境。

1. 按 [LiveKit 本地运行指南](https://docs.livekit.io/transport/self-hosting/local/)安装服务端。也可以改用托管房间。本机开发实例只监听回环地址。

```sh
livekit-server --dev --bind 127.0.0.1
```

2. 在另一个终端安装语音依赖，启动文字意图路由。

```sh
python -m pip install -r support_voice/requirements.txt
python -m support_router --demo --watch
```

3. 将 `support_voice/.env.example` 复制为 `support_voice/.env`。保持 `HIVEMALL_BASE_URL` 指向受信任的商城 Java 服务根地址，启动该服务及其数据库、Redis。仅在本机 HTTP 开发环境设置 `VOICE_ADMIN_INSECURE_LOCAL=1`，线上使用 HTTPS 和默认的 Secure Cookie。分别生成 `VOICE_GATEWAY_KEY` 和 `VOICE_CONFIG_KEY`，只有第一项可以交给可信的网页代理。第二项是持久化加密密钥，需要单独、长期保管，不能每次重启都重新生成。示例 LiveKit 和路由密钥仅用于本机演示。

```sh
python -c "import secrets; print(secrets.token_urlsafe(32))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

首次未配置模型密钥时可正常启动并进入后台，通话默认关闭。也可在服务端预置 `VOICE_OPENAI_API_KEY` 和 `VOICE_PIPELINE_API_KEY`。在没有已保存配置的情况下，提供了前者就会启用全双工，并读取 `VOICE_MODEL`、`VOICE_NAME` 作为初始值。后台保存后以数据库为准。移除后台密钥将回退到同方案的环境密钥。未配置加密密钥时只能使用环境密钥。密钥解密失败时禁止新通话，检查原加密密钥或重新填写。

4. 在新终端启动语音入口。语音和文字网关各自访问 8002 的路由。

```sh
python -m uvicorn integrations.hivemall.voice:app --env-file support_voice/.env --host 127.0.0.1 --port 8004 --no-access-log
```

如果还要使用文字客服，将 `SUPPORT_ROUTER_URL`、`SUPPORT_ROUTER_KEY` 两行单独复制到 `support_voice/.env.text`，在另一个终端启动文字网关。它无需语音模型密钥。

```sh
python -m uvicorn integrations.hivemall.support_gateway:app --env-file support_voice/.env.text --host 127.0.0.1 --port 8003 --no-access-log
```

5. 按 [hivemall-web 接入指南](https://github.com/rain-zimujun/hivemall-web/blob/main/docs/support/voice.md) 一次性部署同源代理。在管理后台保存方案后，点击“智能客服 → 语音通话 → 开始通话”。成功授权麦克风后才申请房间，用户加入后才连接模型。分段模式在首次检测到语音后才调用识别接口。`GET /health` 只表示服务进程状态和占用的通话名额，不能证明模型授权或媒体正常。

## 管理接口与存储

所有 `/support/voice/` 接口要求私网代理设置 `X-Voice-Key`。管理接口另外要求 `X-Voice-Admin: 1`，不能开放跨域。网关需限制请求大小、管理登录频率和签票频率，不记录请求正文、密钥或 Cookie。

| 调用 | 作用 |
| --- | --- |
| `POST /support/voice/admin/login` | 按商城原有登录协议传入 `userName` 和 `passwordMd5`。仅服务间调用 Java 登录及管理员资料接口。管理员会话保存在 HttpOnly、SameSite=Strict、限定管理路径的 Cookie。 |
| `GET /support/voice/admin/config` | 每次通过商城 `/manage-api/v1/adminUser/profile` 核对账号及锁定状态。返回配置版本、两套参数、密钥来源与能否保存密钥，不返回明文。 |
| `PUT /support/voice/admin/config` | 再次校验管理员。提交读到的 `version`、完整 `config` 与可选 `keys`。省略对应项表示保留，设为 `null` 表示移除。旧版本返回 409。 |
| `POST /support/voice/admin/logout` | 注销 Java 令牌并删除管理 Cookie。会话过期后重新登录，不借用顾客刷新凭证。 |
| `GET /support/voice/status` | 只返回是否开启，开启时附带当前音频处理方 `provider`，用于拨号前告知。 |

设置默认保存在 `private/voice.sqlite3`，可用 `VOICE_CONFIG_PATH` 指定单机可写位置。Compose 使用 `voice-config` 卷。API 密钥使用 Fernet 加密，数据库与 `VOICE_CONFIG_KEY` 需分开备份。勿将数据库、密钥、测试接口或网关凭证放进静态目录。当前配置适合单机部署，多台独立主机不会自动同步 SQLite 文件。

Windows 若能打开信令连接却收不到声音，检查 WebRTC 选中的 ICE 候选、UDP 端口和 LiveKit 公布的网卡地址。可以在本机 LiveKit 服务端配置 `rtc.node_ip` 指向浏览器与 Python 均可访问的网卡，配合 `rtc.ips.includes` 限定本机地址。不要直接照搬其他机器的 IP。公网使用 HTTPS、WSS 和可达的媒体端口，并根据网络情况配置 TURN。

## 等待、静音与断开

- `user_away_timeout=None`，不因沉默提醒或结束通话，不设置 8 分钟的通话上限。90 秒是新访客入房期限，已接通的通话不受该倒计时影响。[LiveKit 会话设置](https://docs.livekit.io/agents/logic/sessions/)
- “等我一下”暂停客服说话。未静音时仍向模型发送声音，便于语音唤回。若附近有人说话，建议点“静音”。静音后可以点“继续”，再打开麦克风说话。按钮可在语音控制识别不准时使用。
- 网页端和服务端都有播放控制，不能保证上游模型停止内部生成。LiveKit 到 GPT-Live 走 WebSocket，本实现没有启用 OpenAI 原生 WebRTC 待机。静音和等待均可能继续计费。[语音费用说明](https://developers.openai.com/api/docs/guides/voice-latency-cost)
- 用户主动离开会结束服务。在房间收到非主动掉线事件时，服务给该访客 120 秒重入宽限。这与静默无关。模型连接恢复时保留本地主题与等待状态，抛弃旧委派。长时间断网、设备休眠、提供商不可恢复错误或进程重启仍可能断开。
- 音频和用户自己说出的内容会由模型服务处理。路由前的脱敏只处理文本中的常见长号码及邮箱，无法让已上传的原声匿名。应用不主动录音或把通话转写写进购物助手历史。上线前确认供应商的数据留存策略和用户知情同意。

## 部署和复用

- `support_voice/` 负责票据、语音、等待和按通话隔离状态。新的业务接入可参考 `integrations/hivemall/voice.py`，提供角色提示、业务判定和只读查询，然后用 `create_app` 挂载。项目由服务器固定。业务知识维护在 `projects/hivemall.json`。
- 私网调用 `POST /support/voice/session`，前端提交 `expected_provider` 以确认告知用户的服务商。若期间切换了服务商则返回 409，调用方不能指定实际模型。旧客户端仍可提交 `{}`。成功返回 `url`、`token` 和 `agent`。每次使用独立随机房间和访客身份，只允许发布麦克风和控制数据。容量不足返回 429。语音进程内的 `VOICE_MAX_CALLS` 默认是 4，每个进程独立计数。入口需另做用户鉴权、限频和全局费用控制。代理禁止缓存、记录票据或转发浏览器的凭证。
- 旧部署仍可只使用 `POST /agent/voice-answer` 选择公开 FAQ。仅在未设置 `VOICE_AGENT_URL` 时启用 `VOICE_SPECIALIST_URL` 和独立的 `VOICE_SPECIALIST_KEY`。该接口只处理脱敏文本和知识库版本，不能查询购物工具。
- Docker Compose 单独运行语音时使用 `docker compose --env-file support_voice/.env --profile voice up --build`。若要同时启用购物助手，补齐购物助手依赖、独立凭证和模型配置，使用 `docker compose --env-file support_voice/.env --profile voice --profile agent up --build`。将 `SUPPORT_ROUTER_KEY` 换成私有值，分别配置容器可达的 `LIVEKIT_URL` 及浏览器可达的 `LIVEKIT_PUBLIC_URL`。LiveKit 服务独立部署。不要向公网暴露开发实例。

## 不连接真实模型的回归

```sh
python -m pip install -r support_voice/tests/requirements.txt
python -m pytest -q tests support_voice/tests
```

用本机 LiveKit 实例跑跨仓库回归时，在进程环境设置 `LIVEKIT_URL`、`LIVEKIT_API_KEY`、`LIVEKIT_API_SECRET` 和独立测试值 `VOICE_GATEWAY_KEY`。然后执行以下命令。该测试服务只监听 `127.0.0.1:15815`，只接受本机 LiveKit 地址，强制使用模拟模型、测试路由和单条连接，不读取真实模型密钥。生产入口没有测试接口。

```sh
python -m support_voice.tests.loopback
```

进入前端仓库按 `docs/support/voice.md` 运行 `npm run test:voice`。音轨经过真实浏览器和 LiveKit 房间，音源为合成测试信号，转写、工具请求和语音输出事件由本机模拟器生成。可验证通话保持、上下文、恢复、静音和释放，不能据此推断真人语音识别准确率、真实模型的插话表现或首音时延。

要把现有购物智能体也纳入联调，给测试语音进程和测试助手进程设置同一个随机 `VOICE_TEST_AGENT_KEY` 和 `VOICE_TEST_AGENT_PORT=15814`，然后重新运行上面的语音模拟器。在另一个安装了购物助手依赖的虚拟环境中运行以下命令。测试助手只监听本机，用真实图和只读工具，模拟聊天模型与知识库内容，不需要业务凭证。

```sh
python -m pip install -r integrations/hivemall/requirements.txt pytest
python -m pytest -q integrations/hivemall/tests
python -m integrations.hivemall.tests.voice_fixture
```

在使用示例商城数据的前端运行 `npm run test:voice -- --order --agent-fixture`。加上 `--long-hold` 会静默等待 9 分钟，再继续查退款进度、所选订单、购物车、商品和测试知识库。

另可执行 `npm run test:voice:switch`，使用专用的本地测试管理员、VAD 和模拟的 ASR、LLM、TTS 接口。依次拨三通电话，核对修改只影响新通话、FAQ 不请求兜底模型、静默后能继续原话题、关闭入口和注销生效。测试库使用独立临时目录。切勿将这个测试服务对外开放。
