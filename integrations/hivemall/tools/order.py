from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.types import interrupt

from ..tools._http import ApiCallError, call_api


@tool
def get_my_orders(status: int | None, config: RunnableConfig) -> str:
    """查询我的订单列表。status: 0=待支付 1=已支付 2=配货完成 3=出库成功 4=交易成功，不传则查全部。无承运商轨迹。"""
    token = config["configurable"]["user_token"]
    params: dict = {"pageNumber": 1}
    if status is not None:
        params["status"] = status
    try:
        resp = call_api("GET", "/api/v1/order", token, params=params)
    except ApiCallError as e:
        return str(e)
    data = resp.get("data", {})
    orders = data.get("list", []) if isinstance(data, dict) else []
    result = [
        {
            "orderNo": o["orderNo"],
            "totalPrice": str(o["totalPrice"]),
            "status": o["orderStatusString"],
            "createTime": o["createTime"],
        }
        for o in orders[:5]
    ]
    return str(result) if result else "暂无订单"


@tool
def cancel_order(order_no: str, config: RunnableConfig) -> str:
    """取消订单，传入订单号。这是写操作，执行前会暂停等待用户二次确认。"""
    approved = interrupt(
        {
            "action": "cancel_order",
            "order_no": order_no,
            "message": f"确认取消订单 {order_no} 吗？",
        }
    )
    if not approved:
        return "已取消该操作（订单未取消）"

    token = config["configurable"]["user_token"]
    try:
        call_api("PUT", f"/api/v1/order/{order_no}/cancel", token)
    except ApiCallError as e:
        return str(e)
    return f"订单 {order_no} 已取消"
