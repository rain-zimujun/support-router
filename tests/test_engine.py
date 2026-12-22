import json
from pathlib import Path

import pytest

from support_router.api import DEFAULT_DIR
from support_router.engine import Knowledge, Router, Turn

MALL = Router.load(DEFAULT_DIR / "hivemall.json")
SCHOOL = Router.load(DEFAULT_DIR / "academy.json")
CASES = json.loads(Path(__file__).with_name("hivemall_cases.json").read_text(encoding="utf8"))


@pytest.mark.parametrize("conversation", CASES)
def test_conversation(conversation):
    context = None
    for text, expected in conversation:
        result = MALL.route(Turn(text=text, context=context))
        assert result.intent == expected, (text, context, result)
        context = result.context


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
