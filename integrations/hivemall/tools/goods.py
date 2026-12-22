from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from ..tools._http import ApiCallError, call_api


@tool
def search_goods(keyword: str, config: RunnableConfig) -> str:
    """搜索商品，根据关键词返回商品列表（商品id、名称、价格）"""
    token = config["configurable"]["user_token"]
    try:
        resp = call_api("GET", "/api/v1/search", token, params={"keyword": keyword})
    except ApiCallError as e:
        return str(e)
    data = resp.get("data", {})
    goods_list = data.get("list", []) if isinstance(data, dict) else []
    result = [
        {"id": g["goodsId"], "name": g["goodsName"], "price": str(g["sellingPrice"])}
        for g in goods_list[:5]
    ]
    return str(result) if result else "未找到相关商品"


@tool
def get_goods_detail(goods_id: int, config: RunnableConfig) -> str:
    """获取商品详情，传入商品id"""
    token = config["configurable"]["user_token"]
    try:
        resp = call_api("GET", f"/api/v1/goods/detail/{goods_id}", token)
    except ApiCallError as e:
        return str(e)
    data = resp.get("data", {})
    return str(
        {
            "id": data.get("goodsId"),
            "name": data.get("goodsName"),
            "intro": data.get("goodsIntro"),
            "price": str(data.get("sellingPrice")),
            "stock": data.get("stockNum"),
        }
    )
