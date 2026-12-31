# Support Router 接入与部署指南

以下命令均在仓库根目录运行。接入示例见 [HiveMall 网关与可选购物助手](../integrations/hivemall/README.md)。单独使用路由服务时只需安装根目录的依赖。

## 本机运行

使用 Python 3.11 或更高版本。在项目根目录激活虚拟环境后运行下列命令。

```sh
python -m pip install -r requirements.txt
python -m support_router --check
python -m support_router --demo --watch
```

打开 [接口文档](http://127.0.0.1:8002/docs)。演示模式仅绑定 `127.0.0.1`，随仓库提供的 `local-demo-hivemall` 和 `local-demo-academy` 是公开的本机演示值。正式部署请使用独立密钥。

在另一个终端运行 `python example.py`，可以看到两组对话。下面的第一轮请求也可以直接在终端试用。

```sh
curl -s http://127.0.0.1:8002/v1/projects/hivemall/route \
  -H 'Authorization: Bearer local-demo-hivemall' \
  -H 'Content-Type: application/json' \
  -d '{"text":"退款"}'
```

## 调用约定

服务端向 `POST /v1/projects/{project}/route` 发送 `text` 和可选的 `context`。文本支持 1 至 300 个字符，超长消息由调用方请用户分开描述。项目密钥放在 `Authorization: Bearer …` 请求头。错误凭证或未启用项目返回 401，无效请求体返回 422。服务健康检查为 `GET /health`。

第一轮发送 `{"text":"退款"}`，会收到类似下面的结果。`revision` 随文件内容变化。

```json
{
  "project": "hivemall",
  "revision": "0123456789ab",
  "intent": "CLARIFY_REFUND",
  "kind": "clarify",
  "reply": "你想了解怎么办理售后，还是想查退款进度？",
  "action": null,
  "options": ["refundGuide", "refundProgress"],
  "source": "exact",
  "context": "hivemall/0123456789ab/CLARIFY_REFUND"
}
```

下一轮将上一条**实际呈现**的 `context` 原样带回，例如 `{"text":"查进度","context":"…"}`。服务仅使用当前项目、当前知识库版本支持的主题标记。更换项目或知识库后旧标记失效。每轮用新标记覆盖旧标记，收到 `null`、切换用户、开始新对话、转人工或打断尚未展示的答复时清除。服务不保存会话，标记不能作为身份、权限或操作确认。

| `kind` | 调用方处理 |
| --- | --- |
| `answer` | 展示 `reply`，可选择播放对应的审核录音 |
| `clarify` | 展示追问和可用选项，等待用户补充 |
| `action` | 校验允许的动作和用户权限，再由业务系统处理。服务不连接业务数据库 |
| `fallback` | 显示保守提示，或按项目约定请求受限模型、人工支持 |

`options` 是按钮标识，`action` 是建议动作标识。宿主自行映射可信入口，不从回复文本拼接 URL 或调用工具。`source` 说明结果来自整句、规则、追问、组合或兜底，便于定位误判。

## 给新项目换知识库

1. 在私有配置目录新建 `library.json`。文件名和 `project` 相同。下面是只需维护两条意图的最小例子。
2. 设置 `SUPPORT_PROJECT_DIR` 为该目录。为实际启用的每个项目配置不同的 `SUPPORT_PROJECT_KEYS`。启动时只加载指定的项目。
3. 先运行 `python -m support_router --check` 校验文件，再运行 `python -m support_router --watch`。用 `library` 的密钥访问 `/v1/projects/library/route`。

```json
{
  "project": "library",
  "fallback": "OTHER",
  "intents": {
    "OPEN": {
      "kind": "answer",
      "examples": ["几点开门", "营业时间", "什么时候开放"],
      "reply": "图书馆周二上午九点开放。"
    },
    "OTHER": {
      "kind": "fallback",
      "reply": "我可以介绍图书馆开放时间，你想了解哪一天？"
    }
  }
}
```

常规变更只需编辑 `examples` 和 `reply`。意图编号保持稳定。`--watch` 每秒检查一次已启用项目的文件，完整校验通过后按项目替换。新文件有错误或暂时不可读时，该项目继续使用上一版有效规则。增加项目或更换密钥需重启进程。使用多个副本时，由部署平台统一分发版本。

更复杂的场景可参考 [商城配置](../projects/hivemall.json) 和 [解析代码](../support_router/engine.py)。

- 先做全半角、空白、大小写和 `aliases` 归一。整句例句在加载时建立索引，追问只匹配上轮的 `followups`。
- `correction` 保留改口后的内容，`whole` 检测跨分句语义，`boundary` 划分短句。比如“快递显示签收了，但我没收到”需要保留两部分。`boundary` 可写成单个正则或按匹配优先级排列的正则数组，加载项目时统一编译，不允许捕获组或匹配空输入。
- `rules` 按顺序匹配正则表达式，`unless` 表示排除条件。`denials` 只否决对应动作。对仍然有效的诉求，先找完全匹配的 `combinations`，再应用 `priority`。例如顾客既想退货又要转人工，商城没有接入坐席时仍可提供退货指引。正则只接受由项目维护者审核的配置。
- `denial_scopes` 可以按否定分句的对象缩小撤回范围。「帮我查订单，别念购物车」只撤回购物车查询。没有对应范围时沿用 `denials` 的默认值。「算了，不用了」这类整句撤回由 `reset` 处理。
- `choice_aliases` 把「后面那个」「我选第二项」等口语转成标准选项，只在有相应追问规则时生效。对于疑似转写错误的「转员工」，先问清是否要找人工，不直接转接。
- `choice_retry.after` 列出可以重选的菜单，含带子话题的完整名称。已经配置的选项优先。只有未命中选项且整句符合 `pattern` 的序号才会重复原菜单，保留话题和按钮顺序，并在答复前加上 `prefix`。商品排名、订单列表应各自使用当前展示的快照。
- `followups[].standalone` 让某组简短回答只在本轮只有一个有效分句时匹配。标点和语气词会被过滤，听不懂的分句仍然计入。例如「对，等一下」中的「对」不能单独确认转人工。
- `topic.inherit_from` 只在命中所列菜单的追问规则时继承话题。例如从退款确认菜单中选「第一个」会保留 `POLICY.refund`，直接改问发票则切换话题。
- `retractions` 只在同一句中有相应诉求，或上一轮有相应话题时生效。整段匹配「先别转」可以撤回转接，不能把「先别转账」也当成撤回。每条规则必须指向 `denials` 中的否定意图。
- `checks` 对分句命中的候选意图做额外核实。命中 `pattern` 且不满足 `unless` 时，按 `targets` 将候选改为澄清。目标必须是 `clarify`。例如「没量已查订单」只提示用户明确说「查订单」，不发起查询。这是规则判断，不需要语音服务提供置信分数。
- 同一意图包含多个话题时，在 `followups` 中用 `topic` 限定适用范围。配置 `name`、`pattern`，按需要加上 `unless` 和澄清话术 `reply`。例如「能不能退款」和「能开发票吗」都命中 `POLICY`，只有前者会让「那怎么申请」进入退款指引。返回的主题标记只包含项目、版本、意图和预设的短名称。
- 如果澄清问题给出两项选择，用 `topic.options` 配置对应按钮，并保持按钮、播报和下一轮的选项顺序一致。「开票和查物流」后的「第二件」指查物流。「查物流和开票」后的「第二件」指发票。用户改口、问题超出已配置范围或版本变化时，重新判断当前问题。
- 每次改动都补一组易混问法和预期意图。示例见[多轮回归集](../tests/hivemall_cases.json)、[口语回归集](../tests/hivemall_spoken.json)和[否定与菜单测试](../tests/test_dialog_decisions.py)。

### 验证语音改口

将「查订单，算了」作为同一句和两次独立输入分别验证。完整的一句应当返回停止，且不调用订单接口。如果识别服务已经把「查订单」单独提交，下一轮的「算了」无法撤销已经发出的读取。语音服务会丢弃仍在等待的旧答复，避免把它播给顾客或写入新的话题。

验证时要分别记录实际调用的接口和最终播报内容。只看末轮停止，容易漏掉上一轮已经触发的读取。可用[全双工委派测试](../support_voice/tests/test_delegation.py)和[分段语音测试](../support_voice/tests/test_pipeline.py)模拟查询取消后仍返回旧结果的情况。

## 独立部署

从受控的环境变量或密钥服务注入 `SUPPORT_PROJECT_KEYS`，值是项目编号到服务密钥的 JSON 对象，例如 `{"library":"<由部署平台注入的随机密钥>"}`。每个项目使用独立的随机密钥，至少 16 个无空格 ASCII 字符。把网关与路由服务放在受控网络，跨主机使用 HTTPS。浏览器只访问本项目网关，网关先去除登录凭证和不必要的个人信息。不要把实际客户记录、业务密钥或私有知识库提交到公共仓库。

```sh
docker build -t support-router .
docker run --rm -p 127.0.0.1:8002:8002 \
  -e SUPPORT_PROJECT_KEYS -e SUPPORT_PROJECT_DIR=/data \
  -v "$PWD/private:/data:ro" support-router
```

示例将私有知识库放在 `private/` 下并只读挂载。镜像默认以非特权用户运行。容器内启用热更新时，在镜像名后追加 `python -m support_router --host 0.0.0.0 --watch`。

## 验证

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python benchmark.py
```

测试覆盖多轮追问、否定改口、动作边界、项目隔离和知识库更新。基准脚本用随仓库提供的合成文本预热后重放 100 轮，输出纯内存路由耗时。结果不含 HTTP、真实订单、模型和语音处理。回归集通过率只描述这些样例的表现。
