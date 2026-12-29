import { NextResponse } from "next/server";
import {
  AccessToken,
  AgentDispatchClient,
  RoomServiceClient,
} from "livekit-server-sdk";

function httpUrl(wsUrl: string) {
  return wsUrl.replace(/^wss:/, "https:").replace(/^ws:/, "http:");
}

export async function POST(req: Request) {
  const { name, roomName, settings } = await req.json();

  const livekitUrl = process.env.LIVEKIT_URL;
  const apiKey = process.env.LIVEKIT_API_KEY;
  const apiSecret = process.env.LIVEKIT_API_SECRET;

  if (!livekitUrl || !apiKey || !apiSecret) {
    return NextResponse.json(
      { error: "LiveKit credentials are not configured" },
      { status: 500 }
    );
  }

  const room = roomName || `amecaju-${Math.random().toString(36).slice(2, 8)}`;

  try {
    const roomService = new RoomServiceClient(
      httpUrl(livekitUrl),
      apiKey,
      apiSecret
    );

    // AIへの設定をルームメタデータとして保存（エージェントが起動時に読む）
    if (settings) {
      await roomService
        .updateRoomMetadata(room, JSON.stringify(settings))
        .catch(() => {
          /* ルーム未作成時は無視 */
        });
    }

    // AIエージェントをルームにディスパッチ（既にAIがいる場合はスキップ）
    let agentPresent = false;
    try {
      const participants = await roomService.listParticipants(room);
      agentPresent = participants.some(
        (p) =>
          p.identity.startsWith("agent-") ||
          p.name === "AmeCaju AI" ||
          p.attributes?.["role"] === "ai"
      );
    } catch {
      /* ルーム未作成時はagentPresent=falseのまま */
    }

    if (!agentPresent) {
      const dispatchClient = new AgentDispatchClient(
        httpUrl(livekitUrl),
        apiKey,
        apiSecret
      );
      await dispatchClient
        .createDispatch(room, "amecaju-agent")
        .catch(() => {
          /* 既にディスパッチ済み or エージェント未起動の場合は無視 */
        });
    }

    const at = new AccessToken(apiKey, apiSecret, {
      identity: `user-${crypto.randomUUID()}`,
      name: name || "guest",
      ttl: "2h",
    });
    at.addGrant({
      roomJoin: true,
      room,
      canPublish: true,
      canSubscribe: true,
      canPublishData: true,
    });

    const token = await at.toJwt();
    return NextResponse.json({ token, url: livekitUrl, room });
  } catch (e) {
    return NextResponse.json(
      { error: e instanceof Error ? e.message : "token error" },
      { status: 500 }
    );
  }
}
