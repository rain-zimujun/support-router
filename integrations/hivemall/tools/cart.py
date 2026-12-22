from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.types import interrupt

from ..tools._http import ApiCallError, call_api


@tool
def view_cart(config: RunnableConfig) -> str:
    """查看我的购物车，返回购物车商品列表"""
    token = config["configurable"]["user_token"]
    try:
        resp = call_api("GET", "/api/v1/shop-cart", token)
    except ApiCallError as e:
        return str(e)
    items = resp.get("data", [])
    result = [
        {
            "cartItemId": i["cartItemId"],
            "name": i["goodsName"],
            "price": str(i["sellingPrice"]),
            "count": i["goodsCount"],
        }
        for i in items
    ]
    return str(result) if result else "购物车为空"


@tool
def add_to_cart(goods_id: int, count: int, config: RunnableConfig) -> str:
    """添加商品到购物车，传入商品id和数量。这是写操作，执行前会暂停等待用户二次确认。"""
    approved = interrupt(
        {
            "action": "add_to_cart",
            "goods_id": goods_id,
            "count": count,
            "message": f"确认将商品 {goods_id} 加入购物车 x{count} 件吗？",
        }
    )
    if not approved:
        return "已取消该操作"

    token = config["configurable"]["user_token"]
    try:
        call_api(
            "POST",
            "/api/v1/shop-cart",
            token,
            json={"goodsId": goods_id, "goodsCount": count},
        )
    except ApiCallError as e:
        return str(e)
    return "已成功加入购物车"
