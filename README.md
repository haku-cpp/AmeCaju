# AmeCaju（アメカジュ）

AI memo, Call & Jump-in — 最大3人の人間がブラウザで音声通話し、AIが4人目の参加者としてリアルタイムに会話へ参入するWebアプリ。

## 構成

```
AmeCaju/
├── app/                  # Next.js (App Router) フロントエンド
│   ├── api/token/        # LiveKitアクセストークン発行 + エージェントディスパッチ
│   ├── api/room-meta/    # AI設定をルームメタデータへ保存
│   └── api/agent/dispatch/ # AIエージェントの手動召喚
├── components/
│   └── AmeCajuApp.tsx    # 6:4 レイアウトのUI全体
└── agent/                # Python AIエージェント (LiveKit Agents + Gemini Live API)
    └── agent.py
```

## セットアップ

1. `.env.example` を `.env.local` にコピーし、以下を設定:

```
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=...
LIVEKIT_API_SECRET=...
GEMINI_API_KEY=...
```

2. フロントエンド起動:

```bash
npm install
npm run dev
```

3. AIエージェント起動（別ターミナル、Python 3.12推奨）:

```bash
cd agent
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
# agent/.env に同じ環境変数を設定
python agent.py dev
```

## 使い方

- 「通話に入る」でルームに参加（最大3人）。
- AIは自動でディスパッチされ、参加者として音声発話＋文字起こしを行う。
- 右下の「AI」ボタンでAIのミュート/召喚を切り替え。
- 右上の設定パネルでペルソナ・割り込み頻度・声を変更（「設定を適用」でルームに反映）。
- 「メモをコピー」で文字起こしログをコピー。
