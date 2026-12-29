import { NextResponse } from "next/server";
import { AgentDispatchClient, RoomServiceClient } from "livekit-server-sdk";

function httpUrl(wsUrl: string) {
  return wsUrl.replace(/^wss:/, "https:").replace(/^ws:/, "http:");
}

export async function POST(req: Request) {
  const { room } = await req.json();
  const livekitUrl = process.env.LIVEKIT_URL;
  const apiKey = process.env.LIVEKIT_API_KEY;
  const apiSecret = process.env.LIVEKIT_API_SECRET;

  if (!livekitUrl || !apiKey || !apiSecret || !room) {
    return NextResponse.json({ error: "bad request" }, { status: 400 });
  }

  try {
    const http = httpUrl(livekitUrl);

    // 既にAIエージェントがルームにいる場合はスキップ（多重召喚防止）
    const roomService = new RoomServiceClient(http, apiKey, apiSecret);
    const participants = await roomService.listParticipants(room);
    const agentPresent = participants.some(
      (p) =>
        p.identity.startsWith("agent-") ||
        p.name === "AmeCaju AI" ||
        p.attributes?.["role"] === "ai"
    );
    if (agentPresent) {
      return NextResponse.json({ ok: true, skipped: "agent already present" });
    }

    const dispatchClient = new AgentDispatchClient(http, apiKey, apiSecret);
    const dispatch = await dispatchClient.createDispatch(room, "amecaju-agent");
    return NextResponse.json({ ok: true, dispatchId: dispatch.id });
  } catch (e) {
    return NextResponse.json(
      { error: e instanceof Error ? e.message : "dispatch error" },
      { status: 500 }
    );
  }
}
