import json
from itertools import product
from pathlib import Path

import pytest

from support_router.api import DEFAULT_DIR
from support_router.engine import Knowledge, Router, Turn

MALL = Router.load(DEFAULT_DIR / "hivemall.json")
SCHOOL = Router.load(DEFAULT_DIR / "academy.json")
CASES = json.loads(Path(__file__).with_name("hivemall_cases.json").read_text(encoding="utf8"))
SPOKEN = json.loads(Path(__file__).with_name("hivemall_spoken.json").read_text(encoding="utf8"))


@pytest.mark.parametrize("conversation", CASES + SPOKEN)
def test_conversation(conversation):
    context = None
    for text, expected in conversation:
        result = MALL.route(Turn(text=text, context=context))
        assert result.intent == expected, (text, context, result)
        context = result.context


@pytest.mark.parametrize(
    "phrase",
    [
        "先别帮我读购物车",
        "不要给我读购物车",
        "我不要听购物车里面有什么",
        "不要告诉我购物车里有什么",
        "别念订单号",
        "取消查询购物车",
        "别推荐手机",
        "我没有要求你查看购物车",
        "我不需要你告诉我购物车里有什么",
        "购物车先别查",
        "查购物车，别念了",
        "我的购物车你先别读",
        "请查询购物车，不要输出结果",
        "我的订单不要播报",
        "别，念一下购物车",
        "不要，帮我查订单",
        "别把我的订单念出来",
        "不要跟我讲我的订单状态",
        "不用说，购物车里有什么",
        "别让我听到这笔订单状态",
        "我不希望你访问购物车里的东西",
        "不用提我购物车里的东西",
        "我没有授权你查订单状态",
        "你别告诉他我购物车有什么",
        "不要再把我订单状态讲一遍",
        "别让其他人知道我的购物车里有什么",
        "购物车里的商品你先不要说",
        "购物车里有什么我不想听",
        "我下的单现在出控了吗？",
        "这三现在到哪一步了？",
        "购物车不用验。",
    ],
)
def test_private_reads_require_positive_intent(phrase):
    prior = MALL.route(Turn(text="查订单状态")).context
    for context in (None, prior):
        assert MALL.route(Turn(text=phrase, context=context)).action is None


@pytest.mark.parametrize("verb", ["验", "念", "面", "读"])
def test_declined_cart_and_explicit_order_query_read_only_the_order(verb):
    for prior in (None, "查订单状态", "退款", "我想改地址，还想查发货"):
        context = MALL.route(Turn(text=prior)).context if prior else None
        text = f"购物车不用{verb}，帮我查一下订单。"
        assert MALL.route(Turn(text=text, context=context)).action == "order.status"


def test_denied_reads_with_objects_on_either_side_of_the_verb():
    for topic, denial, verb in product(
        ("我的订单状态", "我购物车里的商品"),
        ("别", "不要", "不需要", "禁止", "不允许", "我不希望你"),
        ("念出来", "讲出来", "告诉别人", "读出来", "公开", "说出来"),
    ):
        for sentence in (
            denial + "把" + topic + verb,
            topic + "你" + denial + verb,
            denial + "再" + verb + topic,
        ):
            result = MALL.route(Turn(text=sentence))
            assert result.intent == "STOP" and result.action is None, sentence


