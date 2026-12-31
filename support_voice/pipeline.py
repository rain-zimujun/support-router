"""VAD-delimited ASR, a project-owned router and interruptible streaming PCM playback."""

import asyncio
import re
from collections.abc import Awaitable, Callable

import httpx
from livekit import rtc
from livekit.agents import Agent, stt
from livekit.agents.utils.audio import AudioByteStream

from .configuration import Pipeline
from .control import Conversation

Classifier = Callable[[str, str], Awaitable[str]]
SAMPLE_RATE = 24000


class PipelineModel(stt.STT):
    """One HTTP pool per call. No provider endpoint or authorization comes from visitors."""

    def __init__(
        self,
        *,
        api_key: str,
        models: Pipeline,
        base_url: str = "https://api.siliconflow.cn/v1",
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        super().__init__(
            capabilities=stt.STTCapabilities(streaming=False, interim_results=False)
        )
        self.models = models
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers={"Authorization": "Bearer " + api_key},
            timeout=httpx.Timeout(9, connect=3),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self.epoch = 0
        self.failed = asyncio.Event()

    @property
    def model(self):
        return self.models.asr

    async def _recognize_impl(self, buffer, *, language, conn_options):
        epoch = self.epoch
        text = ""
        try:
            async with asyncio.timeout(10):
                result = await self.client.post(
                    "audio/transcriptions",
                    files={
                        "file": (
                            "turn.wav",
                            rtc.combine_audio_frames(buffer).to_wav_bytes(),
                            "audio/wav",
                        )
                    },
                    data={"model": self.models.asr},
                )
                result.raise_for_status()
                raw = result.json()["text"]
                if epoch == self.epoch:
                    text = re.sub(r"<\|[^|<>]{1,48}\|>", "", raw).strip()
        except (TimeoutError, httpx.HTTPError, ValueError, TypeError, KeyError):
            # Don't feed API errors back as if the caller said them.
            if epoch == self.epoch:
                self.failed.set()
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(text=text, language="zh")],
        )

    async def classify(self, instructions: str, text: str) -> str:
        # The project adapter validates the result against its published answer IDs.
        body = {
            "model": self.models.llm,
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": text},
            ],
            "stream": False,
            "temperature": 0,
            "max_tokens": 100,
        }
        if self.models.llm in {"Qwen/Qwen3-8B", "Qwen/Qwen3-14B", "Qwen/Qwen3-32B"}:
            body["enable_thinking"] = False
        async with asyncio.timeout(6):
            result = await self.client.post("chat/completions", json=body)
            result.raise_for_status()
            return result.json()["choices"][0]["message"]["content"]

    async def audio(self, text: str, epoch: int):
        if epoch != self.epoch:
            return
        frames = AudioByteStream(SAMPLE_RATE, 1, samples_per_channel=SAMPLE_RATE // 50)
        total = 0
        try:
            async with (
                asyncio.timeout(45),
                self.client.stream(
                    "POST",
                    "audio/speech",
                    json={
                        "input": text,
                        "model": self.models.tts,
                        "voice": f"{self.models.tts}:{self.models.voice}",
                        "sample_rate": SAMPLE_RATE,
                        "response_format": "pcm",
                    },
                ) as response,
            ):
                response.raise_for_status()
                content = response.headers.get("content-type", "").split(";")[0].lower()
                if content and content not in {
                    "application/octet-stream",
                    "audio/pcm",
                    "audio/raw",
                    "audio/l16",
                }:
                    raise ValueError("Expected PCM audio")
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > SAMPLE_RATE * 2 * 90:
                        raise ValueError("Output too long")
                    for frame in frames.push(chunk):
                        if epoch != self.epoch:
                            return
                        yield frame
                if not total or total % 2:
                    raise ValueError("Incomplete PCM samples")
                for frame in frames.flush():
                    if epoch == self.epoch:
                        yield frame
        except (TimeoutError, httpx.HTTPError, ValueError):
            if self.epoch == epoch:
                self.failed.set()

    async def aclose(self):
        await self.client.aclose()


class PipelineAgent(Agent):
    """AgentSession manages VAD, barge-in and playout. It never auto-generates a reply."""

    def __init__(self, conversation: Conversation, provider: PipelineModel):
        super().__init__(instructions="只朗读项目审核过的答复。")
        self.conversation = conversation
        self.provider = provider

    @property
    def playback(self):
        return self.provider.epoch

    @playback.setter
    def playback(self, generation):
        self.provider.epoch = generation

    async def on_user_turn_completed(self, turn_ctx, new_message):
        text = new_message.text_content or ""
        if not text:
            return
        generation = self.playback
        reply = await self.conversation.direct_reply(text)
        if (
            reply
            and generation == self.playback
            and not self.conversation.waiting
            and not self.conversation.closed
        ):
            self.session.say(
                reply,
                audio=self.provider.audio(reply, generation),
                allow_interruptions=True,
            )
