"""向量化商城 FAQ。运行 python -m integrations.hivemall.rag.indexer"""

from dotenv import load_dotenv
from pymilvus import DataType, MilvusClient

load_dotenv()

from .embedding import EMBED_DIM, embed_texts
from .knowledge import COLLECTION_NAME, MILVUS_URI, load_documents


def init_collection(client: MilvusClient):
    if client.has_collection(COLLECTION_NAME):
        print(f"Collection {COLLECTION_NAME} 已存在，跳过创建")
        return

    schema = client.create_schema(auto_id=True, enable_dynamic_field=False)
    schema.add_field("id", DataType.INT64, is_primary=True)
    schema.add_field("content", DataType.VARCHAR, max_length=2000)
    schema.add_field("category", DataType.VARCHAR, max_length=50)
    schema.add_field("vector", DataType.FLOAT_VECTOR, dim=EMBED_DIM)

    index_params = client.prepare_index_params()
    index_params.add_index(
        "vector",
        metric_type="COSINE",
        index_type="HNSW",
        params={"M": 8, "efConstruction": 64},
    )

    client.create_collection(COLLECTION_NAME, schema=schema, index_params=index_params)
    print(f"Collection {COLLECTION_NAME} 创建成功")


def index_documents(client: MilvusClient):
    if int(client.get_collection_stats(COLLECTION_NAME)["row_count"]):
        raise ValueError(
            "集合已有数据，请用 HIVEMALL_COLLECTION 指定新的空集合，验证后再切换。"
        )
    documents = load_documents()
    vectors = embed_texts([doc["content"] for doc in documents])
    rows = [
        {"content": doc["content"], "category": doc["category"], "vector": vec}
        for doc, vec in zip(documents, vectors, strict=True)
    ]
    client.insert(COLLECTION_NAME, rows)
    client.flush(COLLECTION_NAME)
    print(f"成功入库 {len(rows)} 条文档")


if __name__ == "__main__":
    client = MilvusClient(uri=MILVUS_URI)
    try:
        init_collection(client)
        index_documents(client)
    finally:
        client.close()
