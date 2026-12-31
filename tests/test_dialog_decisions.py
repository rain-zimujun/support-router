"""Safety and conversation contracts shared by text and voice."""

from copy import deepcopy

import pytest

from support_router.api import DEFAULT_DIR
from support_router.engine import Check, Router, Turn

mall = Router.load(DEFAULT_DIR / "hivemall.json")


def dialog(*utterances):
    result = None
    for text in utterances:
        result = mall.route(Turn(text=text, context=result.context if result else None))
    return result


@pytest.mark.parametrize(
    "text",
    [
        "不是让你查购物车",
        "我没要你查我的订单",
        "我没问订单状态",
        "我没问购物车里有几件",
        "不是问这单发货了没",
        "订单状态不用说了",
        "我不需要订单状态",
        "别帮我，查订单",
        "不是让你查，订单",
        "没让你，查订单",
        "没叫你查，购物车里有什么",
        "查订单，先别",
        "帮我查订单，现在不用了",
        "查订单，我没问",
        "请帮我查购物车，暂时不要",
        "帮我查购物车，先别读了",
        "查购物车，等等不用了",
        "帮我查订单现在不用了",
        "查一下订单算了先不要了",
        "查一下订单。算了先不要了。",
        "查购物车现在不用了",
        "订单别查购物车也先别查",
        "购物车先不用念订单也别查",
    ],
)
def test_explicit_refusals_cancel_a_pending_lookup(text):
    for history in [(), ("查订单状态",), ("查进度",), ("怎么退款", "可以吗")]:
        result = dialog(*history, text)
        assert result.intent == "STOP"
        assert not result.action and not result.context


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("这单还没出库吗", "STATUS"),
        ("我没收到货，帮我查订单", "STATUS"),
        ("我没查到订单状态", "ORDER_GUIDE"),
        ("怎么查订单状态", "ORDER_GUIDE"),
        ("我没看到我的订单", "ORDER_GUIDE"),
        ("怎么查我的购物车", "CART_OPEN"),
        ("我没有收到发票", "POLICY"),
        ("没让你查快递，查一下订单", "STATUS"),
        ("不是让你查订单，是查购物车", "CART_VIEW"),
        ("我没要你查订单，帮我查购物车", "CART_VIEW"),
        ("先别查购物车，帮我查订单", "STATUS"),
        ("购物车不用验帮我查一下订单", "STATUS"),
        ("订单先不念看看我的购物车", "CART_VIEW"),
        ("先别查订单看看购物车", "CART_VIEW"),
        ("查订单先不要看购物车", "STATUS"),
        ("订单不用念，帮我查一下购物车", "CART_VIEW"),
        ("查订单，先不查了，再查一下购物车", "CART_VIEW"),
        ("帮我查购物车，我没让你查我的订单", "CART_VIEW"),
        ("查订单，先别转账", "STATUS"),
        ("我没问订单状态，我是想退货", "CLARIFY_REFUND"),
    ],
)
def test_a_negated_fact_or_another_object_is_not_a_blanket_refusal(text, intent):
    assert dialog(text).intent == intent


@pytest.mark.parametrize(
    ("turns", "expected"),
    [
        (("转员工", "是，先别转"), "NO_HANDOFF"),
        (("转员工", "是先别转"), "NO_HANDOFF"),
        (("转员工", "对，还是不要赚了"), "NO_HANDOFF"),
        (("转员工", "不用赚了"), "NO_HANDOFF"),
        (("转员工", "对，我想查订单"), "STATUS"),
        (("转员工", "是，还是帮我转人工吧"), "HANDOFF"),
        (("转员工", "是。"), "HANDOFF"),
        (("转员工", "不对"), "NO_HANDOFF"),
        (("转员工", "对"), "HANDOFF"),
        (("帮我转人工，先别转",), "NO_HANDOFF"),
        (("帮我转人工，不转了",), "NO_HANDOFF"),
        (("转人工先别转了",), "NO_HANDOFF"),
        (("转人工，先别转，帮我查订单",), "STATUS"),
        (("转人工，先别转，还是帮我转人工",), "HANDOFF"),
        (("转人工，先别转账",), "HANDOFF"),
        (("能不能转人工", "帮我转吧"), "HANDOFF"),
        (("我要退货，另外想转人工",), "RETURN_NO_SEAT"),
        (("我要退货，另外想转人工，先别转",), "REFUND_GUIDE"),
    ],
)
def test_retractions_follow_the_right_object_and_the_last_request(turns, expected):
    result = dialog(*turns)
    assert result.intent == expected
    assert (result.action == "handoff") == (expected == "HANDOFF")


