"""Private, bounded voice ↔ shopping-agent protocol. No HTTP paths, tokens or writes."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .support_gateway import SupportTurn


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Product(Record):
    id: int = Field(gt=0, le=9007199254740991)
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")
    price: float = Field(ge=0, le=1e9, allow_inf_nan=False)
    count: int | None = Field(default=None, ge=1, le=9999)
    intro: str | None = Field(default=None, max_length=180)


class Lookup(Record):
    type: Literal["lookup"] = "lookup"
    op: Literal["order", "cart", "selected", "search", "detail"]
    keyword: str | None = Field(
        default=None, min_length=1, max_length=48, pattern=r"^[^\x00-\x1f]+$"
    )
    goods_id: int | None = Field(default=None, gt=0, le=9007199254740991)

    @model_validator(mode="after")
    def match_arguments(self):
        if (self.keyword is not None) != (self.op == "search") or (
            self.goods_id is not None
        ) != (self.op == "detail"):
            raise ValueError("Unexpected arguments")
        return self


class Snapshot(Record):
    error: Literal["login", "select", "unavailable"] | None = None
    items: list[Product] = Field(default_factory=list, max_length=5)
    quantity: int | None = Field(default=None, ge=0, le=100000)
    total: float | None = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)
    status: Literal["0", "1", "2", "3", "4", "-1", "-2", "-3"] | None = None


class Previous(Record):
    question: str = Field(min_length=1, max_length=300)
    answer: str = Field(min_length=1, max_length=400)
    products: list[Product] = Field(default_factory=list, max_length=5)


class VoiceTurn(SupportTurn):
    history: list[Previous] = Field(default_factory=list, max_length=3)


class Result(Record):
    type: Literal["answer"] = "answer"
    text: str = Field(min_length=1, max_length=400)
    context: str | None = Field(
        default=None, pattern=r"^hivemall/[a-z0-9]{1,32}/[A-Za-z][A-Za-z0-9._-]{0,63}$"
    )
    remember: bool = False
    products: list[Product] = Field(default_factory=list, max_length=5)


STATUS = {
    "0": "待支付",
    "1": "已支付",
    "2": "配货完成",
    "3": "出库成功，暂时查不到具体物流进度",
    "4": "交易成功",
    "-1": "手动关闭",
    "-2": "超时关闭",
    "-3": "商家关闭",
}


def _amount(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def describe(op: str, data: Snapshot) -> str:
    if data.error == "login":
        return "请先登录商城再查单。" if op == "order" else "请先登录商城再查询。"
    if data.error == "select":
        if op == "order":
            return "请先在我的订单中选择一笔订单，再从订单详情发起咨询。"
        return "请从要咨询的商品详情页发起通话。"
    if op == "order":
        if data.status not in STATUS or data.error:
            return "暂时无法确认，请在订单详情核对。"
        return f"当前选中的订单状态为{STATUS[data.status]}。"
    if data.error:
        return "暂时无法核对，请在商城页面查看。"
    if op == "cart" and data.quantity is not None and data.total is not None:
        if not data.quantity:
            return "你的购物车是空的。"
        items = "、".join(
            f"{i.name[:30]}{i.count}件" for i in data.items[:3] if i.count
        )
        prefix = (
            "其中有"
            if sum(i.count or 0 for i in data.items[:3]) < data.quantity
            else ""
        )
        detail = f"{prefix}{items}。" if items else ""
        return f"你的购物车里共{data.quantity}件，商品金额合计{_amount(data.total)}元。{detail}"
    if op in {"selected", "detail"} and len(data.items) == 1:
        item = data.items[0]
        return f"{item.name}，售价{_amount(item.price)}元。{item.intro or ''}"
    if op == "search":
        if not data.items:
            return "没有找到相关商品，可以换个关键词试试。"
        choices = "；".join(
            f"第{number}款是{item.name[:42]}，售价{_amount(item.price)}元"
            for number, item in enumerate(data.items[:3], 1)
        )
        return f"查到了。{choices}。"
    return "暂时没有查到，请在商城页面核对。"
