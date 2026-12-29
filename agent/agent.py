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
from pathlib import Path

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
    RoomInputOptions,
    RoomOutputOptions,
    cli,
)
from livekit.agents.voice import events  # noqa: E402
from livekit.plugins.google import realtime  # noqa: E402
from google.genai import types  # noqa: E402

AGENT_NAME = "amecaju-agent"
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
    await session.start(
        room=ctx.room,
        agent=agent,
        # 1人が退出してもエージェントセッションは維持する。
        # 全員退出時の終了は下の_empty_room_watchdogが担当する。
        room_input_options=RoomInputOptions(close_on_disconnect=False),
        room_output_options=RoomOutputOptions(
            transcription_enabled=True,
            audio_enabled=True,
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
