import { NextResponse } from "next/server";
import { RoomServiceClient } from "livekit-server-sdk";

function httpUrl(wsUrl: string) {
  return wsUrl.replace(/^wss:/, "https:").replace(/^ws:/, "http:");
}

export async function POST(req: Request) {
  const { room, settings } = await req.json();
  const livekitUrl = process.env.LIVEKIT_URL;
  const apiKey = process.env.LIVEKIT_API_KEY;
  const apiSecret = process.env.LIVEKIT_API_SECRET;

  if (!livekitUrl || !apiKey || !apiSecret || !room) {
    return NextResponse.json({ error: "bad request" }, { status: 400 });
  }

  try {
    const roomService = new RoomServiceClient(
      httpUrl(livekitUrl),
      apiKey,
      apiSecret
    );
    await roomService.updateRoomMetadata(room, JSON.stringify(settings));
    return NextResponse.json({ ok: true });
  } catch (e) {
    return NextResponse.json(
      { error: e instanceof Error ? e.message : "error" },
      { status: 500 }
    );
  }
}