def test_handoff_availability_and_a_second_request_are_not_lost():
    for text in (
        "能不能转人工",
        "怎么找人工客服",
        "能帮我转人工吗",
        "能转真人客服吗",
        "有人工服务吗",
    ):
        guide = dialog(text)
        assert guide.intent == "HANDOFF_GUIDE" and not guide.action
        assert "没有接入" in guide.reply and "handoff" not in guide.options
    combined = dialog("我要退货，另外想转人工")
    assert not combined.action
    assert "人工坐席" in combined.reply and "退换货" in combined.reply


@pytest.mark.parametrize(
    ("first", "answer"),
    [
        ("转员工", "对，我还没说完"),
        ("转员工", "是，先等等我"),
        ("转员工", "是的，先别转账"),
        ("没量已查订单", "查一下，等一下"),
        ("美角你查购物车", "帮我查，先等等"),
    ],
)
def test_a_fragment_cannot_confirm_an_action_if_the_caller_keeps_talking(first, answer):
    assert not dialog(first, answer).action
    assert dialog("不用赚了").intent != "NO_HANDOFF"


@pytest.mark.parametrize(
    ("start", "first", "second"),
    [
        ("退款", "REFUND_GUIDE", "AFTERSALE"),
        ("退货", "REFUND_GUIDE", "AFTERSALE"),
        ("我要推款", "REFUND_GUIDE", "AFTERSALE"),
        ("查进度", "AFTERSALE", "TRACKING"),
        ("我想开发票还想查物流", "POLICY", "TRACKING"),
        ("查物流还想开票", "TRACKING", "POLICY"),
        ("我买错了", "CANCEL_GUIDE", "REFUND_GUIDE"),
        ("我要取消", "CANCEL_GUIDE", "REFUND_WITHDRAW"),
        ("我想改地址还想查发货", "ADDRESS", "STATUS"),
        ("快递签收了没，收到怎么办？", "MISSING", "ACK_RECEIPT"),
    ],
)
def test_invalid_rank_repeats_the_displayed_order_and_allows_retry(start, first, second):
    prompt = dialog(start)
    assert len(prompt.options) == 2 and prompt.context
    for out_of_range in ("第三个", "那我选第４项吧", "第十个", "0"):
        retry = dialog(start, out_of_range)
        assert retry.source == "followup" and not retry.action
        assert retry.context == prompt.context and retry.options == prompt.options
        assert "只有两项" in retry.reply and retry.reply.endswith(prompt.reply)
        assert dialog(start, out_of_range, "第一个").intent == first
        assert dialog(start, out_of_range, "第二件").intent == second
        assert dialog(start, out_of_range, "那我就选第二个吧").intent == second


def test_menu_context_expires_on_new_topic_or_revision():
    prompt = dialog("退款")
    assert dialog("退款", "第三个", "怎么撤回").intent == "REFUND_WITHDRAW"
    assert dialog("退款", "发票怎么开", "第三个").intent == "REFERENCE"
    assert dialog("退款", "第三个", "请帮我查一下订单").action == "order.status"
    for ctx in (
        None,
        "hivemall/obsolete/CLARIFY_REFUND",
        "academy/other/CLARIFY_REFUND",
    ):
        fresh = mall.route(Turn(text="第三个", context=ctx))
        assert fresh.intent == "REFERENCE" and not fresh.action
    assert dialog("退款", "第三款耳机多少钱").context != prompt.context
    assert dialog("查订单", "第三个").intent == "REFERENCE"


def test_eligibility_is_clarified_without_promising_a_refund():
    flow = ("怎么退款", "可以吗")
    prompt = dialog(*flow)
    assert prompt.kind == "clarify" and not prompt.action
    assert prompt.options == ["refundPolicy", "refundGuide"]
    for choice in ("退款条件", "第一个", "前者"):
        result = dialog(*flow, "第三个", choice)
        assert result.intent == "POLICY" and result.context.endswith("/POLICY.refund")
        assert dialog(*flow, choice, "那怎么取消").intent == "REFUND_WITHDRAW"
    assert dialog(*flow, "怎么申请").intent == "REFUND_GUIDE"
    assert dialog(*flow, "第二项").intent == "REFUND_GUIDE"
    assert dialog(*flow, "发票怎么开").context != dialog(*flow, "第一个").context
    assert dialog(*flow, "先不查").action is None


