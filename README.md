# Support Router

一个可以独立部署的中文客服意图路由服务。业务系统通过 HTTP 发送用户问题和上一轮的话题标记，得到答复、澄清选项或建议动作。每个项目单独维护知识库与规则，常见问题直接匹配话术，无需调用大模型。

[本地运行](#本地运行) · [接入自己的项目](#接入自己的项目) · [网页语音](#网页语音) · [部署指南](docs/guide.md)

## 从一句话到下一步

下面是 [HiveMall 商城前端](https://github.com/rain-zimujun/hivemall-web) 接入路由服务后的三个对话示例。页面由商城提供，路由服务负责理解提问并返回建议。

<p align="center">
  <a href="docs/screenshots/refund.png"><img src="docs/screenshots/refund.png" width="32%" alt="退款后追问查进度，客服沿用退款话题并提示核对支付渠道"></a>
  <a href="docs/screenshots/topics.png"><img src="docs/screenshots/topics.png" width="32%" alt="用户同时询问改地址和发货，选第一个后客服解释地址簿"></a>
  <a href="docs/screenshots/order.png"><img src="docs/screenshots/order.png" width="32%" alt="用户选择第二笔订单并要求取消，客服引导至订单详情确认"></a>
</p>

| 用户怎么说 | 客服如何处理 |
| --- | --- |
| 「退款」→「查进度」 | 先问要了解办理流程还是查询进度，再沿用退款话题，说明可以去哪里核实。 |
| 「我想改地址，顺便查下发货没」→「第一个」 | 区分修改地址和查询发货，引导用户选一项，随后说明修改地址簿的影响。 |
| 「别给我转人工我想查订单」→「第二个」 | 识别否定和查单意图。商城列出可选订单，再用当前用户的权限查询第二笔。要求取消时引导用户进入详情确认。 |
| 「退款」→「第三个」→「第二个」 | 刚才只有两项，先重复选项。顾客重选后说明如何核对退款进度。 |
| 「怎么退款」→「可以吗」 | 留在退款话题，问清顾客想了解退款条件还是申请步骤。 |
| 「转员工」→「是，先别转」 | 先核实是否想找人工，随后按顾客最后的意思撤回转接。 |
| 「不是让你查购物车」和「购物车不用念，帮我查订单」 | 第一句停止查询，第二句只建议查订单。遇到疑似误听的查询先澄清。 |

## 本地运行

使用 Python 3.11 或更高版本，在仓库根目录激活虚拟环境后运行以下命令。文字路由可以单独启动。

```sh
python -m pip install -r requirements.txt
python -m support_router --check
python -m support_router --demo --watch
```

打开[本机接口文档](http://127.0.0.1:8002/docs)，或在另一个终端运行下面的请求。示例密钥仅供本机演示使用。

```sh
curl -s http://127.0.0.1:8002/v1/projects/hivemall/route \
  -H 'Authorization: Bearer local-demo-hivemall' \
  -H 'Content-Type: application/json' \
  -d '{"text":"退款"}'
```

第一轮返回 `CLARIFY_REFUND` 和两个选项。将响应中的 `context` 原样带到下一轮，再发送「查进度」。也可运行 `python example.py` 查看[连续请求示例](example.py)。按[网页接入步骤](integrations/hivemall/README.md#先运行网页客服)打开图中的客服面板。

## 接入自己的项目

1. **准备知识库。** 参考[最小示例](docs/guide.md#给新项目换知识库)定义意图、示例问法、答复和兜底话术。使用 `--check` 校验，`--watch` 可在文件变更后重新加载有效配置。
2. **由业务服务调用。** 为各项目分配独立密钥，从服务端请求 `POST /v1/projects/{project}/route`。前端只向自己的业务网关发送问题。
3. **保留有效上下文。** 只回传用户实际看到的上一条答复所附的 `context`。新对话、切换账号或转人工时清空。话题标记不授予业务权限。
4. **按返回类型处理。** `answer` 展示答复，`clarify` 继续提问，`action` 由业务系统校验权限后处理，`fallback` 提供保守提示或接入受限模型。

[接口与返回字段](docs/guide.md#调用约定) · [商城知识库](projects/hivemall.json) · [商城网关与可选购物助手](integrations/hivemall/README.md)

## 网页语音

可选的 LiveKit 服务让顾客直接在网页里通话，无需电话号码。用户说「等我一下」后，客服暂停播报并保留话题，回来后可以接着问「查进度」。等待期间仍会收音，需要时可单独静音。

<p align="center">
  <a href="docs/screenshots/call-question.jpg"><img src="docs/screenshots/call-question.jpg" width="32%" alt="语音通话中用户询问退款，客服追问想办理售后还是查进度"></a>
  <a href="docs/screenshots/call-hold.jpg"><img src="docs/screenshots/call-hold.jpg" width="32%" alt="通话进入正在等你状态，仍可静音或手动继续"></a>
  <a href="docs/screenshots/call-resume.jpg"><img src="docs/screenshots/call-resume.jpg" width="32%" alt="恢复后用户只说查进度，客服接着回答退款问题"></a>
</p>

上图来自本地 LiveKit 通话测试，使用合成音频和模拟模型。实际通话需要相应服务商的模型权限。

### 两种通话方案

| 方案 | 怎样回答 |
| --- | --- |
| 实时全双工 | GPT-Live 持续听和说，业务问题直接委派给现有购物智能体。简单问题走意图路由，复杂问题才调用购物模型和知识库。 |
| 分段语音 | 硅基流动的 ASR 将语音转成文字。路由命中后直接用 TTS 播报，未命中时可让语言模型从已发布的公开话术中选答。 |

例如顾客先说「帮我搜一下耳机」，再问「第一款多少钱」，全双工客服会按刚才的搜索结果查价。说「别念购物车，帮我查订单」时，只核对本次选中的订单状态。加购、取消订单和支付都由顾客回到商城页面完成。

管理员通过 `/#/admin/voice` 保存模型、音色和服务凭证，切换方案只影响新通话。[配置购物智能体](docs/voice.md#接入现有购物智能体)后，后台的「任务委派」会显示「商城购物智能体 · 只读」。未配置时可独立使用规则和网页查询。

![HiveMall 语音管理后台，分段语音可分别配置语音识别、兜底模型、语音合成和客服音色](docs/screenshots/voice-settings.png)

[部署语音服务](docs/voice.md) · [配置前端与同源代理](https://github.com/rain-zimujun/hivemall-web/blob/main/docs/support/voice.md) · [查看完整商城项目](https://github.com/rain-zimujun/HiveMall)
