"""Exercise FAQ indexing and retrieval without external services."""

import json
from unittest.mock import MagicMock, patch

import pytest

from ..rag import embedding, indexer, knowledge
from ..tools.rag import rag_search


def test_indexer_uses_only_published_project_answers(monkeypatch, tmp_path):
    monkeypatch.delenv("HIVEMALL_FAQ_FILE", raising=False)
    monkeypatch.setenv("SUPPORT_PROJECT_DIR", str(tmp_path))
    project = {
        "project": "hivemall",
        "intents": {
            "FAQ": {"kind": "answer", "examples": ["怎么查"], "reply": "打开详情。"},
            "WRITE": {"kind": "action", "reply": "未执行。"},
            "UNKNOWN": {"kind": "fallback", "reply": "请描述。"},
        },
    }
    path = tmp_path / "hivemall.json"
    path.write_text(json.dumps(project), encoding="utf-8")
    assert knowledge.load_documents() == [
        {"category": "FAQ", "content": "怎么查 打开详情。"}
    ]
    project["project"] = "other"
    path.write_text(json.dumps(project), encoding="utf-8")
    with pytest.raises(ValueError, match="HiveMall"):
        knowledge.load_documents()


def test_private_documents_and_nonempty_collection(monkeypatch, tmp_path):
    path = tmp_path / "docs.json"
    monkeypatch.setenv("HIVEMALL_FAQ_FILE", str(path))
    path.write_text('[{"category":"FAQ","content":"说明"}]', encoding="utf-8")
    client = MagicMock()
    client.get_collection_stats.return_value = {"row_count": 0}
    with patch.object(indexer, "embed_texts", return_value=[[0.0]]) as embed:
        indexer.index_documents(client)
        client.insert.assert_called_once_with(
            knowledge.COLLECTION_NAME,
            [{"category": "FAQ", "content": "说明", "vector": [0.0]}],
        )
        client.get_collection_stats.return_value = {"row_count": 1}
        with pytest.raises(ValueError, match="已有数据"):
            indexer.index_documents(client)
        embed.assert_called_once_with(["说明"])
    path.write_text('[{"category":"FAQ","content":""}]', encoding="utf-8")
    with pytest.raises(ValueError, match="content"):
        knowledge.load_documents()


def test_unconfigured_rag_makes_no_external_requests(monkeypatch):
    monkeypatch.setattr(embedding, "SILICONFLOW_API_KEY", None)
    with (
        patch.object(embedding.httpx, "post") as request,
        patch("integrations.hivemall.tools.rag.get_client") as milvus,
    ):
        assert "暂时不可用" in rag_search.invoke({"question": "退换货"})
        request.assert_not_called()
        milvus.assert_not_called()


def test_vector_sorting_validation_and_result(monkeypatch):
    monkeypatch.setattr(embedding, "SILICONFLOW_API_KEY", "local-embedding-test")
    monkeypatch.setattr(embedding, "EMBED_DIM", 1)
    with (
        patch.object(embedding.httpx, "post") as request,
        patch("integrations.hivemall.tools.rag.get_client") as milvus,
    ):
        payload = request.return_value.json
        payload.return_value = {
            "data": [{"index": 1, "embedding": [2]}, {"index": 0, "embedding": [1]}]
        }
        assert embedding.embed_texts(["a", "b"]) == [[1], [2]]
        with pytest.raises(ValueError, match="mismatch"):
            embedding.embed_query("a")
        payload.return_value = {"data": [{"index": 0, "embedding": [1]}]}
        milvus.return_value.search.return_value = [
            [{"entity": {"content": "请查看订单详情。"}}]
        ]
        assert "请查看订单详情。" in rag_search.invoke({"question": "怎么查"})
        assert (
            milvus.return_value.search.call_args.kwargs["collection_name"]
            == knowledge.COLLECTION_NAME
        )
