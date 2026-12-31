"""Replay bundled, synthetic HiveMall turns in memory. No network or model requests."""

import json
import math
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from support_router.engine import Router, Turn


def replay(router, conversations):
    delays = []
    for conversation in conversations:
        context = None
        for text, expected in conversation:
            start = perf_counter_ns()
            response = router.route(Turn(text=text, context=context))
            delays.append((perf_counter_ns() - start) / 1_000_000)
            if response.intent != expected:
                raise ValueError(f"Expected {expected}, got {response.intent} for {text!r}")
            context = response.context
    return delays


def main():
    root = Path(__file__).resolve().parent
    conversations = json.loads((root / "tests/hivemall_cases.json").read_bytes())
    conversations.extend(json.loads((root / "tests/hivemall_spoken.json").read_bytes()))
    router = Router.load(root / "projects/hivemall.json")
    replay(router, conversations)  # warm up once
    timings = sorted(t for _ in range(100) for t in replay(router, conversations))
    p95 = timings[math.ceil(0.95 * len(timings)) - 1]
    print(f"Local only, {len(timings)} turns, median {median(timings):.4f} ms, p95 {p95:.4f} ms")


if __name__ == "__main__":
    main()
