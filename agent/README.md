# AmeCaju Agent (Python)

このディレクトリには LiveKit Agents 上で動作する AI エージェントが含まれます。
Gemini Multimodal Live API と接続し、音声での会話参加・音声発話・リアルタイム文字起こしを行います。

## セットアップ

```bash
cd agent
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS/Linux
pip install -r requirements.txt
```

## 環境変数

プロジェクトルートの `.env.local`（Next.js 用）と `agent/.env`（エージェント用）の両方に設定してください。

```
LIVEKIT_URL=wss://...
LIVEKIT_API_KEY=...
LIVEKIT_API_SECRET=...
GEMINI_API_KEY=...
```

## 起動

```bash
python agent.py dev
```

`dev` モードではローカルのエージェントとして起動し、Next.js の `/api/token` から
`amecaju-agent` という名前でディスパッチされます。

## データチャンネル

フロントエンドとは以下の topic で通信します。

- `amecaju-transcript`: 文字起こし `{ speaker, text, isAI, final }`
- `amecaju-status`: AIの状態 `{ status: "listening" | "speaking" | "muted" }`
- `amecaju-cmd`: コマンド `{ action: "mute" | "unmute" }`（受信のみ）

ルームメタデータ（JSON）からペルソナ・声・割り込み頻度を読み取ります。
