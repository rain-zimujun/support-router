"""The real shopping graph, its real router and RAG tool; no external model or store."""

import asyncio
import json
import secrets
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from pydantic import Field
from starlette.websockets import WebSocketDisconnect

from integrations.hivemall import main, support_gateway
from integrations.hivemall.agent import graph, voice
from integrations.hivemall.agent.voice import READ_ONLY
from integrations.hivemall.tools import cart, order, rag
from support_router.api import DEFAULT_DIR
from support_router.engine import Router, Turn


class Model(FakeMessagesListChatModel):
    bound: list[set[str]] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.bound.append({t.name for t in tools})
        return self


def call(name, **args):
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": "voice-test"}]
    )


@pytest.fixture
def shop(monkeypatch):
    model = Model(responses=[])
    router = Router.load(DEFAULT_DIR / "hivemall.json")
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("AGENT_CHECKPOINT", "memory")
    monkeypatch.setenv("VOICE_AGENT_KEY", token)
    monkeypatch.setenv("AGENT_SERVICE_KEY", secrets.token_urlsafe(32))
    monkeypatch.setattr(graph, "create_model", lambda **kwargs: model)
    write = Mock(side_effect=AssertionError("Voice cannot access account HTTP tools"))
    monkeypatch.setattr(cart, "call_api", write)
    monkeypatch.setattr(order, "call_api", write)
    monkeypatch.setattr(rag, "embed_query", Mock(return_value=[0.1, 0.2]))
    search = Mock(
        return_value=[[{"entity": {"content": "在订单详情页申请电子发票。"}}]]
    )
    monkeypatch.setattr(rag, "get_client", lambda: SimpleNamespace(search=search))

    def route(request):
        payload = json.loads(request.content)
        assert set(payload) == {"text", "context"}
        return httpx.Response(200, json=router.route(Turn(**payload)).model_dump())

    monkeypatch.setattr(
        support_gateway,
        "make_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(route), base_url="https://router.invalid/"
        ),
    )
    with TestClient(main.app) as client:

        def connect(**extra):
            return client.websocket_connect(
                "/agent/voice", headers={"X-Voice-Agent-Key": token, **extra}
            )

        yield SimpleNamespace(
            client=client, model=model, connect=connect, search=search
        )
        assert not main._state["checkpointer"].storage
        write.assert_not_called()


def test_private_websocket_refuses_other_keys_and_browser_origins(shop, monkeypatch):
    for headers in (
        {"X-Voice-Agent-Key": "not-allowed"},
        {"Origin": "https://mall.invalid"},
    ):
        with pytest.raises(WebSocketDisconnect), shop.connect(**headers):
            pytest.fail("unexpected access")
    monkeypatch.delenv("VOICE_AGENT_KEY")
    with pytest.raises(WebSocketDisconnect), shop.connect():
        pytest.fail("unexpected access")


@pytest.mark.parametrize(
    "extra",
    [
        {"token": "no"},
        {"user_id": 8},
        {"orderNo": "override"},
        {"action": "cancel_order"},
    ],
)
def test_rejects_injected_identity_and_actions(shop, extra):
    with shop.connect() as ws:
        ws.send_json({"text": "查订单", **extra})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert not shop.model.bound


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("帮我取消订单", "没有替你操作"),
        ("加入购物车", "点击"),
        ("不要给我读购物车", "停"),
        ("退款", "进度"),
        ("修改收货地址", "地址簿"),
        ("别念我购物车里的商品", "停"),
        ("不要跟我说购物车里有什么", "停"),
        ("请不要把我购物车里的商品读出来", "停"),
        ("我没有授权你查订单状态", "停"),
    ],
)
def test_published_replies_and_denials_do_not_invoke_model_or_read_data(
    shop, text, words
):
    with shop.connect() as ws:
        ws.send_json({"text": text})
        result = ws.receive_json()
        assert result["type"] == "answer" and words in result["text"]
    assert not shop.model.bound


@pytest.mark.parametrize(
    ("text", "op", "data", "snippet"),
    [
        ("查订单", "order", {"status": "3"}, "查不到具体物流"),
        ("查订单", "order", {"error": "select"}, "选择一笔"),
        (
            "这款多少钱",
            "selected",
            {"items": [{"id": 1, "name": "台灯", "price": 18.5}]},
            "18.5",
        ),
        ("查一下购物车", "cart", {"quantity": 0, "total": 0}, "空的"),
        ("购物车有啥", "cart", {"error": "login"}, "登录"),
    ],
)
def test_account_reads_use_a_single_bounded_browser_operation(
    shop, text, op, data, snippet
):
    with shop.connect() as ws:
        ws.send_json({"text": text})
        assert ws.receive_json() == {"type": "lookup", "op": op}
        ws.send_json(data)
        assert snippet in ws.receive_json()["text"]
    assert not shop.model.bound


