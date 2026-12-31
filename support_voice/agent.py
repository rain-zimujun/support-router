"""One LiveKit call lifecycle, with either a native or a routed voice participant."""

import asyncio
import json
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

from livekit import rtc
from livekit.agents import Agent, AgentSession, room_io
from livekit.plugins import openai, silero
from livekit.rtc.participant import PublishDataError

from .control import Conversation, Query
from .delegation import Delegations
from .pipeline import Classifier, PipelineAgent, PipelineModel

TOPIC = "support.voice.v1"
CONTROL = "support.control"


@dataclass(frozen=True)
class Profile:
    instructions: str
    query: Query
    is_question: Callable[[str, str | None], bool]
    names: tuple[str, ...] = ()
    with_classifier: Callable[[Classifier], Query] | None = None


class SupportAgent(Agent):
    def __init__(self, profile: Profile, conversation: Conversation):
        super().__init__(instructions=profile.instructions)
        self.conversation = conversation
        self.playback = 0

        self.delegations = Delegations(conversation, self._speak)

    def _speak(self, text, *, delegation_id):
        self.duplex_session.append_commentary(text, delegation_id=delegation_id)

    async def on_enter(self):
        self.duplex_session.on("delegation_created", self.delegations.created)

    async def on_exit(self):
        self.duplex_session.off("delegation_created", self.delegations.created)
        await self.delegations.close()

    async def realtime_audio_output_node(self, audio, model_settings):
        # A provider may continue generating after a local interruption. Never replay
        # the end of an old segment after a hold / resume round trip.
        epoch = self.playback
        async for frame in audio:
            if (
                epoch == self.playback
                and not self.conversation.waiting
                and not self.conversation.closed
            ):
                yield frame


def live_model(
    *,
    api_key: str,
    model: str,
    voice: str,
    base_url: str = "https://api.openai.com/v1",
):
    return openai.realtime.GPTLiveModel(
        api_key=api_key,
        # The host project may point OPENAI_BASE_URL at another vendor.
        base_url=base_url,
        model=model,
        voice=voice,
        delegation="client",
    )


