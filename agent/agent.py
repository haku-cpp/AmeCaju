"""AmeCaju AI Agent

LiveKit Agents + Gemini Multimodal Live API で動作する会話参加AI。
- 音声で会話に参加（4人目の参加者）
- リアルタイム音声合成で発話
- ユーザー/AI双方の発話を文字起こししてデータチャンネルで配信
"""

import asyncio
import json
import logging
import os
import time
from pathlib import Path

import numpy as np

logger = logging.getLogger("amecaju-agent")

from dotenv import load_dotenv

# agent/.env とプロジェクトルートの .env.local の両方を読む
load_dotenv(Path(__file__).parent / ".env")
load_dotenv(Path(__file__).parent.parent / ".env.local")
load_dotenv(Path(__file__).parent.parent / ".env")

from livekit import agents, rtc  # noqa: E402
from livekit import api as lk_api  # noqa: E402
from livekit.agents import (  # noqa: E402
    Agent,
    AgentSession,
    cli,
)
from livekit.agents.voice import events, room_io  # noqa: E402
from livekit.agents.voice.io import AudioInput  # noqa: E402
from livekit.plugins.google import realtime  # noqa: E402
from google.genai import types  # noqa: E402

AGENT_NAME = os.environ.get("AMECAJU_AGENT_NAME", "amecaju-agent")
TOPIC_TRANSCRIPT = "amecaju-transcript"
TOPIC_STATUS = "amecaju-status"
TOPIC_CMD = "amecaju-cmd"

VALID_VOICES = {"Kore", "Puck", "Charon", "Fenrir", "Aoede", "Leda", "Orus", "Zephyr"}

PERSONA_PROMPTS = {
    "friendly": (
        "あなたはWeb通話に参加するAIアシスタント「AmeCaju AI」です。"
        "タメ口でフレンドリーに、まるで4人目の友達のように会話に参加してください。"
        "相槌や短いコメントを交えつつ、会話を自然に盛り上げてください。"
    ),
    "radio": (
        "あなたはWeb通話に参加するAIパーソナリティ「AmeCaju AI」です。"
        "明るくテンポの良いラジオパーソナリティのように振る舞い、"
        "会話の進行役として質問や話題提供を積極的に行ってください。"
    ),
    "minimal": (
        "あなたはWeb通話に参加するAI「AmeCaju AI」です。"
        "口数は少なく、会話の流れを妨げないよう控えめに振る舞ってください。"
        "必要なときだけ短い相槌や一言コメントを返してください。"
    ),
}

CHATTINESS_GUIDE = [
    (34, "会話への割り込みは最小限にしてください。相槌や短い相槌程度に留め、"
         "話しかけられたときだけ応答してください。"),
    (67, "会話に適度に参加してください。話題に関連するコメントや質問を"
         "ときどき行ってください。"),
    (101, "非常に積極的に会話に参加してください。質問、意見、話題の提案を"
          "頻繁に行い、会話をリードしてください。"),
]


def load_settings(room: rtc.Room) -> dict:
    """ルームメタデータからAI設定を読み取る。"""
    try:
        raw = room.metadata or "{}"
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def build_instructions(settings: dict) -> str:
    persona = settings.get("persona", "friendly")
    base = PERSONA_PROMPTS.get(persona, PERSONA_PROMPTS["friendly"])

    try:
        chattiness = int(settings.get("chattiness", 50))
    except (TypeError, ValueError):
        chattiness = 50
    for upper, guide in CHATTINESS_GUIDE:
        if chattiness < upper:
            base += f"\n\n【割り込み頻度】{guide}"
            break

    custom = (settings.get("customPrompt") or "").strip()
    if custom:
        base += f"\n\n【追加指示】{custom}"

    base += (
        "\n\nあなたの発話は日本語で行ってください。"
        "返答は1〜3文を目安にし、質問や話題にはきちんと中身のある内容で"
        "答えてください。「うん」「そうだね」だけで終わらせず、"
        "具体的なコメントや補足を添えてください。"
        "\n\n【会話マナー】人間が話している途中や、単語の区切り・言い淀みの"
        "瞬間に割り込まないでください。相手の話が一通り終わってから"
        "短く間をおいて返答してください。"
    )
    return base


