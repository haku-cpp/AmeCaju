AmeCaju

AI memo, Call, Join
3人の音声通話に、AIが4人目のメンバーとして参入してくるリアルタイム文字起こし＆通話Webアプリです。

名前の由来
語尾の響きと意味を整えて AmeCaju（アメカジュ） になりました。
ある言語圏では、語尾の -aj は発音のしやすさから -aju に変化します（諸説あり）。

主な機能
• 3人向け高音質音声通話: WebRTC (LiveKit) による低遅延でクリアなボイスチャット
• AIのリアルタイム参入: Gemini Multimodal Live API により、AIが会話の流れを聞いて声で相槌を打ったり発言したりします
• リアルタイム文字起こし（AI memo）: 通話中の3人の発言とAIのコメントを自動でテキスト化し、ワンクリックでコピー可能
• 表情が変わるAIアバター: 待機中 (-=-) や発話中 ([o_o]) に合わせて半角顔文字の表情が変化
• AIの性格・頻度カスタマイズ: 画面右上の設定パネルから、AIの口調や割り込み頻度をリアルタイムに調整可能

画面構成（6:4レイアウト）
• 左側エリア（60%）: 通話参加・退出、AIステータスカード、Discord風の参加メンバー表示（発話検知で枠が発光）、マイク＆AI召喚コントロール
• 右側エリア（40%）: 上部にAIのキャラクター・声の設定パネル、下部にリアルタイム文字起こしログ（AI memo）

技術スタック
• Frontend: Next.js (App Router), TypeScript, Tailwind CSS, LiveKit Components
• WebRTC / Audio: LiveKit Cloud
• AI Voice & Transcription: Gemini Multimodal Live API (livekit-agents)

環境変数（Setup）
動作には以下の環境変数の設定が必要です。
env
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=your_livekit_api_key
LIVEKIT_API_SECRET=your_livekit_api_secret
GEMINI_API_KEY=your_gemini_api_key

## 開発・起動方法

### 1. フロントエンド（Next.js）

```bash
npm install
npm run dev   # http://localhost:3000
```

### 2. AIエージェント（Python 3.12推奨）

```bash
cd agent
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS/Linux
pip install -r requirements.txt
```

`agent/.env`（またはプロジェクトルートの `.env.local`）に上記と同じ環境変数を設定し、別ターミナルで:

```bash
python agent.py dev
```

ブラウザで「通話に入る」を押すと、AIエージェントが自動でルームにディスパッチされ、4人目の参加者として参加します。

## プロジェクト構成

```
AmeCaju/
├── app/                    # Next.js App Router
│   ├── api/token/          # LiveKitトークン発行 + エージェントディスパッチ
│   ├── api/room-meta/      # AI設定をルームメタデータへ保存
│   └── api/agent/dispatch/ # AIエージェント手動召喚
├── components/
│   └── AmeCajuApp.tsx      # 6:4レイアウトのUI全体
└── agent/                  # Python AIエージェント
    └── agent.py            # livekit-agents + Gemini Multimodal Live API
```
