import os

import httpx

SILICONFLOW_API_KEY = os.getenv("SILICONFLOW_API_KEY")
SILICONFLOW_BASE_URL = os.getenv(
    "SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1"
)
EMBED_MODEL = "BAAI/bge-m3"
EMBED_DIM = 1024


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not SILICONFLOW_API_KEY:
        raise RuntimeError("请先配置 SILICONFLOW_API_KEY")
    resp = httpx.post(
        f"{SILICONFLOW_BASE_URL}/embeddings",
        headers={"Authorization": f"Bearer {SILICONFLOW_API_KEY}"},
        json={"model": EMBED_MODEL, "input": texts},
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()["data"]
    data.sort(key=lambda x: x["index"])
    if [item["index"] for item in data] != list(range(len(texts))) or any(
        len(item["embedding"]) != EMBED_DIM for item in data
    ):
        raise ValueError("Embedding count, order or dimension mismatch")
    return [item["embedding"] for item in data]


def embed_query(text: str) -> list[float]:
    return embed_texts([text])[0]
