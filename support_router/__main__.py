import argparse
import os
from pathlib import Path

import uvicorn

from .api import DEFAULT_DIR, create_app
from .engine import Router


def main():
    parser = argparse.ArgumentParser(description="Run the support intent router")
    parser.add_argument("--check", action="store_true", help="validate the project files and exit")
    parser.add_argument(
        "--demo", action="store_true", help="loopback only, bundled examples, public demo keys"
    )
    parser.add_argument(
        "--watch", action="store_true", help="reload valid knowledge edits per project"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8002, type=int)
    options = parser.parse_args()

    if options.check:
        directory = Path(os.getenv("SUPPORT_PROJECT_DIR", DEFAULT_DIR))
        paths = sorted(directory.glob("*.json"))
        if not paths:
            parser.error("No project files found")
        for path in paths:
            router = Router.load(path)
            print(path.stem, router.revision, len(router.spec.intents), "intents")
        return
    if options.demo:
        if options.host != "127.0.0.1":
            parser.error("Demo mode is only available on 127.0.0.1")
        app = create_app(
            DEFAULT_DIR,
            {"hivemall": "local-demo-hivemall", "academy": "local-demo-academy"},
            options.watch,
        )
    else:
        app = create_app(watch=options.watch)
    uvicorn.run(app, host=options.host, port=options.port, access_log=False)


if __name__ == "__main__":
    main()