def test_mixed_read_permissions_with_and_without_asr_punctuation():
    topics = {"我的订单状态": "order.status", "我的购物车": "cart.view"}
    denials = [
        "不要",
        "先别",
        "我不想",
        "请不用",
        "没让你",
        "不需要你",
        "不要帮我",
        "不用给我",
        "我没说要",
        "我没有要求你",
        "不允许你",
        "千万别",
        "先不要再",
        "不用你帮我",
    ]
    verbs = [
        "查",
        "查看",
        "念",
        "读一下",
        "告诉我",
        "播报",
        "查一下",
        "列出",
        "看一下",
        "查询",
        "朗读",
        "展示",
    ]
    for prefix, verb, target in product(denials, verbs, topics):
        text = prefix + verb + target
        assert MALL.route(Turn(text=text)).action is None, text
    requests = [
        "麻烦你",
        "帮忙",
        "能不能",
        "现在帮我",
        "我要",
        "请",
        "请帮我",
        "可以帮我",
        "给我",
        "先",
    ]
    for target, action in topics.items():
        for prefix, verb in product(requests, ["查", "查看", "看一下", "查一下", "查询"]):
            text = prefix + verb + target
            assert MALL.route(Turn(text=text)).action == action, text
        other = next(name for name in topics if name != target)
        for negative, separator in product(
            ["不要查", "不用查", "先别念", "别看", "我没让你查", "不用帮我查"],
            ["，", "。", "然后", "但是", ""],
        ):
            yes, no = "帮我查" + target, negative + other
            for text in (yes + separator + no, no + separator + yes):
                assert MALL.route(Turn(text=text)).action == action, text


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("先别看购物车，查订单", "STATUS"),
        ("查订单，别播报购物车", "STATUS"),
        ("我先不查订单了想看购物车", "CART_VIEW"),
        ("我不想取消订单请查订单", "STATUS"),
        ("查物流不要退款", "TRACKING"),
        ("查物流，不是要开票", "TRACKING"),
        ("我想看购物车，不用查订单", "CART_VIEW"),
        ("我不是申请退款，是查进度", "AFTERSALE"),
        ("这个天气怎么样", "CLARIFY"),
        ("地址填错了怎么办", "ADDRESS"),
        ("打开购物车", "CART_OPEN"),
        ("购物车怎么结算", "BUY"),
        ("我的退款申请还能撤销吗", "REFUND_WITHDRAW"),
        ("退款需要什么条件", "POLICY"),
        ("退款需要几个工作日", "AFTERSALE"),
        ("你能听到我说话吗", "HELLO"),
        ("推荐一下冰箱", "PRODUCT_SEARCH"),
    ],
)
def test_distinguish_topics(phrase, expected):
    assert MALL.route(Turn(text=phrase)).intent == expected


@pytest.mark.parametrize(
    ("heard", "choice", "expected"),
    [
        ("转员工", "是的", "HANDOFF"),
        ("转员工", "不是", "NO_HANDOFF"),
        ("我想改收获地址", "对", "ADDRESS"),
        ("我要推款", "第二项", "AFTERSALE"),
    ],
)
def test_uncertain_asr_does_not_immediately_trigger_an_action(heard, choice, expected):
    initial = MALL.route(Turn(text=heard))
    assert initial.kind == "clarify"
    assert initial.action is None and initial.context
    assert MALL.route(Turn(text=choice, context=initial.context)).intent == expected
    assert MALL.route(Turn(text=choice)).action is None


@pytest.mark.parametrize(
    ("first", "choice", "expected"),
    [
        ("能不能退款", "那怎么申请", "REFUND_GUIDE"),
        ("能不能退款", "那怎么取消", "REFUND_WITHDRAW"),
        ("可以退吗", "退款", "POLICY"),
        ("能不能退货", "怎么操作", "REFUND_GUIDE"),
        ("查进度", "第二个", "TRACKING"),
        ("查进度", "退款", "AFTERSALE"),
        ("查进度", "前者", "AFTERSALE"),
        ("我要开票还要查物流", "第二件", "TRACKING"),
        ("我要开票还要查物流", "第一个", "POLICY"),
        ("我想查物流还想开票", "第一件", "TRACKING"),
        ("我想查物流，还想开票", "第二件", "POLICY"),
    ],
)
def test_scoped_followups(first, choice, expected):
    prompt = MALL.route(Turn(text=first))
    assert prompt.context and prompt.action is None
    answer = MALL.route(Turn(text=choice, context=prompt.context))
    assert answer.intent == expected and answer.source == "followup"
    assert answer.action is None


@pytest.mark.parametrize(
    ("question", "options"),
    [
        ("我想查物流还想开票", ["tracking", "invoice"]),
        ("我想开发票还想查物流", ["invoice", "tracking"]),
        ("查进度", ["refundProgress", "tracking"]),
    ],
)
def test_clarification_buttons_follow_spoken_order(question, options):
    result = MALL.route(Turn(text=question))
    assert result.options == options
    assert result.action is None


def test_scoped_followups_clear_when_the_subject_changes():
    policy = MALL.route(Turn(text="能不能退款"))
    still = MALL.route(Turn(text="可以吗", context=policy.context))
    assert still.context == policy.context
    assert MALL.route(Turn(text="怎么弄", context=still.context)).intent == "REFUND_GUIDE"
    for phrase in ("退货运费谁付", "退款，说错了，发票怎么开", "保修多久"):
        other = MALL.route(Turn(text=phrase, context=policy.context))
        assert other.intent == policy.intent == "POLICY"
        assert other.context != policy.context
        assert MALL.route(Turn(text="那怎么申请", context=other.context)).intent == "CLARIFY"
    for context in ("hivemall/old/POLICY.refund", MALL.prefix + "POLICY.unknown"):
        assert MALL.route(Turn(text="那怎么申请", context=context)).intent == "CLARIFY"
    mixed = MALL.route(Turn(text="我想查物流还想开票还要改地址"))
    assert mixed.intent == "MULTI_OTHER" and not mixed.context


