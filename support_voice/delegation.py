"""Associate GPT-Live client delegations with one utterance, never with the last tool result."""

import asyncio
from collections import deque
from collections.abc import Callable

from .control import Conversation, normalize


class Delegations:
    def __init__(self, state: Conversation, speak: Callable):
        self.state = state
        self.speak = speak
        self._seen: deque[str] = deque(maxlen=128)
        self._item: str | None = None
        self._text = ""
        self._when = 0.0
        self._used = False
        self._inflight = ""
        self._active: asyncio.Task | None = None
        self._jobs: set[asyncio.Task] = set()
        self._received = asyncio.Event()

    def reset(self):
        if self._active:
            self.state.reset_output()
            self._active.cancel()
            self._active = None
        self._inflight = ""
        self._text = ""
        self._item = None
        self._used = False
        self._received.clear()

    def transcript(self, text: str, item: str | None):
        if self.state.closed or self.state.waiting:
            return
        if self._item is not None and self._item != item:
            # Another utterance supersedes the outstanding answer, including
            # when the caller repeats the same words in a different turn.
            self.reset()
        elif self._inflight and normalize(text) != self._inflight:
            # The same utterance was extended/corrected during a slow lookup.
            # Cancel the request before it can update the conversation topic.
            self.state.reset_output()
            self._inflight = ""
        self._item = item
        self._text = text
        self._when = asyncio.get_running_loop().time()
        self._received.set()

    def created(self, event):
        if (
            event.mode != "client"
            or event.id in self._seen
            or self.state.waiting
            or self.state.closed
        ):
            return
        self._seen.append(event.id)
        text = event.pending_transcript.strip()
        if (
            self._used
            and text
            and not self._active
            and normalize(text) != normalize(self._text)
        ):
            self.reset()
        if self._used:
            return
        if text:
            # A cumulative transcription can already be newer than the event.
            if not normalize(self._text).startswith(normalize(text)):
                self._text = text
            self._received.set()
        elif asyncio.get_running_loop().time() - self._when > 3:
            self._text = ""
            self._received.clear()
        self._used = True
        job = self._active = asyncio.create_task(self._reply(event.id))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def _reply(self, delegation_id: str):
        try:
            # A delegation carries an ID, not a task. The transcript can arrive
            # just before or just after it. Coalesce late cumulative fragments.
            async with asyncio.timeout(0.65):
                await self._received.wait()
            while True:
                text = self._text
                self._received.clear()
                try:
                    async with asyncio.timeout(0.075):
                        await self._received.wait()
                    continue
                except TimeoutError:
                    pass
                self._inflight = normalize(text)
                answer = await self.state.direct_reply(text)
                if (
                    self._active is not asyncio.current_task()
                    or self.state.closed
                    or self.state.waiting
                ):
                    return
                self._inflight = ""
                if normalize(text) != normalize(self._text):
                    continue
                if answer:
                    self.speak(answer[:300], delegation_id=delegation_id)
                return
        except (TimeoutError, RuntimeError):
            # No matching speech, or the media session has gone away.
            return
        finally:
            if self._active is asyncio.current_task():
                self._active = None
                self._inflight = ""

    async def close(self):
        self.reset()
        await asyncio.gather(*self._jobs, return_exceptions=True)
