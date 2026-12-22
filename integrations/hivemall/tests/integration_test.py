"""Manual SSE smoke check. Use an isolated account, never a real customer's token."""

import os

import httpx

QUESTIONS = [
    ("你好，你能做什么？", "greeting"),
    ("帮我搜索手机", "search_goods"),
    ("查看我的购物车", "view_cart"),
    ("查看我的订单", "get_orders"),
    ("帮我搜一下冰箱", "second_search"),
    ("id为4的商品详情", "goods_detail"),
]


def run():
    key = os.getenv("AGENT_SERVICE_KEY")
    url = os.getenv("HIVEMALL_AGENT_URL", "http://127.0.0.1:8001").rstrip("/")
    identity = {
        "user_id": int(os.environ["HIVEMALL_USER_ID"]),
        "token": os.environ["HIVEMALL_TOKEN"],
    }
    headers = {"X-Agent-Key": key} if key else {}
    with httpx.Client(
        base_url=url, headers=headers, timeout=90, trust_env=False
    ) as client:
        for message, name in QUESTIONS:
            response = client.post("/agent/chat", json={**identity, "message": message})
            response.raise_for_status()
            lines = [
                line[6:]
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]
            if not lines or lines[-1] != "[DONE]" or not "".join(lines[:-1]).strip():
                raise RuntimeError(f"Missing complete answer for {name}")
            if any(line.startswith("[CONFIRM]") for line in lines):
                raise RuntimeError(f"Unexpected confirmation requested for {name}")
            # Deliberately keep credentials, order details and model output out of logs.
            print(f"OK {name}")


if __name__ == "__main__":
    run()