def test_scoped_followups_reject_duplicate_or_unconditional_topics():
    broken = MALL.spec.model_copy(deep=True)
    scoped = next(f for f in broken.followups if f.topic)
    broken.followups.append(scoped)
    with pytest.raises(ValueError, match="重复"):
        Router(broken, "test")
    broken.followups.pop()
    scoped.topic.pattern = ".*"
    with pytest.raises(ValueError, match="空输入"):
        Router(broken, "test")


def test_scopes_are_project_specific():
    broken = MALL.spec.model_copy(deep=True)
    broken.denial_scopes["STOP"]["未知业务"] = ["MISSING_INTENT"]
    with pytest.raises(ValueError, match="未定义"):
        Router(broken, "test")
    assert SCHOOL.route(Turn(text="转员工")).kind == "fallback"


def test_context_survives_cross_platform_checkouts(tmp_path: Path):
    path = tmp_path / "hivemall.json"
    source = (DEFAULT_DIR / path.name).read_text(encoding="utf-8-sig")
    path.write_bytes(source.encode("utf-8"))
    first = Router.load(path)
    context = first.route(Turn(text="退款")).context
    path.write_bytes(source.replace("\n", "\r\n").encode("utf-8-sig"))
    second = Router.load(path)
    assert second.revision == first.revision
    assert second.route(Turn(text="查进度", context=context)).intent == "AFTERSALE"


def test_same_words_different_customers_and_projects():
    mall = MALL.route(Turn(text="退款"))
    school = SCHOOL.route(Turn(text="退款"))
    assert mall.context and school.context and mall.context != school.context
    assert "退课" in SCHOOL.route(Turn(text="查进度", context=school.context)).reply
    assert "支付渠道" in MALL.route(Turn(text="查进度", context=mall.context)).reply
    for context in (None, school.context, "hivemall/old/CLARIFY_REFUND"):
        assert MALL.route(Turn(text="查进度", context=context)).kind == "fallback"
    assert SCHOOL.route(Turn(text="查进度", context=mall.context)).kind == "fallback"
    assert SCHOOL.route(Turn(text="发货了吗")).kind == "fallback"
    assert MALL.route(Turn(text="怎么看课程回放")).kind == "fallback"


def test_actions_are_suggestions():
    assert MALL.route(Turn(text="发货了吗")).action == "order.status"
    assert MALL.route(Turn(text="帮我取消订单")).action == "order.cancel_guide"
    assert SCHOOL.route(Turn(text="看回放")).action == "course.replay"
    for text in ["不要取消订单", "不想退货", "不要取消退款", "不要转人工", "嗯，对"]:
        assert MALL.route(Turn(text=text)).action is None


def test_route_reasons_and_no_context_after_new_topic():
    start = MALL.route(Turn(text="退款"))
    assert start.source == "exact"
    followup = MALL.route(Turn(text="查进度", context=start.context))
    assert followup.source == "followup"
    assert MALL.route(Turn(text="呃随便", context=start.context)).context is None
    assert MALL.route(Turn(text="查物流")).source == "rule"
    assert MALL.route(Turn(text="我想查物流，另外想开票")).source == "combination"


def test_project_needs_no_code_changes():
    spec = Knowledge.model_validate(
        {
            "project": "library",
            "fallback": "OTHER",
            "intents": {
                "OPEN": {
                    "kind": "answer",
                    "examples": ["几点开门", "营业时间"],
                    "reply": "周二上午九点开放。",
                },
                "OTHER": {"kind": "fallback", "reply": "可以问我开放时间。"},
            },
        }
    )
    library = Router(spec, "test")
    assert library.route(Turn(text="几点 开门？")).intent == "OPEN"
    assert library.route(Turn(text="退款")).intent == "OTHER"
    spec.intents["OTHER"].examples = ["几点开门"]
    with pytest.raises(ValueError, match="重复"):
        Router(spec, "test")