@pytest.mark.parametrize(
    ("question", "choice", "expected"),
    [
        ("退款", "第一个", "联系商家"),
        ("退款", "第二个", "退款进度或到账时间"),
        ("我买错了", "第一个", "取消订单"),
        ("我想改地址还想查发货", "第一个", "地址簿"),
    ],
)
def test_topic_choices_take_precedence_over_product_ordinals(
    shop, question, choice, expected
):
    with shop.connect() as ws:
        ws.send_json({"text": question})
        context = ws.receive_json()["context"]
    assert context
    with shop.connect() as ws:
        ws.send_json({"text": choice, "context": context})
        assert expected in ws.receive_json()["text"]
    assert not shop.model.bound


def test_ambiguous_progress_and_ordered_invoice_questions(shop):
    for question, prompt, choice in (
        ("查进度", "退款进度，还是物流进度", "第二个"),
        ("我想开发票还想查物流", "开发票和查物流", "第二件"),
        ("我想查物流还想开票", "查物流和开发票", "第一件"),
    ):
        with shop.connect() as ws:
            ws.send_json({"text": question})
            first = ws.receive_json()
            assert prompt in first["text"] and first["remember"]
        with shop.connect() as ws:
            ws.send_json({"text": choice, "context": first["context"]})
            assert "快递所在城市" in ws.receive_json()["text"]
    assert not shop.model.bound


def test_refund_topic_survives_an_unavailable_policy_answer(shop):
    shop.model.responses = [
        call("rag_search", question="能不能退款"),
        AIMessage(content="请咨询商家。"),
    ]
    with shop.connect() as ws:
        ws.send_json({"text": "能不能退款"})
        first = ws.receive_json()
        assert "可靠信息" in first["text"]
        assert first["context"].endswith("/POLICY.refund")
    for question, expected in (("那怎么申请", "联系商家"), ("那怎么取消", "撤回售后")):
        with shop.connect() as ws:
            ws.send_json({"text": question, "context": first["context"]})
            assert expected in ws.receive_json()["text"]
    shop.search.assert_called_once()


def test_uncertain_turns_retain_only_the_right_topic_and_never_start_a_read(shop):
    context = None
    for text, reply in [
        ("退款", "办理售后"),
        ("第三个", "只有两项"),
        ("第二个", "退款进度或到账时间"),
        ("转员工", "人工客服吗"),
        ("是，先别转", "不转人工"),
        ("我没问订单状态", "停在这里"),
        ("不是让你查购物车", "停在这里"),
        ("没量已查订单", "暂时没有查询"),
        ("是的", "暂时没有查询"),
        ("是，先别查", "停在这里"),
        ("我下的单现在出控了吗", "是否已出库"),
        ("先不查", "停在这里"),
        ("这三现在到哪一步了", "暂时没有查询"),
        ("快递签收了没，收到怎么办", "实际没拿到"),
        ("我没拿到", "先别确认收货"),
    ]:
        with shop.connect() as ws:
            ws.send_json({"text": text, "context": context})
            result = ws.receive_json()
            assert result["type"] == "answer" and reply in result["text"]
            context = result.get("context")
    assert not shop.model.bound
    shop.search.assert_not_called()


@pytest.mark.parametrize(
    ("turns", "op", "snapshot", "words"),
    [
        (["没量已查订单", "查订单"], "order", {"status": "1"}, "已支付"),
        (
            ["没量已查我的购物车", "查购物车"],
            "cart",
            {"quantity": 0, "total": 0},
            "空的",
        ),
        (["购物车不用验，帮我查一下订单。"], "order", {"status": "1"}, "已支付"),
        (["转人工，先别转，帮我查订单"], "order", {"status": "1"}, "已支付"),
    ],
)
def test_only_the_explicitly_requested_lookup_crosses_the_voice_socket(
    shop, turns, op, snapshot, words
):
    context = None
    for text in turns[:-1]:
        with shop.connect() as ws:
            ws.send_json({"text": text, "context": context})
            prompt = ws.receive_json()
            assert prompt["type"] == "answer" and prompt["context"]
            context = prompt["context"]
    with shop.connect() as ws:
        ws.send_json({"text": turns[-1], "context": context})
        assert ws.receive_json() == {"type": "lookup", "op": op}
        ws.send_json(snapshot)
        result = ws.receive_json()
        assert result["type"] == "answer" and words in result["text"]
    assert not shop.model.bound


