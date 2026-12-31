"""Per-call control has higher priority than business routing and doesn't expire on silence."""

import asyncio
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass


def normalize(text: str) -> str:
    return re.sub(r"[\s，。！？,.!?、~～…]+", "", unicodedata.normalize("NFKC", text))


_WAIT = re.compile(
    r"(?:麻烦|请|你|您|先|稍微)*"
    r"(?:(?:等|稍等|等等|等一等)(?:我们|我|人)?(?:一下子?|一会儿?|下|会儿?|"
    r"[几一二两三四五六七八九十百\d]{1,3}(?:秒钟?|分钟))?"
    r"|稍候|(?:先)?(?:别|不要)挂(?:断|电话)?)"
    r"(?:哦|哈|啊|吧|呀|呢|嘛|一下)?(?:我(?:去|先|要|得|在)?(?:找|拿|看|查|接|问|取|确认|翻|核对).{0,18})?"
)
_RETURN = re.compile(
    r"^(?:好了我回来了|我(?:已经)?回来[了啦]|不用等了|(?:请|可以)?继续(?:说|吧|聊)?|我找到了|我好了|好了$|可以了$)"
)
_STOP = re.compile(
    r"(?:(?:你|请|先)*)(?:停|停一下|别说了|停止播报|别说话|不用说了|先不说了)"
)
_NOISE = re.compile(r"[啊哦喂嗯唔诶哎哼呃哈好]+")
_OBSOLETE = "这项请求已失效，不要播报旧结果，等待用户继续。"


def control(text: str) -> str | None:
    clean = normalize(text)
    if not clean or _NOISE.fullmatch(clean):
        return "ignore"
    if _WAIT.fullmatch(clean):
        return "hold"
    if _STOP.fullmatch(clean):
        return "stop"
    if _RETURN.match(clean) or re.match(r"^(?:等等|等我一下|等一下)不用等了", clean):
        return "resume"
    return None


def question_body(text: str) -> str:
    text = re.sub(r"^(?:等等|等我一下|等一下)[，,。 ]*(?=不用等了)", "", text.strip())
    return _RETURN.sub("", text, count=1).lstrip("，,。 ")


@dataclass(frozen=True)
class Answer:
    text: str
    context: str | None = None


Query = Callable[[str, str | None], Awaitable[Answer]]


class Conversation:
    """The media connection owns this object, independently from provider reconnects."""

    def __init__(
        self,
        query: Query,
        is_question: Callable[[str, str | None], bool],
        names: tuple[str, ...] = (),
    ):
        self.query = query
        self.is_question = is_question
        self._names = names
        self.context: str | None = None
        self.waiting = False
        self.closed = False
        self.version = 0
        self._pending: asyncio.Task[Answer] | None = None
        self._pending_text = ""
        self._latest_item: str | None = None
        self._pending_item: str | None = None
        self._last_control: tuple[str | None, str] | None = None
        self._manual_item: str | None = None

    def _content(self, text: str) -> str:
        for name in self._names:
            if text.startswith(name):
                return text[len(name) :].lstrip(" ,，。！？!") or text
        return text

    def reset_output(self) -> None:
        self.version += 1
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None

    def change(self, command: str, *, manual: bool = False) -> bool:
        if self.closed:
            return False
        if command == "hold" and not self.waiting:
            self.waiting = True
        elif command == "resume" and self.waiting:
            self.waiting = False
        elif command == "close":
            self.closed = True
            self.context = None
        elif command != "stop":
            return False
        if manual:
            # A final transcript can lag a button press by hundreds of ms.
            self._manual_item = self._latest_item
        self.reset_output()
        return True

    def hear(self, text: str, *, final: bool, item_id: str | None = None) -> str | None:
        if item_id and item_id == self._manual_item:
            return None
        self._latest_item = item_id
        content = self._content(text)
        command = control(content)
        if command == "ignore" or self.closed:
            return None
        # "等" is also the beginning of "等了多久". Never take that prefix as a hold.
        if not final and normalize(content) in {"等", "等我", "请等", "你等", "停"}:
            return None
        if self.waiting and not command and self.is_question(text, self.context):
            command = "resume"
        if command:
            # The model emits cumulative partials. A repeated final for the
            # same utterance must not undo a newer button press.
            duplicate = self._last_control == (item_id, command)
            self._last_control = None if final else (item_id, command)
            return command if not duplicate and self.change(command) else None
        if final:
            self._last_control = None
        # Delegation may start before the final transcript of the *same* turn.
        # Only a different utterance should supersede that in-flight query.
        if (
            final
            and not self.waiting
            and self._pending
            and (not item_id or self._pending_item != item_id)
            and self._pending_text != normalize(question_body(text))
        ):
            self.reset_output()
        return None

    async def direct_reply(self, text: str) -> str | None:
        """Return only user-facing words. Never synthesize a tool's internal instructions."""
        if self.waiting or self.closed:
            return None
        content = self._content(text.strip())
        body = question_body(content)
        if not body:
            return "我在，请继续。" if control(content) == "resume" else None
        if control(body):
            return None
        if len(body) > 300:
            return "问题有点长，可以先说一个问题吗？"
        reply = await self.answer(text)
        return None if reply == _OBSOLETE else reply

    async def answer(self, text: str) -> str:
        if self.waiting or self.closed:
            return _OBSOLETE
        body = question_body(self._content(text.strip()))
        if not body or len(body) > 300 or control(body):
            return "请用户简短说明一个问题，不执行任何操作。"
        self.reset_output()
        version = self.version
        self._pending_text = normalize(body)
        self._pending_item = self._latest_item
        job = self._pending = asyncio.create_task(self.query(body, self.context))
        try:
            async with asyncio.timeout(12):
                result = await job
        except asyncio.CancelledError:
            if version == self.version:
                raise
            return _OBSOLETE
        except Exception:  # noqa: BLE001 - never expose project exceptions to a model
            if version != self.version:
                return _OBSOLETE
            return "暂时无法核实，请稍后再试。未执行任何操作。"
        finally:
            if self._pending is job:
                self._pending = None
        if version != self.version or self.closed or self.waiting:
            return _OBSOLETE
        self.context = result.context
        return result.text
