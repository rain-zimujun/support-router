import os

from langchain.agents import create_agent as build_agent
from langchain_openai import ChatOpenAI

from ..tools.cart import add_to_cart, view_cart
from ..tools.goods import get_goods_detail, search_goods
from ..tools.order import cancel_order, get_my_orders
from ..tools.rag import rag_search
from .voice import VoicePermissions

SYSTEM_PROMPT = """你是 HiveMall 的 AI 购物助手。你可以帮用户：
- 搜索商品、查看商品详情
- 管理购物车（添加、查看）
- 查询订单、取消订单

回答简洁友好，操作前先确认用户意图，执行后告知结果。
只有用户明确要求办理并指明对象时才提出加购或取消订单。询问方法、否定、改口、撤回退款申请时不要发起取消订单。
不确定用户指哪件商品或哪笔订单时先追问。出库成功不能证明承运商已揽收，关闭订单也不能证明退款到账。
加入购物车、取消订单这两个操作会在你调用工具后暂停、交给用户二次确认，
不需要你自己在文字里再啰嗦一遍"请确认"，直接调用工具即可，系统会处理确认环节。"""


def create_model(*, streaming: bool):
    return ChatOpenAI(
        model=os.getenv("OPENAI_MODEL", "deepseek-chat"),
        base_url=os.getenv("OPENAI_BASE_URL")
        or os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
        api_key=os.getenv("OPENAI_API_KEY") or os.getenv("DEEPSEEK_API_KEY"),
        streaming=streaming,
    )


def create_agent(checkpointer):
    """构建购物 Agent，由服务管理 checkpointer 的生命周期。"""
    llm = create_model(streaming=True)
    tools = [
        search_goods,
        get_goods_detail,
        add_to_cart,
        view_cart,
        get_my_orders,
        cancel_order,
        rag_search,
    ]
    return build_agent(
        llm,
        tools,
        checkpointer=checkpointer,
        system_prompt=SYSTEM_PROMPT,
        middleware=[VoicePermissions()],
    )
