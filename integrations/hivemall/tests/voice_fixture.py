"""Local-only shopping graph for the opt-in WebRTC test. No provider keys or real data."""

import os
import secrets
from types import SimpleNamespace

import uvicorn
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from support_router.api import DEFAULT_DIR
from support_router.api import create_app as router_app


class FixtureModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        if {t.name for t in tools} != {"rag_search"}:
            raise ValueError("This fixture only answers the test invoice question")
        return self


def run():
    port = int(os.getenv("VOICE_TEST_AGENT_PORT", "15814"))
    key = os.environ["VOICE_TEST_AGENT_KEY"]
    if len(key) < 24:
        raise ValueError("Use a dedicated test key")
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        AGENT_CHECKPOINT="memory",
        AGENT_SERVICE_KEY=secrets.token_urlsafe(32),
        VOICE_AGENT_KEY=key,
        VOICE_SPECIALIST_KEY="",
        SUPPORT_ROUTER_URL=f"http://127.0.0.1:{port}/test-router",
        SUPPORT_ROUTER_KEY=secrets.token_urlsafe(32),
    )
    from integrations.hivemall import main
    from integrations.hivemall.agent import graph
    from integrations.hivemall.tools import rag

    # This policy exists only in the fixture, never in the production FAQ.
    response = "可以在订单详情页申请发票。"
    graph.create_model = lambda **kwargs: FixtureModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "test-only",
                        "name": "rag_search",
                        "args": {"question": "电子发票怎么开"},
                    }
                ],
            ),
            AIMessage(content=response),
        ]
    )
    rag.embed_query = lambda question: [0.1, 0.2]
    rag.get_client = lambda: SimpleNamespace(
        search=lambda **kwargs: [[{"entity": {"content": response}}]]
    )
    main.app.mount(
        "/test-router",
        router_app(
            DEFAULT_DIR,
            keys={"hivemall": os.environ["SUPPORT_ROUTER_KEY"]},
        ),
    )
    uvicorn.run(main.app, host="127.0.0.1", port=port, access_log=False)


if __name__ == "__main__":
    run()