@pytest.mark.parametrize(
    ("heard", "ask", "explicit", "intent"),
    [
        ("没量已查订单", "ASK_ORDER", "查订单", "STATUS"),
        ("每缴已查订单", "ASK_ORDER", "查订单", "STATUS"),
        ("美角你查订单", "ASK_ORDER", "查订单", "STATUS"),
        ("我们让你查订单", "ASK_ORDER", "查订单", "STATUS"),
        ("没量已查我的购物车", "ASK_CART", "查购物车", "CART_VIEW"),
        ("麻烦你截查购物车", "ASK_CART", "查购物车", "CART_VIEW"),
        ("我想知道我的购物车", "ASK_CART", "查购物车", "CART_VIEW"),
        ("没量已查快递。", "ASK_TRACK", "查快递", "TRACKING"),
        ("这三现在到哪一步了？", "ASK_ORDER", "查订单", "STATUS"),
        ("我下的单现在出控了吗？", "ASK_SHIP", "查订单", "STATUS"),
        ("先不要看购物车订单发货了吗？", "ASK_SHIP", "查订单", "STATUS"),
        ("不要查订单购物车里有几件", "ASK_CART", "查购物车", "CART_VIEW"),
    ],
)
def test_uncertain_lookup_needs_an_explicit_request(heard, ask, explicit, intent):
    prompt = dialog(heard)
    assert prompt.kind == "clarify" and prompt.intent == ask and not prompt.action
    assert "skipLookup" in prompt.options
    for response in ("对", "是的", "先不查", "是，先别查"):
        assert not dialog(heard, response).action
    assert dialog(heard, "先不查").intent == "STOP"
    assert dialog(heard, explicit).intent == intent


@pytest.mark.parametrize("heard", ["快递签收了没，收到怎么办？", "我的包裹收了。"])
def test_ambiguous_delivery_requires_the_customer_to_resolve_it(heard):
    first = dialog(heard)
    assert first.intent == "ASK_RECEIPT" and first.options == [
        "notReceived",
        "received",
    ]
    assert dialog(heard, "没拿到").intent == "MISSING"
    assert dialog(heard, "已经收到了").intent == "ACK_RECEIPT"
    assert dialog(heard, "是").intent == "ASK_RECEIPT"
    assert dialog("快递签收了没收到怎么办").intent == "MISSING"
    assert dialog("我的包裹丢了").intent == "MISSING"


@pytest.mark.parametrize("fragment", ["订单不用念购物车查一下", "购物车别查订单发货了吗"])
def test_two_objects_with_no_clear_boundary_need_a_named_target(fragment):
    for short in ("是", "查一下", "第一个", "第二个"):
        assert dialog(fragment, short).intent == "ASK_LOOKUP"
    assert dialog(fragment, "先不查").intent == "STOP"
    assert dialog(fragment, "查订单").action == "order.status"
    assert dialog(fragment, "查购物车").action == "cart.view"


@pytest.mark.parametrize("invalid", [[], [""], ["[,。]", "(查)"], ["[,。]", "a*"]])
def test_split_boundaries_have_the_same_validation_as_a_single_expression(invalid):
    spec = deepcopy(mall.spec)
    spec.boundary = invalid
    with pytest.raises(ValueError, match="分句"):
        Router(spec, "test")


def test_config_cannot_promote_a_clarification_or_retry_to_an_action():
    spec = deepcopy(mall.spec)
    spec.checks.append(Check(pattern=".", targets={"TRACKING": "STATUS"}))
    with pytest.raises(ValueError, match="澄清"):
        Router(spec, "test")
    spec = deepcopy(mall.spec)
    spec.choice_retry.after.append("STATUS")
    with pytest.raises(ValueError, match="重选"):
        Router(spec, "test")
    spec = deepcopy(mall.spec)
    spec.intents["CLARIFY_REFUND"].reply = "问" * 600
    with pytest.raises(ValueError, match="过长"):
        Router(spec, "test")
    spec = deepcopy(mall.spec)
    spec.retractions[0].intent = "HANDOFF"
    with pytest.raises(ValueError, match="否定"):
        Router(spec, "test")