async def converse(
    room: rtc.Room,
    caller: str,
    profile: Profile,
    model: openai.realtime.GPTLiveModel | PipelineModel,
    vad: silero.VAD,
    stopped: asyncio.Event,
):
    pipeline = isinstance(model, PipelineModel)
    query = (
        profile.with_classifier(model.classify)
        if pipeline and profile.with_classifier
        else profile.query
    )
    state = Conversation(query, profile.is_question, profile.names)
    if pipeline:
        agent = PipelineAgent(state, model)
        session = AgentSession(
            stt=model,
            vad=vad,
            user_away_timeout=None,
            turn_handling={
                "turn_detection": "vad",
                "endpointing": {"min_delay": 0.25},
                "interruption": {
                    "mode": "vad",
                    "min_duration": 0.3,
                    "resume_false_interruption": False,
                },
                "preemptive_generation": {"enabled": False},
            },
        )
    else:
        agent = SupportAgent(profile, state)
        session = AgentSession(llm=model, vad=vad, user_away_timeout=None)
    participant = room.local_participant
    ready = False
    seq = 0
    reconnecting = False
    sending: set[asyncio.Task] = set()

    def snapshot():
        return {
            "type": "state",
            "seq": seq,
            "waiting": state.waiting,
            "status": "reconnecting"
            if reconnecting
            else session.agent_state
            if ready
            else "connecting",
        }

    def send(message: dict):
        if state.closed or not room.isconnected():
            return

        async def publish():
            with suppress(PublishDataError, RuntimeError):
                await participant.publish_data(
                    json.dumps(message, ensure_ascii=False),
                    reliable=True,
                    topic=TOPIC,
                    destination_identities=[caller],
                )

        task = asyncio.create_task(publish())
        sending.add(task)
        task.add_done_callback(sending.discard)

    def update():
        nonlocal seq
        seq += 1
        send(snapshot())

    def remind():
        agent.duplex_session.append_thinking(
            "用户要求等待，停止说话，等用户回来，不要提醒或结束通话。"
            if state.waiting
            else "用户已回来。保留上个问题，只回应当前请求，忽略等待期间的旧结果。"
        )

    def changed(action: str):
        agent.playback += 1
        if not pipeline:
            agent.delegations.reset()
        if action in {"stop", "hold"}:
            with suppress(RuntimeError):
                session.interrupt(force=True)
            if session.output.audio:
                session.output.audio.clear_buffer()
        if not pipeline and action in {"hold", "resume"} and ready and not reconnecting:
            remind()
        update()

    @participant.register_rpc_method(CONTROL)
    async def command(data: rtc.RpcInvocationData) -> str:
        if data.caller_identity != caller or data.payload not in {
            "state",
            "hold",
            "resume",
        }:
            raise ValueError("invalid control")
        if data.payload != "state" and state.change(data.payload, manual=True):
            changed(data.payload)
        return json.dumps(snapshot())

    @session.on("user_input_transcribed")
    def heard(event):
        text = event.transcript.strip()
        if not text or state.closed:
            return
        action = state.hear(text, final=event.is_final, item_id=event.item_id)
        if action:
            changed(action)
        if not pipeline and action not in {"hold", "stop"}:
            agent.delegations.transcript(text, event.item_id)
        if event.is_final and not state.waiting:
            send({"type": "caption", "role": "user", "text": text[:300]})

    @session.on("conversation_item_added")
    def spoken(event):
        item = event.item
        if (
            not state.waiting
            and getattr(item, "role", None) == "assistant"
            and item.text_content
            and not item.interrupted
        ):
            send(
                {
                    "type": "caption",
                    "role": "assistant",
                    "text": item.text_content[:600],
                }
            )

    @session.on("agent_state_changed")
    def on_status(event):
        if ready:
            update()

    @session.on("user_state_changed")
    def user_status(event):
        if pipeline and event.new_state == "speaking" and not state.waiting:
            # Cancel a slow fallback as soon as the caller starts a different turn.
            state.reset_output()

    @session.on("close")
    def closed(event):
        stopped.set()

    async def restore():
        nonlocal reconnecting
        try:
            async with asyncio.timeout(24):
                while not stopped.is_set() and not agent.duplex_session.session_id:
                    await asyncio.sleep(0.05)
            if not stopped.is_set():
                reconnecting = False
                if state.waiting:
                    remind()
                update()
        except TimeoutError:
            stopped.set()

    def reconnected(event):
        nonlocal reconnecting
        if state.closed or reconnecting:
            return
        reconnecting = True
        # The provider opened a new session. Keep this call's topic and hold,
        # but do not deliver results from an obsolete delegation.
        state.reset_output()
        changed("stop")
        task = asyncio.create_task(restore())
        sending.add(task)
        task.add_done_callback(sending.discard)

    try:
        async with asyncio.timeout(24):
            await session.start(
                agent,
                room=room,
                session_host=False,
                record=False,
                room_options=room_io.RoomOptions(
                    participant_identity=caller,
                    text_input=False,
                    text_output=False,
                    video_input=False,
                    close_on_disconnect=False,
                ),
            )
            # An RTC participant alone does not mean the model accepted our key.
            while (
                not pipeline
                and not stopped.is_set()
                and not agent.duplex_session.session_id
            ):
                await asyncio.sleep(0.05)
        if not stopped.is_set():
            ready = True
            if not pipeline:
                agent.duplex_session.on("session_reconnected", reconnected)
                if state.waiting:
                    remind()
            else:

                async def provider_failure():
                    await model.failed.wait()
                    stopped.set()

                task = asyncio.create_task(provider_failure())
                sending.add(task)
                task.add_done_callback(sending.discard)
            update()
            await stopped.wait()
    finally:
        state.change("close")
        if not pipeline:
            await agent.delegations.close()
        participant.unregister_rpc_method(CONTROL)
        for task in sending:
            task.cancel()
        await asyncio.gather(*sending, return_exceptions=True)
        await session.aclose()
