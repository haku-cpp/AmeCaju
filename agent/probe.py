"""ルームに参加してエージェントのデータチャンネル/参加者を観測するプローブ"""
import asyncio, json, sys
from livekit import rtc

token_json = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "/tmp/probe_token.json"))

async def main():
    room = rtc.Room()

    @room.on("data_received")
    def on_data(packet: rtc.DataPacket):
        try:
            msg = json.loads(packet.data.decode())
        except Exception:
            msg = packet.data[:200]
        print(f"[DATA topic={packet.topic}] {msg}", flush=True)

    @room.on("participant_connected")
    def on_join(p):
        print(f"[JOIN] {p.identity} name={p.name} attrs={dict(p.attributes)}", flush=True)

    @room.on("participant_disconnected")
    def on_leave(p):
        print(f"[LEAVE] {p.identity}", flush=True)

    await room.connect(token_json["url"], token_json["token"])
    print("connected to", token_json["room"], flush=True)
    for i in range(90):
        await asyncio.sleep(1)
        if i % 15 == 0:
            parts = room.remote_participants
            print(f"[t={i}s] remote participants: {[(p.identity, p.name) for p in parts.values()]}", flush=True)
    await room.disconnect()

asyncio.run(main())
