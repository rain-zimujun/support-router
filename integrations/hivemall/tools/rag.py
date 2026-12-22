import httpx
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pymilvus import MilvusClient
from pymilvus.exceptions import MilvusException

from ..rag.embedding import embed_query
from ..rag.knowledge import COLLECTION_NAME, MILVUS_URI

_client: MilvusClient | None = None


def get_client() -> MilvusClient:
    global _client
    if _client is None:
        _client = MilvusClient(uri=MILVUS_URI)
    return _client


@tool
def rag_search(question: str, config: RunnableConfig) -> str:
    """查询商城政策、售后、支付、物流等知识库。当用户询问退换货、运费、发货时效、支付方式、账号问题等时使用此工具。"""
    try:
        vector = embed_query(question)
        client = get_client()
        results = client.search(
            collection_name=COLLECTION_NAME,
            data=[vector],
            limit=3,
            output_fields=["content", "category"],
            search_params={"metric_type": "COSINE", "params": {"ef": 64}},
        )
        hits = results[0]
        if not hits:
            return "知识库中未找到相关信息，请联系人工客服。"
        parts = [f"{i + 1}. {hit['entity']['content']}" for i, hit in enumerate(hits)]
        return "\n\n".join(parts)
    except (
        MilvusException,
        httpx.HTTPError,
        RuntimeError,
        ValueError,
        LookupError,
        TypeError,
        OSError,
    ):
        return "知识库暂时不可用，请联系人工客服核实。"