@pytest.mark.parametrize("relevant", [True, False])
def test_policy_ordinal_after_reconnect_requires_refund_evidence(shop, relevant):
    context = None
    for question in ("怎么退款", "可以吗", "第三个"):
        with shop.connect() as ws:
            ws.send_json({"text": question, "context": context})
            reply = ws.receive_json()
            context = reply["context"]
            assert context
    assert "能不能退款" in reply["text"] and reply["remember"]
    assert not shop.model.bound
    answer = "退款条件以商品页说明为准。" if relevant else "在订单详情页申请电子发票。"
    shop.search.return_value = [[{"entity": {"content": answer}}]]
    shop.model.responses = [
        call("rag_search", question="退款条件是什么"),
        AIMessage(content=answer),
    ]
    # Simulate losing the previous history while retaining the validated menu.
    with shop.connect() as ws:
        ws.send_json({"text": "第一个", "context": context})
        result = ws.receive_json()
        assert result["context"].endswith("/POLICY.refund")
        if relevant:
            assert result["text"] == answer
        else:
            assert "可靠信息" in result["text"]
    shop.search.assert_called_once()
    assert all(names == {"rag_search"} for names in shop.model.bound)


def test_search_and_followup_can_only_read_shown_products(shop):
    shop.model.responses = [
        call("search_goods", keyword="耳机"),
        AIMessage(content="有两款耳机，第一款是黑色耳机，第二款是白色耳机。"),
        call("get_goods_detail", goods_id=23),
        AIMessage(content="白色耳机售价九十九元。"),
    ]
    items = [
        {"id": 9, "name": "黑色耳机", "price": 55},
        {"id": 23, "name": "白色耳机", "price": 99},
    ]
    with shop.connect() as ws:
        ws.send_json({"text": "帮我推荐百元以内的耳机"})
        assert ws.receive_json() == {
            "type": "lookup",
            "op": "search",
            "keyword": "耳机",
        }
        ws.send_json({"items": items})
        result = ws.receive_json()
        assert result["remember"] and "两款" in result["text"]
    with shop.connect() as ws:
        ws.send_json(
            {
                "text": "第二款比第一款贵吗",
                "history": [
                    {
                        "question": "帮我推荐百元以内的耳机",
                        "answer": result["text"],
                        "products": result["products"],
                    }
                ],
            }
        )
        assert ws.receive_json() == {"type": "lookup", "op": "detail", "goods_id": 23}
        ws.send_json({"items": [items[1]]})
        assert "九十九" in ws.receive_json()["text"]
    assert shop.model.bound == [{"search_goods", "get_goods_detail", "rag_search"}] * 4


def test_simple_search_and_price_followup_bypass_model(shop):
    items = [
        {"id": 4, "name": "蓝牙耳机", "price": 59.9},
        {"id": 15, "name": "有线耳机", "price": 18},
    ]
    with shop.connect() as ws:
        ws.send_json({"text": "帮我搜一下耳机"})
        assert ws.receive_json() == {
            "type": "lookup",
            "op": "search",
            "keyword": "耳机",
        }
        ws.send_json({"items": items})
        result = ws.receive_json()
        assert "59.9元" in result["text"] and "18元" in result["text"]
    history = [
        {
            "question": "帮我搜一下耳机",
            "answer": result["text"],
            "products": result["products"],
        }
    ]
    with shop.connect() as ws:
        ws.send_json({"text": "第二款多少钱", "history": history})
        assert ws.receive_json() == {"type": "lookup", "op": "detail", "goods_id": 15}
        ws.send_json({"items": [items[1]]})
        assert "有线耳机" in ws.receive_json()["text"]
    with shop.connect() as ws:
        ws.send_json({"text": "第三款呢", "history": history})
        assert "没有这一项" in ws.receive_json()["text"]
    assert not shop.model.bound


@pytest.mark.parametrize(
    "text",
    [
        "帮我搜百元以内的耳机",
        "推荐一款耳机",
        "搜索我的订单",
        "帮我找一下这个",
        "帮我搜13800000000",
    ],
)
def test_no_partial_match_on_sensitive_or_qualified_search(text):
    assert support_gateway.search_keyword(text) is None


def test_reuses_existing_rag_and_rejects_empty_results(shop):
    shop.model.responses = [
        call("rag_search", question="发票在哪开"),
        AIMessage(content="在订单详情页申请。"),
    ]
    with shop.connect() as ws:
        ws.send_json({"text": "电子发票怎么开"})
        assert ws.receive_json()["text"] == "在订单详情页申请。"
    shop.search.assert_called_once()
    assert shop.model.bound == [{"rag_search"}] * 2
    shop.search.return_value = [[]]
    with shop.connect() as ws:
        ws.send_json({"text": "发票怎么开"})
        assert "未找到" in ws.receive_json()["text"]