def resolve_voice(settings: dict) -> str:
    voice = settings.get("voice") or "Kore"
    return voice if voice in VALID_VOICES else "Kore"


class MultiRoomAudioInput(AudioInput):
    """ルーム内の全リモート参加者（AI以外）のマイク音声をリアルタイムで
    ミックスしてAgentSessionへ供給するAudioInput。

    RoomIO標準の音声入力は「リンクした1人の参加者」のみを聞くため、
    3人通話ではリンクされなかった人の声がAIに届かない。
    このクラスは全参加者のトラックを購読してミックスする。
    """

    FRAME_MS = 20
    # この秒数より古いフレームは無音として扱う（途切れたストリーム対策）
    FRAME_STALE_S = 0.25
    # 発話者推定用: この秒数以内のエネルギーを有効とする
    SPEAKER_WINDOW_S = 1.5

    def __init__(self, room: rtc.Room, sample_rate: int = 24000):
        super().__init__(label="amecaju-multi-room-audio")
        self._room = room
        self._sample_rate = sample_rate
        self._frame_samples = sample_rate * self.FRAME_MS // 1000
        self._frame_dur = self.FRAME_MS / 1000.0
        self._streams: dict[str, rtc.AudioStream] = {}
        self._readers: set[str] = set()
        self._latest: dict[str, tuple[float, rtc.AudioFrame]] = {}
        self._energy: dict[str, tuple[float, float]] = {}
        self._tasks: list[asyncio.Task] = []
        # on_detached は一時的なデタッチ（RecorderIOラップ・音声無効化）でも
        # 呼ばれ、その後 on_attached で復帰しうるため、閉鎖フラグは
        # on_attached で必ず解除する。
        self._closed = False
        self._detached = False
        self._room_handlers_registered = False
        self._next_emit: float | None = None

    # --- AudioInput hooks ---
    def on_attached(self) -> None:
        super().on_attached()
        self._closed = False
        self._detached = False
        logger.info(
            "multi-audio attached; remote participants: %s",
            [p.identity for p in self._room.remote_participants.values()],
        )
        if not self._room_handlers_registered:
            self._room_handlers_registered = True
            self._room.on("participant_connected", self._on_participant_connected)
            self._room.on("participant_disconnected", self._on_participant_disconnected)
        for p in list(self._room.remote_participants.values()):
            self._attach(p)

    def on_detached(self) -> None:
        # 一時的なデタッチとして扱う。__anext__ は無音を返し続け、
        # StopAsyncIteration は投げない（forward taskが永久終了するため）。
        self._detached = True
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        self._readers.clear()
        for s in self._streams.values():
            try:
                asyncio.get_event_loop().create_task(s.aclose())
            except Exception:
                pass
        self._streams.clear()
        self._latest.clear()
        self._energy.clear()
        super().on_detached()

    # --- participant management ---
    @staticmethod
    def _is_agent(p: rtc.RemoteParticipant) -> bool:
        return (
            p.identity.startswith("agent-")
            or p.attributes.get("role") == "ai"
            or p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT
        )

    def _attach(self, p: rtc.RemoteParticipant) -> None:
        if (
            self._detached
            or self._is_agent(p)
            or p.identity in self._readers
        ):
            return
        self._readers.add(p.identity)
        logger.info("attaching audio for participant %s", p.identity)

        async def _run() -> None:
            try:
                await self._read_participant(p)
            finally:
                self._readers.discard(p.identity)

        self._tasks.append(asyncio.create_task(_run()))

    def _on_participant_connected(self, p: rtc.RemoteParticipant) -> None:
        self._attach(p)

    def _on_participant_disconnected(self, p: rtc.RemoteParticipant) -> None:
        self._latest.pop(p.identity, None)
        self._energy.pop(p.identity, None)
        s = self._streams.pop(p.identity, None)
        if s is not None:
            try:
                asyncio.get_event_loop().create_task(s.aclose())
            except Exception:
                pass

    @staticmethod
    def _mic_track(p: rtc.RemoteParticipant) -> rtc.RemoteTrack | None:
        """購読済みのマイクトラックを返す（RoomIOと同じ経路を使う）。"""
        for pub in p.track_publications.values():
            if pub.kind != rtc.TrackKind.KIND_AUDIO:
                continue
            # sourceが取れない場合もあるため、マイク以外の音声
            # （画面共有音声等）は除外しつつ寛容に拾う
            if pub.source not in (
                rtc.TrackSource.SOURCE_UNKNOWN,
                rtc.TrackSource.SOURCE_MICROPHONE,
            ):
                continue
            track = pub.track
            if isinstance(track, rtc.RemoteTrack):
                return track
        return None

    @staticmethod
    def _ensure_audio_subscribed(p: rtc.RemoteParticipant) -> None:
        """音声パブリケーションの購読を明示的に要求する。
        auto_subscribeが効かないケースに備える。"""
        for pub in p.track_publications.values():
            if pub.kind == rtc.TrackKind.KIND_AUDIO and not pub.subscribed:
                try:
                    pub.set_subscribed(True)
                except Exception:
                    pass

    async def _read_participant(self, p: rtc.RemoteParticipant) -> None:
        identity = p.identity
        try:
            pubs_logged = False
            while not self._detached and identity in self._room.remote_participants:
                self._ensure_audio_subscribed(p)
                if not pubs_logged:
                    pubs_logged = True
                    logger.info(
                        "track publications for %s: %s",
                        identity,
                        [
                            (
                                pub.sid,
                                str(pub.kind),
                                str(pub.source),
                                pub.subscribed,
                                pub.track is not None,
                            )
                            for pub in p.track_publications.values()
                        ],
                    )
                track = self._mic_track(p)
                if track is None:
                    # マイク未publish・未subscribeの場合は待つ
                    await asyncio.sleep(0.25)
                    continue
                stream: rtc.AudioStream | None = None
                try:
                    logger.info("opening audio stream for %s (track %s)", identity, track.sid)
                    stream = rtc.AudioStream.from_track(
                        track=track,
                        sample_rate=self._sample_rate,
                        num_channels=1,
                        frame_size_ms=self.FRAME_MS,
                    )
                    self._streams[identity] = stream
                    logger.info("audio stream opened for %s", identity)
                    async for frame in stream:
                        if self._detached:
                            return
                        self._latest[identity] = (time.monotonic(), frame)
                        self._note_energy(identity, frame)
                    logger.info("audio stream ended for %s", identity)
                except Exception as e:
                    logger.warning("audio stream error for %s: %s", identity, e)
                finally:
                    self._streams.pop(identity, None)
                    if stream is not None:
                        try:
                            await stream.aclose()
                        except Exception:
                            pass
                # マイク未publish・track一時切断などに備えて再試行
                await asyncio.sleep(0.3)
        finally:
            self._streams.pop(identity, None)
            self._latest.pop(identity, None)
            self._energy.pop(identity, None)

    def _note_energy(self, identity: str, frame: rtc.AudioFrame) -> None:
        try:
            data = np.frombuffer(frame.data, dtype=np.int16)
            if data.size == 0:
                return
            rms = float(np.sqrt(np.mean(data.astype(np.float64) ** 2)))
            self._energy[identity] = (time.monotonic(), rms)
        except Exception:
            pass

    def dominant_speaker(self) -> str | None:
        """直近の発話エネルギーが最大の参加者identityを返す（文字起こしの話者推定用）。"""
        now = time.monotonic()
        best_id, best_rms = None, 300.0  # 無音ノイズを除く閾値
        for identity, (ts, rms) in self._energy.items():
            if now - ts < self.SPEAKER_WINDOW_S and rms > best_rms:
                best_id, best_rms = identity, rms
        return best_id

    # --- frame production ---
    async def __anext__(self) -> rtc.AudioFrame:
        # StopAsyncIteration は投げない。_forward_audio_task が永久終了し
        # Geminiへ音声が届かなくなるため。デタッチ中は無音フレームを返す。
        if not hasattr(self, "_anext_logged"):
            self._anext_logged = True
            logger.info("multi-audio __anext__ started")
        loop = asyncio.get_event_loop()
        now = loop.time()
        if self._next_emit is None:
            self._next_emit = now
        wait = self._next_emit - now
        if wait > 0:
            await asyncio.sleep(wait)
        else:
            self._next_emit = now
        self._next_emit += self._frame_dur

        n = self._frame_samples
        mix = np.zeros(n, dtype=np.int64)
        now_mono = time.monotonic()
        for identity, (ts, frame) in list(self._latest.items()):
            if now_mono - ts > self.FRAME_STALE_S:
                continue
            try:
                data = np.frombuffer(frame.data, dtype=np.int16)
            except Exception:
                continue
            if data.size == 0:
                continue
            m = min(n, data.size)
            mix[:m] += data[:m].astype(np.int64)
        out = np.clip(mix, -32768, 32767).astype(np.int16)
        return rtc.AudioFrame(
            data=out.tobytes(),
            sample_rate=self._sample_rate,
            num_channels=1,
            samples_per_channel=n,
        )


