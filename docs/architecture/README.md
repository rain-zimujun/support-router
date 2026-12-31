# HiveMall 智能客服架构设计草案

> 这份历史草案保留拆分前的目录和原始提交链接。当前实现见[商城接入文档](../../integrations/hivemall/README.md)和 [LiveKit 网页通话](../voice.md)。运营商电话与真实坐席仍属后续规划。

基于 [hivemall-api · master · 09f2938](https://github.com/rain-zimujun/hivemall-api/tree/09f2938fd06dbd7e80113cab9df90cc459a9f51c) 的接入提案，适用于商城文字、网页语音与电话来电。本文区分仓库现状和拟新增能力。图中的客服页面、服务、接口与时延目标均处于设计阶段。

**建议先在订单详情页加一个「问这笔订单」入口。** 用户从这里进入，客服已经知道用户指的是哪一单。普通咨询走本地话术，需要实时数据的提问交给 Java，表达陌生且能缩小范围时再考虑大模型。先让文字和网页语音共用这条路径，接电话时只补媒体和授权流程。

## 01 系统全景

![图 1 · 商城、坐席、网页语音和电话如何接入 HiveMall](diagrams/01-architecture.svg)

**一件事只交给一个地方决定。** Java 决定谁能查、查哪单、由谁回复。Python 判断说了什么、下一步建议做什么，负责音频收发。模型只在限定的候选里提名。

| 入口 | 怎么走 | 哪一步可以省掉 |
| --- | --- | --- |
| 商城文字 | 登录用户 → Java 收消息 → Python 本地路由 → Java 审核并通过事件流回复 | 跳过语音识别、语音合成和电话设备 |
| 网页语音 | Java 签发短票 → 浏览器与 Python 建立语音连接 → 本地识别和路由 → Java 批准播报 | 无需公网电话号码，可用浏览器完成首轮体验测试 |
| 电话来电 | SIP 分机或线路 → Asterisk → Python 媒体适配 → 同一套路由和 Java 会话 | 公开咨询无需先登录，个人查询再授权 |
| 人工接管 | Java 冻结自动回答 → 坐席认领 → 网页切换文字或电话桥接分机 | 已交给人工的会话停止调用路由和大模型 |

### 在现有仓库里接在哪里

**原始提交中没有商城端或管理后台的前端源码。** [README](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/README.md#L11-L12) 说明项目提供两端所需的后端 API。[static-files](https://github.com/rain-zimujun/hivemall-api/tree/09f2938fd06dbd7e80113cab9df90cc459a9f51c/static-files) 存放页面截图，[api/mall](https://github.com/rain-zimujun/hivemall-api/tree/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/api/mall) 和 [api/admin](https://github.com/rain-zimujun/hivemall-api/tree/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/api/admin) 是 Java 控制器。本次新增的前端放在独立的 frontend 目录中。下文列出的是完整接入目标，当前已实现范围请看前端 README。

| 已有位置 | 可以直接利用的部分 | 本次建议新增 |
| --- | --- | --- |
| [Java 应用与 Python 助手](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/docker-compose.yml#L39-L80) | `app:28019`、`agent:8001` 以及 MySQL、Redis、RabbitMQ | 在 Java 内加客服模块。另起轻量 `support:8002` 进程，独立加载路由及按需启用的语音能力 |
| [登录拦截](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/config/NeeBeeMallWebMvcConfigurer.java#L41-L60) 与 [身份刷新](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/config/interceptor/RefreshTokenInterceptor.java#L40-L92) | 复用两套路径和 `token` 登录 | 额外核实商城用户、坐席角色、队列范围、会话所有者和本轮权限 |
| [我的订单、详情及用户操作](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/api/mall/NewBeeMallOrderAPI.java#L85-L129) | 选单、查单、从订单页自行办理取消 | 客服专用的最小状态视图，禁止把完整订单详情转给语音服务 |
| [购物助手入口](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/python-agent/main.py#L42-L119) 与 [工具列表](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/python-agent/agent/graph.py#L19-L31) | 已有聊天、查单、加购、取消订单及人工确认机制 | 保留购物流程，客服单独隔离会话。需要模型时另加只返回意图编号的内网接口 |
| [知识向量请求](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/python-agent/rag/embedding.py#L11-L25) | 可用于离线整理相似问法 | 把审核过的问法、反例、话术与录音编译成本地版本。实时常见问题不调远程嵌入服务 |

### 为什么不直接把电话接到购物助手

`_config_for` 目前按 `user_{user_id}` 选取对话线程，`/agent/confirm` 会恢复该线程里暂停的操作。假如用户在网页上正准备取消订单，电话里又说了“对”，两边共用线程就可能把答复送到错误的确认上。客服用独立的 `sessionId`。电话里的“对”只回答本次通话、当前轮次中唯一有效的问题，永远不会恢复购物工具。

## 02 意图路由

![图 2 · 从用户原话到获准答复的完整路由](diagrams/02-routing.svg)

### 一句话可以有相同关键词和完全不同的意图

| 用户说的话 | 判断依据 | 应该发生什么 |
| --- | --- | --- |
| “订单在哪里看？” | 问入口，未要求读个人数据 | 直接播审核过的指引，网页带「我的订单」入口 |
| “我这单发货了吗？” | 个人状态查询 | 核对身份和所选订单，查实时状态。已选中一单就不再重问 |
| “我这单到哪个城市了？” | 需要承运商轨迹 | 说明只能看到商城状态，提供查出库或转人工选项 |
| “怎么取消订单？” | 办理方法 | 解释操作路径。是否还能取消以订单页为准 |
| “帮我取消订单。” | 要求执行操作 | 打开对应订单的办理页。电话引导到登录端，不执行写入 |
| “我不想取消订单，我是想取消退款。” | 第一分句被否定，第二分句对象是退款 | 不触发取消订单。当前无撤回退款能力时说明范围并提供人工 |
| “不用查了，给我转人工。” | 停止旧请求并明确转接 | 先停播，作废未完成查询，创建一次接管请求 |
| “不要转人工，你告诉我去哪查。” | “不要”修饰转人工 | 不建接管单。结合前文答入口，缺少对象就追问 |
| “第二个。” | 指代上次给出的选项 | 在有效且完整呈现的选项快照内解析。列表已更新或被打断则重新确认 |
| “退款。” | 缺少动作 | 问“您想了解怎么办理，还是想查退款进度？” 不假定有进度接口 |
| “我想改地址，顺便查下发货没。” | 两项独立需求 | 保留待办项，先问清顺序或先办已授权的只读查询，再引导另一项 |
| “嗯，对。” | 回答上一问 | 没有唯一待答问题时不触发业务，尤其不能确认购物助手的操作 |

### 本地匹配具体怎么做

1. **保留原句，再做有限归一。** 保留“不、别、还没、先、改成、怎么、能不能”等词和分句边界。统一全半角、口语别名和经过验证的识别错字。先保护订单号与金额，不能靠同音替换拼出订单号。转写草稿仅预热候选，最终转写才允许提交。
2. **先看上下文和控制权。** Java 给出会话阶段、当前问题、已展示选项版本、是否已选订单等最小信息。先解析否定、改口、并列和指代。“转人工”等清晰控制请求优先于无关的指代疑问。已接管或已结束直接退出。
3. **识别动作和对象。** 每个意图定义对象、动作、必要条件、排除条件、风险和允许的下一步。把“已经取消了吗”“怎么取消”“现在取消”分开。个人查询、写请求、范围外请求先分流，不能落进公开话术。
4. **预编译问法。** 整句用哈希表。多模式短语用 Aho–Corasick 自动机一次扫描，按短语倒排取候选，再检查完整模板和反例。常见的“订单”“帮我”只作为辅助证据。匹配成本受输入长度和命中数影响，热门词过多仍会变慢。
5. **相似度只补漏。** 对剩余候选比较汉字 1～3 字片段的 TF-IDF，按不同意图各取最高分。只有第一名分数和领先第二名的差值都通过该意图的离线阈值，且不存在对象、动作、否定冲突，才自动回答公开问题。每轮限制倒排访问量和候选数。遇到截断造成的冲突未检查完，直接追问。
6. **能追问就问具体差异。** 只有一个槽位缺失就补这一个。没有支持能力就坦诚说明。新颖表达有少量合法候选、仍有时间且选对后会改变下一步时，才允许一次模型提名。输出必须是给定编号或空值。首版先请用户确认，超时、越界、拒答统一回到本地追问或人工。

**实例规则草案**　“如何取消订单”的话术需经商城运营确认。示例中的必需条件按语义组合，落库时可以各自引用短语组。

```yaml
id: ORDER_CANCEL_GUIDE
scope: PUBLIC
object: ORDER
action: ASK_HOW_TO_CANCEL
examples: ["订单怎么取消", "在哪儿能取消这个订单"]
reject: ["不要取消订单", "帮我取消订单", "取消退款", "取消成功了吗"]
onMatch: { kind: PLAY_FAQ, answerId: order_cancel_guide }
onConflict: { kind: CLARIFY, questionId: guide_or_action }
```

**知识越多怎么办。** 问法和反例在发布时编译，按业务域分组，保留跨域冲突检查。相同句子映射到多个答案时阻止发布。缓存键包含知识版本、话术编号、音色和音频格式。公共内容可预合成，订单事实每次实时查，个人答复不跨会话复用。新版本先跑回归再原子切换，旧版本保留到在途轮次结束。紧急撤回要废止旧播报许可。

## 03 查单与电话授权

![图 3 · 电话授权、查单被打断与坐席接通时序](diagrams/03-call-flow.svg)

### 从“我的订单发货了吗”到一句可以播出的回答

1. **确定所指订单。** 从订单页进入时只提交 `orderNo` 字符串。Java 从登录上下文取用户身份，调用 [现有订单服务](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/service/impl/NewBeeMallOrderServiceImpl.java#L81-L100) 再核验归属。没有选择订单时，用 [我的订单列表](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/api/mall/NewBeeMallOrderAPI.java#L91-L107) 请用户选择。多单时不猜最近一单。
2. **只取回答所需数据。** `SupportOrderFacade` 在 Java 内使用给定用户和订单号获取详情，只保留状态码、允许显示的名称与查询时间。完整订单对象、金额、商品明细和用户凭证都留在商城。Python 收到可播话术编号或已裁剪文本。
3. **按照实际枚举回答。** [订单状态枚举](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/common/NewBeeMallOrderStatusEnum.java#L20-L28) 与个别接口的参数注释有差别。详情服务使用枚举设置状态文案，客服跟随同一来源。[现有详情字段](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/api/mall/vo/NewBeeMallOrderDetailVO.java#L23-L57) 无承运轨迹。
4. **防止旧答复被播出。** 查询返回时重新检查会话、授权、轮次和控制权。用户已经改口、转人工或撤权就作废。查单异常直接给可执行的下一步，禁止用模型补全事实。

| 状态 | 客服可确认 | 避免推断 |
| --- | --- | --- |
| `0` 待支付、`1` 已支付 | 当前订单状态 | 不把付款等同出库 |
| `2` 配货完成 | 商城显示已完成配货 | 不承诺发车或到达时间 |
| `3` 出库成功 | “商城显示这笔订单已经出库。我这里还看不到快递运到哪里了。” | 不声称已揽收、已派送或位于某城市 |
| `4` 交易成功 | 商城交易已完成 | 不据此断言收货人亲自签收 |
| `-1 / -2 / -3` | 分别为手动、超时、商家关闭 | 关闭订单不能证明退款到账 |
| `-9`、未知值、查询失败 | 暂时无法确认，可稍后查看或转人工 | 不自行推导状态 |

**刚下完单查不到的情况。** 当前 [下单逻辑](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/service/impl/NewBeeMallOrderServiceImpl.java#L246-L251) 先发送订单消息并返回订单号，然后由 [异步消费者](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/core/OrderMQConsumer.java#L113-L129) 完成落库。在有可信的本人提交记录且仍有时间时允许一次短重查。没有记录时统一提示“暂时无法确认这笔订单，请在我的订单中查看”，避免泄露他人订单是否存在。不能据此建议重复下单。

### 普通来电没有商城登录态

**首版选择商城内授权。** 来电人可以直接咨询公开问题。需要查询本人订单时，电话播出限时配对码。用户在已登录的商城点击「授权当前通话」，输入配对码，选择一笔本人的订单，核对用途并显式同意。只允许在用户自己发起的通话中使用，页面提示不要按陌生来电指示授权。

| 条件 | 拟议行为 |
| --- | --- |
| 建立授权 | 8 位随机码示例有效期 90 秒。仅保留受保护的摘要，按电话会话、账户和来源限制尝试次数，过期或成功后作废。配对码只用于关联通话 |
| 生效范围 | Java 绑定 `callId + sessionId + ownerId + orderRef + ORDER_STATUS_READ`。默认最多 5 分钟，通话结束、退出登录、撤销授权或转人工均提前失效 |
| 授权期间 | 每次查单重新检查授权、归属和当前通话。换单必须重新选择并授权。电话不朗读地址、支付明细或完整订单号 |
| 不能使用商城页面 | 仍可问公开问题或请求人工。坐席需走独立核验流程才能处理私有信息。未上线核验流程时只处理公开咨询 |
| 授权失败 | 不以主叫号码、订单尾号、语音里的“我是本人”代替核验。提供重新配对和退出入口，连续失败转人工或结束 |

这是首版体验上的取舍。没有商城前端时，纯电话可先测试公开问题和转接。要实现离开商城页面也能安全查单，后续需单独接入可信身份验证渠道。

## 04 语音、打断与转人工

### 将现有语音原型接入商城

| 原型已有能力 | 接入时的改动 |
| --- | --- |
| 本地麦克风、静音检测和语音转写 | 提取 `AudioAdapter`。网页与交换机分别解码、重采样，内部统一为 16 kHz、单声道、16 位有符号 PCM，按识别器所需帧长重组 |
| 短语匹配、模板、相似问法实验 | 保留一个无业务副作用的 `route(text, context, budget)` 函数。网页文字经内网调用，语音在 Python 进程内调用同一个函数 |
| Windows 上的语音合成和预制音频 | 语音合成抽象成可替换实现。Linux 容器使用兼容引擎或导入已生成的公共音频，避免依赖宿主机 Windows SAPI |
| 连接内保存对话、发出音频后更新状态 | Java 保管对话，Python 仅持有当前语音连接和短期播放队列。区分已批准、已发送、队列通过、被打断和用户确认 |

**网页 WSS。** 登录后向 Java 换一次性语音票据，建议 30 秒内使用。连到同源 `/support/voice`，首帧 `AUTH` 传票据，通过后返回 `READY` 和格式约定。二进制帧承载语音，控制消息包含 `PLAY_START`、`STOP`、`PLAYED` 和 `CLOSE`，用 `playbackId` 对齐。限制来源、帧长、速率与空闲时间。禁止长期凭证出现在 URL、媒体日志或模型上下文。[WebSocket 安全建议](https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html)

**电话接入。** 先用本地 SIP 软电话和 Asterisk 分机联调，不需要先接公网号码。公网来电再接入可用的运营商线路。建议在 Asterisk 22 系列选 22.8.0 起支持 JSON 控制格式的版本并显式配置 JSON。ARI 管通话与桥接，External Media 管音频。媒体连接独立于浏览器 WSS，优先采用支持队列控制的非透传编码。以 `MEDIA_START` 给出的格式、`optimal_frame_size` 和 `ptime` 分帧，按交换机流控暂停和恢复写入。[Asterisk 媒体通道](https://docs.asterisk.org/Configuration/Channel-Drivers/WebSocket/) 与 [ARI External Media](https://docs.asterisk.org/Development/Reference-Information/Asterisk-Framework-and-API-Examples/External-Media-and-ARI/)

### 用户打断机器人时

1. 媒体线程确认用户开始说话后，立即停本地播放、取消待发送的合成任务、清空音频缓存。网页清播放队列，电话使用 `FLUSH_MEDIA`。已发到听筒的音频无法撤回，控制预缓冲长度。
2. 同时向 Java 申请新一轮，先使旧轮失效，再等待最终转写。语音识别和获取上下文可以并行。若检测为噪声，不自动恢复被打断的敏感答复，必要时询问是否重播。
3. Java 在业务结果提交时再检查 `sessionId + turnId + epoch`。媒体线程发送前也核对当前播放许可、连接和队列代次，旧结果即使晚到也不能排队播放。
4. 网页用播放完成回执，电话用 `MARK_MEDIA` 和 `MEDIA_MARK_PROCESSED` 判断交换机队列进度。队列进度不能证明用户听清。选项被打断或回执缺失时，不按“第二个”“对”自动选单。

### 人工接管状态机

| 状态 | 触发与进入条件 | 谁可以输出 |
| --- | --- | --- |
| `BOT_ACTIVE` | 新会话或用户明确同意恢复机器人 | Java 批准的当前轮内容 |
| `QUEUED` | 明确要求人工，递增控制版本，撤销电话授权并停止旧音频 | 只允许排队通知、退出和工单选项，暂停自动答题 |
| `CONNECTING` | 指定坐席通过条件更新认领成功，电话开始桥接 | 仅允许接通提示，认领成功不能作为接通凭据 |
| `HUMAN_ACTIVE` | 网页已切至坐席消息通道，或交换机确认双方进入目标桥 | 网页由指派坐席文字回复，网页语音首版切至文字。电话走坐席分机，移除机器人媒体 |
| `CLOSED` | 结束、挂断或会话到期 | 停止全部输出，撤销短票和授权，释放桥接与媒体资源 |

接管使用唯一 `handoffId`。两人同时点击接单只允许一个成功。电话桥接超时先按原请求核对双方通道，不能盲目重复拨号。明确失败后释放认领、回到排队并更新版本。无人接听时，登录端可主动提交工单，匿名来电可选择继续等待或结束。没有可联系渠道时不承诺回电。

## 05 前端怎么接

[下载前端 OpenAPI 草案](support.openapi.yaml)　覆盖 17 个拟新增的 HTTP 操作，包含请求、回执、业务错误和 SSE 事件示例。网页与管理端不要求采用同一种技术栈。音频帧、交换机协议和服务间接口另行约定。

### 需要补的页面

| 位置 | 用户可以做什么 | 前端必须处理的状态 |
| --- | --- | --- |
| 商城订单详情 | 点击「问这笔订单」，选中当前订单后发消息或打开语音 | 展示所选订单尾号，换单时清除旧选项和待确认问题 |
| 商城客服会话 | 输入文字、开关麦克风、打断播报、切文字、要求人工 | 未授权麦克风、连接中、正在听、正在播、重连中、排队中、人工在线、已结束 |
| 商城电话授权 | 输入听到的配对码，选本人订单，查看权限和到期时间，一键撤销 | 未生效、已授权、已失效，禁止静默授权 |
| 管理后台客服工作台 | 查看授权队列、认领会话、读脱敏上下文、文字回复、查看电话接通状态、结案 | 已被其他人认领、拨号中、已接通、连接失败、会话结束。电话音频通过坐席分机 |
| 客服工单入口 | 登录用户主动提交描述，显示工单号，后台系统接收记录 | 只有服务端确认创建后才提示成功。工单列表、分派和回访属于后续管理功能 |

### 前端调用顺序

商城前缀为 `/api/v1/support`，坐席前缀为 `/manage-api/v1/support`。下表 `S` 代表 `/sessions/{sessionId}`，完整路径以接口草案为准。

| 调用方 | 方法与相对路径 | 用途 |
| --- | --- | --- |
| 商城 | `POST /sessions` | 创建 `WEB_TEXT` 或 `WEB_VOICE` 会话。传入入口订单号只作候选，Java 校验后才绑定 |
| 两端 | `GET S`、`GET S/events?after=42` | 先读会话快照，再用快照的 `lastSeq` 作为事件游标 |
| 商城 | `POST S/turns`、`POST S/voice-tickets` | 发送文字或换取短期语音票据。受理回执与实际回复分开 |
| 商城 | `POST S/handoffs`、`POST S/tickets` | 申请人工，或主动提交工单 |
| 商城 | `POST /phone-links`、`GET /phone-links`、`DELETE /phone-links/{grantId}` | 授权、查看有效授权、撤销 |
| 坐席 | `GET /queue`、`POST S/claim`、`POST S/replies` | 分页查排队、按当前版本认领、回复已指派会话 |
| 两端 | `POST S/close` | 结束当前会话。关闭后到达的旧事件只用于审计 |

**登录约定。** 沿用请求头 `token`。处理 [续签返回的 X-Access-Token](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/config/interceptor/RefreshTokenInterceptor.java#L70-L87)。[现有拦截器](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/config/interceptor/LoginInterceptor.java#L25-L34) 可能返回 HTTP 200 和失败 JSON，因此必须读 [resultCode](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/util/Result.java#L17-L35)。`200` 才算业务成功，`416 / 419` 进入对应登录流程。流式请求先检查 `Content-Type` 再开始解析。

**断线恢复。** 浏览器用能携带自定义请求头的 `fetch` 读取 SSE。原生 [EventSource 构造选项](https://developer.mozilla.org/en-US/docs/Web/API/EventSource/EventSource) 无自定义请求头入口。服务端把 `seq` 同时写入事件 ID。客户端仅应用更大的序号，按最后已应用的值重连。游标过期取新快照，回放只更新界面，不能再次执行播报或下单。代理关闭 SSE 缓冲并设置心跳。订阅期间鉴权失效就断开。

**订单页发送的示例。** 先用已登录身份创建会话。真实订单号保留字符串类型，示意值不对应真实用户。首次收到的 `epoch` 假设为 2。

```json
{
  "clientMessageId": "cef880b8-b17d-4001-88a0-eaba2a49eb27",
  "expectedEpoch": 2,
  "orderNo": "2026122200000123",
  "text": "这单已经发货了吗？"
}
```

**事件流返回的示例。** 假设 Java 查询得到状态 3，刚才这条消息在 `seq=41` 被受理。界面按 `seq` 去重，按 `turnId` 归并。

```text
id: 42
event: message.created
data: {"seq":42,"sessionId":"s_12","epoch":2,"at":"2026-12-22T03:00:00Z","type":"message.created","phase":"BOT_ACTIVE","actor":"BOT","turnId":"t_7","text":"商城显示这笔订单已经出库。"}
```

## 06 服务契约与存储

### 代码放置建议

```text
src/main/java/ltd/newbee/mall/
  api/mall/SupportAPI.java             商城入口、短票与电话授权
  api/admin/SupportDeskAPI.java       排队、认领、回复与结案
  support/application/                会话、轮次、接管和事件重放
  support/domain/                     状态机、动作许可、授权范围
  support/adapter/                    订单、用户、知识与语音服务适配
  support/internal/                   仅允许服务身份调用的控制接口
python-agent/
  support/                            独立入口与依赖，可单独打包
    media/                            浏览器与 Asterisk 两种适配器
    speech/                           断句、转写、合成与播放队列
    routing/                          规则编译、候选、冲突和降级
    knowledge/                        带版本的问法、反例与音频清单
  agent/                              保留现有购物助手
```

将客服放到 Java 现有包的子包，并显式注册新增的 MyBatis Mapper 与 XML 路径。现有 [UserHolder](https://github.com/rain-zimujun/hivemall-api/blob/09f2938fd06dbd7e80113cab9df90cc459a9f51c/src/main/java/ltd/newbee/mall/common/UserHolder.java#L7-L47) 使用线程本地变量。异步任务只带最小身份引用，在执行时重新验证，不依赖原 HTTP 线程，也不把用户令牌传给媒体服务。

### 内网调用约定

下列是内部接口提议，均使用私网服务身份认证、访问白名单和超时限制。网关只暴露前端接口与网页音频路径。Java 内网前缀 `/internal/support/v1`，Python 语音进程前缀 `/internal/runtime/v1`。服务间命令有 `requestId`、`traceId` 与截止时间。

| 调用 | 请求或响应中的关键内容 | 约束 |
| --- | --- | --- |
| Python → Java　`POST /calls`、`POST /voice-tickets/redeem` | 交换机来电标识或一次性网页票据，返回绑定的会话及连接标识 | 公网不能自行创建 PHONE 会话。配对码在需要查询时由 Java 单独生成 |
| Python → Java　`POST /turns/begin` | `sessionId, connectionId, segmentId`，取得 `turnId, epoch, knowledgeVersion` 与最小上下文 | 同一语音片段重试得到同一轮。开始新轮先作废旧输出 |
| Java → Python　`POST /route` | 最终文本、上下文、时间预算，返回 `ActionProposal` | 网页文字使用此接口。语音直接复用相同路由函数 |
| Python → Java　`POST /turns/propose` | 最终转写、意图、证据、建议动作和轮次标识 | 语音提交建议。文字的同步返回也交给同一个 Java 处理器 |
| Java → Python　`POST /commands` | `PLAY / STOP / BRIDGE / CLOSE`，包含连接、版本、命令编号及对应的播放或接管编号 | 按连接归属定向投递，重复命令不重播，不重复拨号 |
| Python → Java　`POST /receipts` | 播放、桥接双方、失败或挂断回执 | 校验连接与接管请求，拒绝过期状态回写 |
| Python → 购物助手　`POST /internal/support/v1/nominate` | 脱敏表达、少量允许意图、剩余时间，响应为单个编号或空 | 可选的新隔离接口。不携带身份、订单原文、工具权限或购物助手线程 |

**路由输出示例。** 只返回建议与证据。`BOUND_ORDER` 指向 Java 保存的当前选择。模型或用户原话都不能指定任意业务调用。

```json
{
  "requestId": "req_a2",
  "sessionId": "s_12",
  "turnId": "t_7",
  "epoch": 2,
  "knowledgeVersion": "mall-001",
  "intentId": "ORDER_DISPATCH_STATUS",
  "action": "READ_ORDER_STATUS",
  "orderSource": "BOUND_ORDER",
  "evidence": ["OBJECT_ORDER", "ASK_DISPATCH", "NO_NEGATION"],
  "route": "RULE",
  "modelUsed": false
}
```

### 一次提交如何防重复和串话

- **开轮。** Java 在短事务里按会话检查所有权和状态，记录 `clientMessageId` 或 `segmentId`，分配单调递增轮次。`epoch` 表示控制权或授权代次，转接、撤权、变更选单、关闭会使旧许可失效。`seq` 单独承担事件排序。
- **执行。** 外部路由、语音识别、业务读操作均不占用会话行锁。只允许 `PLAY_FAQ / READ_ORDER_STATUS / CLARIFY / OPEN_ORDER / HANDOFF / UNSUPPORTED` 等预先登记的动作。Java 按已批准意图核对动作类型、上下文和所用知识版本。
- **提交。** 在第二个短事务中以 `sessionId + activeTurnId + epoch + phase` 做条件更新，再验授权、所选订单及紧急撤回标记。成功时写答复与事件，失败则丢弃旧结果。相同请求返回原有回执，复用编号但改内容则拒绝。
- **投递。** 播报命令另带 `playbackId` 和短期许可，只能送到原连接。未确认命令按原编号核对，不在新连接上补播旧音频。电话回执丢失时核对交换机。敏感音频停止后清空缓存。

### 数据落点

| 位置 | 存放内容 | 关键约束 |
| --- | --- | --- |
| MySQL　`cs_session` | 会话、渠道、身份引用、接管人、状态、当前轮、版本、事件水位 | 对电话实例及通话标识建唯一约束。每次条件更新只允许一个成功写入者 |
| MySQL　`cs_message / cs_event` | 脱敏消息、发送方、客户端请求号、轮次、决策依据、事件序号和发布状态 | 唯一键按会话和来源请求号去重，`(session_id, seq)` 唯一。提交事务内记事件，提交后发 SSE |
| MySQL　`cs_handoff / cs_ticket` | 接管申请、认领、通道回执、失败原因与工单 | 同一会话只能有一个活跃接管请求。来电与坐席通道完整匹配才算接通 |
| MySQL　`cs_knowledge_release` | 审核人、版本、内容校验值、发布时间、回滚指针 | 本地按版本加载。紧急撤销立即停止使用旧内容 |
| Redis　`cs:*` | 一次性票据、限时配对、只读授权、限流和连接归属 | 与购物助手记忆隔离。短票原子消费，授权失效时拒绝私有查询，不能只依赖过期通知 |
| RabbitMQ　`support.*` | 异步通知、未识别问题抽样、质检 | 独立于现有订单队列。实时音频和普通回复不经过消息队列。事件按编号去重重投 |

默认不留原始录音。转写、业务日志、模型输入与坐席摘要分别裁剪，敏感字段不进入指标标签。保存周期按上线环境和业务用途配置。服务访问限定到对应模块，调试时不得把对话原文或票据写入公开日志。

## 07 上线顺序与验收

### 先让用户在网页上验证体验

| 阶段 | 最小交付 | 进入下一步前要看什么 |
| --- | --- | --- |
| ① 商城文字 | 订单详情入口、公开问答、本人订单状态、办理指引、无结果时的处理 | 先关闭大模型走完主流程。明确区分演示数据和真实接口，不把本地模拟当成服务端裁决 |
| ② 网页语音 | 一次性短票、识别、播放、打断、文字恢复 | 噪声下不会频繁打断，不串会话，旧轮回复不会重新响起 |
| ③ 人工与内线 | 坐席工作台、SIP 软电话、授权、转接与失败回退 | 双人抢单只有一人成功，接管后无机器人插话，断线后撤权 |
| ④ 可选模型与公网线路 | 先用脱敏回放比对模型建议，再小范围启用。按需接入正式电话线路 | 记录模型净增解决数与延迟代价，独立关闭模型与电话仍可使用网页服务 |

**建议部署。** 在 Compose 里新增可独立启停的 `support` 服务。文字版不需要音频设备。语音版预热识别器、预合成高频话术，模型密钥不应成为基础服务的启动条件。现有 `agent` 服务引用本地环境文件，若希望没有模型配置也能启动商城，需为其单独配置可选 profile。网关限制内部接口访问，仅向浏览器提供同源 HTTPS、SSE、WSS。远程协作服务不可用时，Java 仍能提供订单页入口、已批准的静态指引和人工队列。

### 用数据决定是否值得加模型

以下是首轮工程目标，需用真实设备与授权语料测量。没有针对本仓库生产流量的性能或准确率结论。

| 观察项 | 首轮目标或验收方式 |
| --- | --- |
| 本地路由耗时 | 预热后 P95 目标低于 10 ms。只测最终文本进入路由到产生建议，另记网络、识别、业务读取和合成时间 |
| 端到端等待 | 网页常见问题 P95 首音目标 800 ms 以内，个人查单 1.2 秒以内。起点为真实说话结束，终点为可听首帧。电话另测，使用队列回执时标为代理指标 |
| 打断 | 从识别到新发声到本地停止送音 P95 目标低于 100 ms，同时测听筒残留，分开统计误打断 |
| 直接答复精度 | 人工抽查正确的直接回答数 ÷ 所有直接回答数。先以 98% 为试点门槛，同时报告样本量、置信区间、覆盖率和每意图误答数 |
| 模型价值 | 同一批样本分别关闭和开启模型，对比实际解决率、重复追问率、额外等待时间及每解决一题的成本。无增益的意图关闭模型 |
| 必过场景 | 跨用户查询、语音直接改订单、失效许可播报、转人工后机器人插话均需为零。任一失败则阻断该版本 |

**性能回放矩阵。** 问法库从 1 千、1 万扩到 10 万条，分别以单路、10 路、50 路并发回放。保留高频词堆叠、同义词冲突、口误和识别错音。按通话及说话人划分校准集和留出集，避免改写句同时出现在两边。对比整句、规则、相似检索和模型四条路径的 P50、P95、P99、内存、候选量及超时率，单独报告冷启动。

**故障演练。** 关闭模型、断开语音服务、让查询晚于用户下一句、模拟重复提交和撤权、暂停 Redis、模拟桥接回执丢失。每次都先验证用户看到或听到了什么，再核查日志。只要还能用订单页或人工通道，就给出该入口。无法确认结果时明确告知，不能承诺操作已完成。