def test_unrelated_nearest_neighbour_is_not_evidence_for_a_policy(shop):
    shop.model.responses = [
        call("rag_search", question="怎么开票"),
        AIMessage(content="可以在商品页开票。"),
    ]
    shop.search.return_value = [[{"entity": {"content": "去个人中心修改收货地址。"}}]]
    with shop.connect() as ws:
        ws.send_json({"text": "发票怎么开"})
        assert "可靠信息" in ws.receive_json()["text"]


@pytest.mark.parametrize(
    ("document", "spoken", "allowed"),
    [
        ("可以申请电子发票。", "符合条件就可以退货。", False),
        ("请向商家咨询退货条件。", "七天无理由退货。", False),
        ("退货期限为17天。", "退货期限为7天。", False),
        ("退货处理需要3-5个工作日。", "退货处理需要5个工作日。", False),
        ("退货处理需要3-5个工作日。", "退货处理需要3-5个工作日。", True),
        ("退货期限为7天。", "退货期限为7天。", True),
    ],
)
def test_voice_policy_claim_requires_matching_topic_and_duration(
    shop, document, spoken, allowed
):
    shop.model.responses = [
        call("rag_search", question="退货条件"),
        AIMessage(content=spoken),
    ]
    shop.search.return_value = [[{"entity": {"content": document}}]]
    with shop.connect() as ws:
        ws.send_json({"text": "能不能退货"})
        answer = ws.receive_json()["text"]
        assert (answer == spoken) is allowed
        if not allowed:
            assert "可靠信息" in answer


def test_no_fabricated_price_or_ordinal_without_previous_choices(shop):
    shop.model.responses = [
        call("search_goods", keyword="耳机"),
        AIMessage(content="有线耳机只要19元。"),
    ]
    with shop.connect() as ws:
        ws.send_json({"text": "推荐一款百元以内的耳机"})
        assert ws.receive_json()["op"] == "search"
        ws.send_json({"items": [{"id": 5, "name": "有线耳机", "price": 99}]})
        assert "19元" not in ws.receive_json()["text"]
    with shop.connect() as ws:
        ws.send_json({"text": "第二款多少钱"})
        assert "商品名" in ws.receive_json()["text"]


def test_followup_follows_spoken_order_instead_of_search_rank(shop):
    shop.model.responses = [
        call("search_goods", keyword="耳机"),
        AIMessage(content="先看蓝牙耳机，再看有线耳机。"),
    ]
    with shop.connect() as ws:
        ws.send_json({"text": "帮我推荐一款便宜的耳机"})
        assert ws.receive_json()["op"] == "search"
        ws.send_json(
            {
                "items": [
                    {"id": 5, "name": "有线耳机", "price": 99},
                    {"id": 6, "name": "蓝牙耳机", "price": 49},
                ]
            }
        )
        assert [p["id"] for p in ws.receive_json()["products"]] == [6, 5]


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("add_to_cart", {"goods_id": 34, "count": 1}),
        ("cancel_order", {"order_no": "HM123456789"}),
        ("get_my_orders", {}),
        ("view_cart", {}),
        ("invented", {}),
        ("get_goods_detail", {"goods_id": 34}),
        ("search_goods", {"keyword": "手机", "token": "other"}),
    ],
)
def test_model_cannot_bypass_dispatch_allowlist_or_trigger_interrupts(shop, name, args):
    shop.model.responses = [call(name, **args), AIMessage(content="已替你办理")]
    with shop.connect() as ws:
        ws.send_json({"text": "查找一款耳机"})
        assert ws.receive_json()["text"] == READ_ONLY
    assert shop.model.bound and not {"cancel_order", "add_to_cart"}.intersection(
        shop.model.bound[0]
    )


@pytest.mark.parametrize(
    "fabricated", ["[CONFIRM] 下单", "已帮你取消订单。", "已成功加入购物车"]
)
def test_discard_fabricated_confirmation_even_after_a_read(shop, fabricated):
    shop.model.responses = [
        call("rag_search", question="发票"),
        AIMessage(content=fabricated),
    ]
    with shop.connect() as ws:
        ws.send_json({"text": "发票怎么开"})
        assert fabricated not in ws.receive_json()["text"]


def test_disconnected_voice_turn_cancels_model(monkeypatch):
    async def run():
        ready = asyncio.Event()
        cancelled = asyncio.Event()

        async def query(*args):
            ready.set()
            try:
                await asyncio.sleep(60)
            finally:
                cancelled.set()

        async def disconnect():
            await ready.wait()
            raise WebSocketDisconnect()

        monkeypatch.setattr(voice, "answer", query)
        channel = voice.TurnChannel(SimpleNamespace(receive_text=disconnect))
        with pytest.raises(WebSocketDisconnect):
            await asyncio.wait_for(channel.run(voice.VoiceTurn(text="查询")), timeout=1)
        assert cancelled.is_set()

    asyncio.run(run())