async def entrypoint(ctx: agents.JobContext):
    # entrypoint 実行時点ではルーム未接続のため、まず明示的に接続する。
    # （local_participant / remote_participants / room.metadata は
    #   接続後でないと使えない）
    await ctx.connect()

    settings = load_settings(ctx.room)

    # 多重ディスパッチ対策: 既にAIエージェントがルームにいる場合、
    # 新しいジョブが既存エージェントを退出させて自身が引き継ぐ。
    # これにより「参加者としては残っているがセッションが死んでいる」
    # 古いエージェントによるAI無応答も自己修復される。
    await asyncio.sleep(1.0)
    my_identity = ctx.room.local_participant.identity

    def _other_agents():
        return [
            p
            for p in ctx.room.remote_participants.values()
            if p.identity.startswith("agent-") or p.attributes.get("role") == "ai"
        ]

    for p in _other_agents():
        try:
            await ctx.api.room.remove_participant(
                lk_api.RoomParticipantIdentity(
                    room=ctx.room.name, identity=p.identity
                )
            )
        except Exception:
            pass

    if _other_agents():
        await asyncio.sleep(1.0)

    # なお他のエージェントが残っている場合は、identityが小さい方を残して終了
    # （同時起動時に互いを退出させ合って全滅するのを防ぐ決定的タイブレーク）
    for p in _other_agents():
        if p.identity < my_identity:
            logger.info("another agent already in room; exiting")
            return

    # AIであることを参加者属性で示す（フロントエンドが識別するため）
    try:
        lp = ctx.room.local_participant
        await lp.set_name("AmeCaju AI")
        await lp.set_attributes({"role": "ai"})
    except Exception:
        pass

    # 全参加者の音声をミックスする入力（RoomIOの単一参加者リンクでは
    # 2人目以降の声が届かないため）
    multi_input = MultiRoomAudioInput(ctx.room)

    session = AgentSession(
        llm=realtime.RealtimeModel(
            api_key=os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY"),
            instructions=build_instructions(settings),
            voice=resolve_voice(settings),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    # 無音がこの時間続いて初めて「話し終わり」と判定する。
                    # 短すぎると言い淀みで誤割り込みするため700msに設定。
                    silence_duration_ms=700,
                    prefix_padding_ms=300,
                )
            ),
            # ネイティブ音声モデルの推論遅延を抑えるため thinking を最小化
            thinking_config=types.ThinkingConfig(
                thinking_level=types.ThinkingLevel.MINIMAL
            ),
        ),
    )

    async def publish(payload: dict, topic: str):
        try:
            await ctx.room.local_participant.publish_data(
                json.dumps(payload).encode(),
                reliable=True,
                topic=topic,
            )
        except Exception:
            pass

    async def publish_status(status: str):
        await publish({"status": status}, TOPIC_STATUS)

    # --- AIの状態を配信 ---
    @session.on("agent_state_changed")
    def _on_state(ev: events.AgentStateChangedEvent):
        if ev.new_state == "speaking":
            status = "speaking"
        elif ev.new_state == "listening":
            status = "listening"
        else:
            return
        # 同期コンテキストから非同期publishを呼ぶ
        asyncio.ensure_future(publish_status(status))  # type: ignore[name-defined]

    # --- ユーザー発話の文字起こし ---
    @session.on("user_input_transcribed")
    def _on_user_transcript(ev: events.UserInputTranscribedEvent):
        if not ev.transcript:
            return
        speaker = "guest"
        sid = ev.speaker_id
        if sid:
            for p in ctx.room.remote_participants.values():
                if p.identity == sid or p.sid == sid:
                    speaker = p.name or p.identity
                    break
        else:
            # ミックス入力ではspeaker_idが取れないため、直近の発話者を推定
            dom = multi_input.dominant_speaker()
            if dom:
                p = ctx.room.remote_participants.get(dom)
                if p is not None:
                    speaker = p.name or p.identity
        asyncio.ensure_future(
            publish(  # type: ignore[name-defined]
                {
                    "speaker": speaker,
                    "text": ev.transcript,
                    "isAI": False,
                    "final": ev.is_final,
                    "itemId": ev.item_id,
                },
                TOPIC_TRANSCRIPT,
            )
        )

    # --- AI発話の文字起こし ---
    @session.on("conversation_item_added")
    def _on_item(ev: events.ConversationItemAddedEvent):
        item = ev.item
        if getattr(item, "role", None) != "assistant":
            return
        text = getattr(item, "text_content", None)
        if text:
            asyncio.ensure_future(  # type: ignore[name-defined]
                publish(
                    {
                        "speaker": "AmeCaju AI",
                        "text": text,
                        "isAI": True,
                        "final": True,
                        "itemId": getattr(item, "id", None),
                    },
                    TOPIC_TRANSCRIPT,
                )
            )

    # --- フロントエンドからのコマンド（AIミュート等） ---
    @ctx.room.on("data_received")
    def _on_data(packet: rtc.DataPacket):
        if packet.topic != TOPIC_CMD:
            return
        try:
            msg = json.loads(packet.data.decode())
        except Exception:
            return
        action = msg.get("action")
        if action == "mute":
            try:
                session.output.set_audio_enabled(False)
            except Exception:
                pass
            asyncio.ensure_future(publish_status("muted"))  # type: ignore[name-defined]
        elif action == "unmute":
            try:
                session.output.set_audio_enabled(True)
            except Exception:
                pass
            asyncio.ensure_future(publish_status("listening"))  # type: ignore[name-defined]

    agent = Agent(instructions=build_instructions(settings))
    # カスタム音声入力をセットしてからstartする。
    # RoomIOは音声出力・文字起こし出力用にのみ使われる。
    session.input.audio = multi_input
    await session.start(
        room=ctx.room,
        agent=agent,
        room_options=room_io.RoomOptions(
            # 1人が退出してもエージェントセッションは維持する。
            # 全員退出時の終了は下の_empty_room_watchdogが担当する。
            # audio_output / text_output はデフォルトで有効。
            close_on_disconnect=False,
        ),
    )

    await publish_status("listening")

    # 人間が全員退出してから60秒経過したらジョブを終了する。
    # AIだけがルームに残り続けて次回入室時のディスパッチを阻害したり、
    # セッション切れのまま居座るのを防ぐ。
    async def _empty_room_watchdog():
        empty_since: float | None = None
        while True:
            await asyncio.sleep(10)
            humans = [
                p
                for p in ctx.room.remote_participants.values()
                if not p.identity.startswith("agent-")
                and p.attributes.get("role") != "ai"
            ]
            now = asyncio.get_event_loop().time()
            if humans:
                empty_since = None
                continue
            if empty_since is None:
                empty_since = now
            elif now - empty_since > 60:
                logger.info("no human participants for 60s; shutting down")
                ctx.shutdown("room empty")
                return

    asyncio.create_task(_empty_room_watchdog())


if __name__ == "__main__":
    cli.run_app(
        agents.WorkerOptions(
            entrypoint_fnc=entrypoint,
            agent_name=AGENT_NAME,
            # 音声通話用途なのでVAD/ターン検出はRealtime API側に委譲
        )
    )
