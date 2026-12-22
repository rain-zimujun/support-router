"""
快速验证 Agent 是否能正常调用 Tools（不需要真实 Java 后端，用 mock）
运行方式：python -m pytest integrations/hivemall/tests/test_tools_mock.py
"""

from unittest.mock import MagicMock, patch

import httpx

from ..tools.cart import add_to_cart, view_cart
from ..tools.goods import get_goods_detail, search_goods
from ..tools.order import cancel_order, get_my_orders

MOCK_TOKEN = "test-token-123"
MOCK_CONFIG = {"configurable": {"user_token": MOCK_TOKEN, "thread_id": "user_1"}}

MOCK_SEARCH_RESP = {
    "resultCode": 200,
    "data": {
        "list": [
            {"goodsId": 1, "goodsName": "运动鞋A", "sellingPrice": 199.0},
            {"goodsId": 2, "goodsName": "运动鞋B", "sellingPrice": 299.0},
        ]
    },
}

MOCK_DETAIL_RESP = {
    "resultCode": 200,
    "data": {
        "goodsId": 1,
        "goodsName": "运动鞋A",
        "goodsIntro": "舒适耐穿",
        "sellingPrice": 199.0,
        "stockNum": 50,
    },
}

MOCK_CART_RESP = {
    "resultCode": 200,
    "data": [
        {
            "cartItemId": 10,
            "goodsName": "运动鞋A",
            "sellingPrice": 199.0,
            "goodsCount": 1,
        }
    ],
}

MOCK_ADD_CART_RESP = {"resultCode": 200, "message": "success"}

MOCK_ORDERS_RESP = {
    "resultCode": 200,
    "data": {
        "list": [
            {
                "orderNo": "ORDER001",
                "totalPrice": 199.0,
                "orderStatusString": "待支付",
                "createTime": "2026-08-13",
            }
        ]
    },
}

MOCK_CANCEL_RESP = {"resultCode": 200, "message": "success"}

MOCK_TOKEN_EXPIRED_RESP = {"resultCode": 416, "message": "TOKEN_EXPIRE"}


def make_mock_response(data: dict) -> MagicMock:
    m = MagicMock()
    m.json.return_value = data
    return m


# 所有 Tool 现在统一走 tools/_http.py 里的 call_api()，底层用 httpx.request，
# 所以 mock 统一打在 tools._http.httpx.request 上。
PATCH_TARGET = "integrations.hivemall.tools._http.httpx.request"


def test_search_goods():
    with patch(PATCH_TARGET, return_value=make_mock_response(MOCK_SEARCH_RESP)):
        result = search_goods.invoke({"keyword": "运动鞋"}, config=MOCK_CONFIG)
    assert "运动鞋A" in result
    print(f"[PASS] search_goods: {result}")


def test_get_goods_detail():
    with patch(PATCH_TARGET, return_value=make_mock_response(MOCK_DETAIL_RESP)):
        result = get_goods_detail.invoke({"goods_id": 1}, config=MOCK_CONFIG)
    assert "运动鞋A" in result
    print(f"[PASS] get_goods_detail: {result}")


def test_view_cart():
    with patch(PATCH_TARGET, return_value=make_mock_response(MOCK_CART_RESP)):
        result = view_cart.invoke({}, config=MOCK_CONFIG)
    assert "运动鞋A" in result
    print(f"[PASS] view_cart: {result}")


def test_add_to_cart_approved():
    # 用户同意二次确认后，才会真正发 HTTP 请求
    with (
        patch("integrations.hivemall.tools.cart.interrupt", return_value=True),
        patch(
            PATCH_TARGET, return_value=make_mock_response(MOCK_ADD_CART_RESP)
        ) as mock_req,
    ):
        result = add_to_cart.invoke({"goods_id": 1, "count": 1}, config=MOCK_CONFIG)
    assert "成功" in result
    mock_req.assert_called_once()
    print(f"[PASS] add_to_cart (approved): {result}")


def test_add_to_cart_rejected():
    # 用户拒绝二次确认时，绝不能真的发出加购请求
    with (
        patch("integrations.hivemall.tools.cart.interrupt", return_value=False),
        patch(PATCH_TARGET) as mock_req,
    ):
        result = add_to_cart.invoke({"goods_id": 1, "count": 1}, config=MOCK_CONFIG)
    assert "取消" in result
    mock_req.assert_not_called()
    print(f"[PASS] add_to_cart (rejected): {result}")


def test_get_my_orders():
    with patch(PATCH_TARGET, return_value=make_mock_response(MOCK_ORDERS_RESP)):
        result = get_my_orders.invoke({"status": None}, config=MOCK_CONFIG)
    assert "ORDER001" in result
    print(f"[PASS] get_my_orders: {result}")


def test_cancel_order_approved():
    with (
        patch("integrations.hivemall.tools.order.interrupt", return_value=True),
        patch(
            PATCH_TARGET, return_value=make_mock_response(MOCK_CANCEL_RESP)
        ) as mock_req,
    ):
        result = cancel_order.invoke({"order_no": "ORDER001"}, config=MOCK_CONFIG)
    assert "已取消" in result
    mock_req.assert_called_once()
    print(f"[PASS] cancel_order (approved): {result}")


def test_cancel_order_rejected():
    with (
        patch("integrations.hivemall.tools.order.interrupt", return_value=False),
        patch(PATCH_TARGET) as mock_req,
    ):
        result = cancel_order.invoke({"order_no": "ORDER001"}, config=MOCK_CONFIG)
    assert "未取消" in result
    mock_req.assert_not_called()
    print(f"[PASS] cancel_order (rejected): {result}")


# ---- 异常路径：网络失败 / token 过期，Tool 应该优雅降级而不是抛异常炸穿 Agent 回合 ----


def test_connect_error_degrades_gracefully():
    with patch(PATCH_TARGET, side_effect=httpx.ConnectError("boom")):
        result = search_goods.invoke({"keyword": "手机"}, config=MOCK_CONFIG)
    assert "无法访问" in result
    print(f"[PASS] connect_error degrades: {result}")


def test_timeout_degrades_gracefully():
    with patch(PATCH_TARGET, side_effect=httpx.TimeoutException("timeout")):
        result = view_cart.invoke({}, config=MOCK_CONFIG)
    assert "超时" in result
    print(f"[PASS] timeout degrades: {result}")


def test_token_expired_message():
    with patch(PATCH_TARGET, return_value=make_mock_response(MOCK_TOKEN_EXPIRED_RESP)):
        result = get_my_orders.invoke({"status": None}, config=MOCK_CONFIG)
    assert "登录已过期" in result
    print(f"[PASS] token_expired message: {result}")


if __name__ == "__main__":
    test_search_goods()
    test_get_goods_detail()
    test_view_cart()
    test_add_to_cart_approved()
    test_add_to_cart_rejected()
    test_get_my_orders()
    test_cancel_order_approved()
    test_cancel_order_rejected()
    test_connect_error_degrades_gracefully()
    test_timeout_degrades_gracefully()
    test_token_expired_message()
    print("\n所有 Tool 测试通过")
