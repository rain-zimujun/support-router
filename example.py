"""Run against "python -m support_router --demo" on this computer."""
import json
from urllib.request import ProxyHandler, Request, build_opener


def main():
    local = build_opener(ProxyHandler({}))
    for project in ("hivemall", "academy"):
        context = None
        for text in ("退款", "查进度", "发货了吗"):
            request = Request(
                f"http://127.0.0.1:8002/v1/projects/{project}/route",
                data=json.dumps({"text": text, "context": context}).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer local-demo-{project}",
                },
            )
            with local.open(request, timeout=3) as response:
                result = json.load(response)
            print(project, text, "→", result["intent"], result["reply"])
            context = result["context"]


if __name__ == "__main__":
    main()
