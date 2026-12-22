"""HiveMall FAQ source and collection configuration. No network access on import."""

import json
import os
from pathlib import Path

COLLECTION_NAME = os.getenv("HIVEMALL_COLLECTION", "hivemall_knowledge")
MILVUS_URI = os.getenv("MILVUS_URI") or (
    f"http://{os.getenv('MILVUS_HOST', 'localhost')}:{os.getenv('MILVUS_PORT', '19530')}"
)


def load_documents() -> list[dict[str, str]]:
    """Use published answers only. Never index action/clarification text or sample policies."""
    override = os.getenv("HIVEMALL_FAQ_FILE")
    if override:
        docs = json.loads(Path(override).read_text(encoding="utf-8"))
    else:
        directory = Path(
            os.getenv(
                "SUPPORT_PROJECT_DIR", Path(__file__).resolve().parents[3] / "projects"
            )
        )
        project = json.loads((directory / "hivemall.json").read_text(encoding="utf-8"))
        if project["project"] != "hivemall":
            raise ValueError("Expected the HiveMall project")
        docs = [
            {
                "category": name,
                "content": " ".join([*entry.get("examples", []), entry["reply"]]),
            }
            for name, entry in project["intents"].items()
            if entry["kind"] == "answer"
        ]
    if not isinstance(docs, list) or not docs:
        raise ValueError("No FAQ documents found")
    for doc in docs:
        for key, max_bytes in (("content", 2000), ("category", 50)):
            value = doc.get(key) if isinstance(doc, dict) else None
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value.encode()) > max_bytes
            ):
                raise ValueError(f"Invalid FAQ {key} (limit {max_bytes} bytes)")
    return docs
