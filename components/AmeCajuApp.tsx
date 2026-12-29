"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  Room,
  RoomEvent,
  Track,
  type LocalParticipant,
  type Participant,
  type RemoteTrack,
  type RemoteTrackPublication,
} from "livekit-client";

// ---------- types ----------

type Persona = "friendly" | "radio" | "minimal" | "custom";

interface Settings {
  persona: Persona;
  customPrompt: string;
  chattiness: number; // 0 = 控えめ, 100 = 積極的
  voice: string;
}

interface TranscriptEntry {
  id: number;
  key: string;
  speaker: string;
  text: string;
  isAI: boolean;
  final: boolean;
}

type AiStatus = "waiting" | "listening" | "speaking" | "muted";

const DEFAULT_SETTINGS: Settings = {
  persona: "friendly",
  customPrompt: "",
  chattiness: 50,
  voice: "Kore",
};

const PERSONA_LABELS: Record<Persona, string> = {
  friendly: "フレンドリー（タメ口）",
  radio: "ラジオパーソナリティ風",
  minimal: "控えめな相槌役",
  custom: "カスタム（自由記述）",
};

const VOICES = ["Kore", "Puck", "Charon", "Fenrir", "Aoede", "Leda"];

const AI_FACES: Record<AiStatus, string[]> = {
  waiting: ["-=-", "[-_-]", "(- -)"],
  listening: ["[-_-]", "[-.-]", "(・_・)"],
  speaking: ["[o_o]", "^o^", "[>_<]"],
  muted: ["[-x-]", "[x_x]", "(-_-;)"],
};

function isAiParticipant(p: Participant) {
  return (
    p.attributes?.["role"] === "ai" ||
    p.name === "AmeCaju AI" ||
    p.identity.startsWith("agent")
  );
}

function faceFor(status: AiStatus, tick: number) {
  const faces = AI_FACES[status];
  return faces[tick % faces.length];
}

// ---------- component ----------

export default function AmeCajuApp() {
  const [name, setName] = useState("");
  const [roomName, setRoomName] = useState("");
  const [connecting, setConnecting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [joined, setJoined] = useState(false);

  const [settings, setSettings] = useState<Settings>(DEFAULT_SETTINGS);
  const [transcripts, setTranscripts] = useState<TranscriptEntry[]>([]);
  const [participants, setParticipants] = useState<Participant[]>([]);
  const [localParticipant, setLocalParticipant] =
    useState<LocalParticipant | null>(null);
  const [speakingIds, setSpeakingIds] = useState<Set<string>>(new Set());
  const [aiStatus, setAiStatus] = useState<AiStatus>("waiting");
  const [micEnabled, setMicEnabled] = useState(true);
  const [aiMutedLocal, setAiMutedLocal] = useState(false);
  const [copied, setCopied] = useState(false);
  const [faceTick, setFaceTick] = useState(0);

  const roomRef = useRef<Room | null>(null);
  const logRef = useRef<HTMLDivElement | null>(null);
  const audioRef = useRef<HTMLDivElement | null>(null);
  const idRef = useRef(0);

  // リモート参加者（人間・AI）の音声を<audio>要素にアタッチして再生する
  const attachAudio = useCallback((track: RemoteTrack) => {
    const container = audioRef.current;
    if (!container || track.kind !== Track.Kind.Audio) return;
    if (track.attachedElements.length > 0) return;
    const el = track.attach();
    el.autoplay = true;
    container.appendChild(el);
  }, []);

  const attachParticipantAudio = useCallback(
    (p: Participant) => {
      for (const pub of p.trackPublications.values()) {
        const t = (pub as RemoteTrackPublication).track;
        if (t) attachAudio(t as RemoteTrack);
      }
    },
    [attachAudio]
  );

  // 顔文字をゆっくり切り替え
  useEffect(() => {
    const t = setInterval(() => setFaceTick((v) => v + 1), 2500);
    return () => clearInterval(t);
  }, []);

  // ログの自動スクロール
  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
  }, [transcripts]);

  const sendData = useCallback((payload: unknown, topic: string) => {
    const r = roomRef.current;
    if (!r) return;
    r.localParticipant
      .publishData(new TextEncoder().encode(JSON.stringify(payload)), {
        reliable: true,
        topic,
      })
      .catch(() => {});
  }, []);

  const join = useCallback(async () => {
    setError(null);
    setConnecting(true);
    try {
      const res = await fetch("/api/token", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: name || "guest",
          roomName: roomName || undefined,
          settings,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "failed to get token");

      const r = new Room({
        adaptiveStream: true,
        dynacast: true,
        audioCaptureDefaults: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      roomRef.current = r;

      r.on(RoomEvent.ParticipantConnected, (p) =>
        setParticipants((prev) => [...prev.filter((x) => x.sid !== p.sid), p])
      );
      r.on(RoomEvent.ParticipantDisconnected, (p) =>
        setParticipants((prev) => prev.filter((x) => x.sid !== p.sid))
      );
      r.on(RoomEvent.ParticipantAttributesChanged, () =>
        setParticipants([...(r.remoteParticipants?.values() ?? [])])
      );
      r.on(RoomEvent.ActiveSpeakersChanged, (speakers) =>
        setSpeakingIds(new Set(speakers.map((s) => s.sid)))
      );
      r.on(RoomEvent.TrackSubscribed, (track) => {
        attachAudio(track as RemoteTrack);
      });
      r.on(RoomEvent.TrackUnsubscribed, (track) => {
        (track as RemoteTrack).detach().forEach((el) => el.remove());
      });
      r.on(RoomEvent.DataReceived, (payload, _p, _k, topic) => {
        try {
          const msg = JSON.parse(new TextDecoder().decode(payload));
          if (topic === "amecaju-transcript") {
            const key = `${msg.isAI ? "ai" : msg.speaker || "unknown"}:${
              msg.itemId || ""
            }`;
            setTranscripts((prev) => {
              let idx = prev.findIndex((t) => t.key === key);
              // itemIdが無い場合は同一話者の最新interim行にフォールバック
              if (idx < 0 && !msg.itemId) {
                const speakerKey = msg.isAI ? "ai" : msg.speaker || "unknown";
                for (let i = prev.length - 1; i >= 0; i--) {
                  const t = prev[i];
                  if (!t.final && (t.isAI ? "ai" : t.speaker) === speakerKey) {
                    idx = i;
                    break;
                  }
                }
              }
              if (msg.final === false) {
                // 認識途中（interim）: 同じキーの行を最新テキストで上書き
                if (idx >= 0) {
                  const next = [...prev];
                  next[idx] = { ...next[idx], text: msg.text || "" };
                  return next;
                }
                return [
                  ...prev,
                  {
                    id: ++idRef.current,
                    key,
                    speaker: msg.speaker || "unknown",
                    text: msg.text || "",
                    isAI: !!msg.isAI,
                    final: false,
                  },
                ];
              }
              // 確定発話: 既存のinterim行があれば確定に更新、なければ追加
              if (idx >= 0) {
                const next = [...prev];
                next[idx] = {
                  ...next[idx],
                  text: msg.text || next[idx].text,
                  final: true,
                };
                return next;
              }
              // 保険: 直近の確定行と話者・本文が完全一致する重複は破棄
              const speakerName = msg.isAI ? "ai" : msg.speaker || "unknown";
              const text = msg.text || "";
              const isDup = prev
                .slice(-3)
                .some(
                  (t) =>
                    t.final &&
                    (t.isAI ? "ai" : t.speaker) === speakerName &&
                    t.text === text
                );
              if (isDup) return prev;
              return [
                ...prev,
                {
                  id: ++idRef.current,
                  key,
                  speaker: msg.speaker || "unknown",
                  text: msg.text || "",
                  isAI: !!msg.isAI,
                  final: true,
                },
              ];
            });
          } else if (topic === "amecaju-status" && msg.status) {
            setAiStatus(
              aiMutedLocal && msg.status !== "muted" ? "muted" : msg.status
            );
          }
        } catch {
          /* ignore */
        }
      });

      await r.connect(data.url, data.token);
      setRoomName(data.room);
      setLocalParticipant(r.localParticipant);
      setParticipants([...(r.remoteParticipants?.values() ?? [])]);
      for (const p of r.remoteParticipants?.values() ?? []) {
        attachParticipantAudio(p);
      }
      await r.localParticipant.setMicrophoneEnabled(true);
      setMicEnabled(true);
      setJoined(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "接続に失敗しました");
    } finally {
      setConnecting(false);
    }
  }, [name, roomName, settings, aiMutedLocal, attachAudio, attachParticipantAudio]);

  const leave = useCallback(async () => {
    await roomRef.current?.disconnect();
    roomRef.current = null;
    setJoined(false);
    setLocalParticipant(null);
    setParticipants([]);
    setSpeakingIds(new Set());
    setAiStatus("waiting");
    setAiMutedLocal(false);
  }, []);

  const toggleMic = useCallback(async () => {
    const r = roomRef.current;
    if (!r) return;
    const next = !micEnabled;
    await r.localParticipant.setMicrophoneEnabled(next);
    setMicEnabled(next);
  }, [micEnabled]);

  const toggleAi = useCallback(async () => {
    const aiPresent = participants.some(isAiParticipant);
    if (!aiPresent) {
      // AI未参加 → ディスパッチして召喚
      await fetch("/api/agent/dispatch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ room: roomName }),
      }).catch(() => {});
      setAiMutedLocal(false);
      setAiStatus("listening");
      return;
    }
    const next = !aiMutedLocal;
    setAiMutedLocal(next);
    setAiStatus(next ? "muted" : "listening");
    sendData({ action: next ? "mute" : "unmute" }, "amecaju-cmd");
  }, [participants, aiMutedLocal, roomName, sendData]);

  const applySettings = useCallback(async () => {
    await fetch("/api/room-meta", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        room: roomName,
        settings,
      }),
    }).catch(() => {});
  }, [roomName, settings]);

  const copyMemo = useCallback(async () => {
    const text = transcripts
      .map((t) => `[${t.isAI ? "AI" : t.speaker}] ${t.text}`)
      .join("\n");
    await navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }, [transcripts]);

  // ----- derived -----
  const aiParticipant = participants.find(isAiParticipant);
  const humans = [
    ...(localParticipant ? [localParticipant] : []),
    ...participants.filter((p) => !isAiParticipant(p)),
  ].slice(0, 3);
  const effectiveAiStatus: AiStatus = aiMutedLocal
    ? "muted"
    : aiParticipant
      ? aiStatus
      : "waiting";

  return (
    <div className="flex min-h-dvh w-screen flex-col overflow-y-auto bg-background text-foreground md:h-screen md:flex-row md:overflow-hidden">
      {/* リモート音声の再生先（非表示） */}
      <div ref={audioRef} className="hidden" />
      {/* ===== 左 60% ===== */}
      <div className="flex w-full flex-col border-b border-panel-border md:h-full md:w-[60%] md:flex-none md:border-b-0 md:border-r">
        {/* 上部: 参加/退出 */}
        <div className="flex flex-wrap items-center gap-3 border-b border-panel-border p-4">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="あなたの名前"
            className="w-40 rounded-md border border-panel-border bg-panel px-3 py-2 text-sm outline-none focus:border-accent"
          />
          <input
            value={roomName}
            onChange={(e) => setRoomName(e.target.value)}
            placeholder="ルーム名（任意）"
            className="w-40 rounded-md border border-panel-border bg-panel px-3 py-2 text-sm outline-none focus:border-accent"
          />
          {joined ? (
            <button
              onClick={leave}
              className="rounded-md bg-red-500/90 px-4 py-2 text-sm font-medium text-white hover:bg-red-500"
            >
              退出する
            </button>
          ) : (
            <button
              onClick={join}
              disabled={connecting}
              className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-black hover:opacity-90 disabled:opacity-50"
            >
              {connecting ? "接続中…" : "通話に入る"}
            </button>
          )}
          {error && <span className="text-xs text-red-400">{error}</span>}
        </div>

        {/* 中央上部: AIステータスカード */}
        <div className="flex items-start justify-center px-4 pt-8 md:flex-1 md:pt-10">
          <div
            className={`flex h-36 w-64 flex-col items-center justify-center gap-2 rounded-lg border-2 border-panel-border bg-panel transition-all ${
              effectiveAiStatus === "speaking" ? "ai-speaking" : ""
            }`}
          >
            <div
              className={`font-mono text-4xl ${
                effectiveAiStatus === "speaking" ? "text-accent" : "text-zinc-300"
              }`}
            >
              {faceFor(effectiveAiStatus, faceTick)}
            </div>
            <div className="text-sm font-semibold tracking-wide">
              AmeCaju AI
            </div>
            <div className="text-xs uppercase tracking-widest text-zinc-400">
              {effectiveAiStatus === "waiting" && "Standby"}
              {effectiveAiStatus === "listening" && "Listening"}
              {effectiveAiStatus === "speaking" && "Speaking"}
              {effectiveAiStatus === "muted" && "Muted"}
            </div>
          </div>
        </div>

        {/* 中央下部: 人間メンバー */}
        <div className="flex items-center justify-center gap-8 px-4 py-8 md:pb-6 md:pt-0">
          {humans.map((p) => {
            const speaking = speakingIds.has(p.sid);
            const isLocal = p === localParticipant;
            return (
              <div key={p.sid} className="flex flex-col items-center gap-2">
                <div
                  className={`flex h-20 w-20 items-center justify-center rounded-full border-2 border-panel-border bg-panel text-2xl transition-all ${
                    speaking ? "speaking" : ""
                  }`}
                >
                  {(p.name || "?").slice(0, 1).toUpperCase()}
                </div>
                <div className="max-w-24 truncate text-xs text-zinc-400">
                  {p.name}
                  {isLocal ? "（あなた）" : ""}
                </div>
              </div>
            );
          })}
          {humans.length === 0 && (
            <div className="text-sm text-zinc-500">
              「通話に入る」で参加できます
            </div>
          )}
        </div>

        {/* 最下部: コントロール */}
        <div className="flex items-center justify-center gap-6 border-t border-panel-border py-4">
          <button
            onClick={toggleMic}
            title={micEnabled ? "ミュート" : "ミュート解除"}
            className={`flex h-12 w-12 items-center justify-center rounded-full border-2 transition-all ${
              micEnabled
                ? "border-panel-border bg-panel hover:border-accent"
                : "border-red-500 bg-red-500/20"
            }`}
          >
            {micEnabled ? (
              <MicIcon />
            ) : (
              <MicOffIcon />
            )}
          </button>
          <button
            onClick={toggleAi}
            title={aiMutedLocal ? "AIを呼び戻す" : "AIをミュート"}
            className={`flex h-12 w-12 items-center justify-center rounded-full border-2 font-mono text-sm transition-all ${
              aiMutedLocal
                ? "border-panel-border bg-panel opacity-50"
                : "border-accent/60 bg-accent/10 hover:bg-accent/20"
            }`}
          >
            AI
          </button>
        </div>
      </div>

      {/* ===== 右 40% ===== */}
      <div className="flex w-full flex-col md:h-full md:w-[40%] md:flex-none">
        {/* 上部: AI設定 */}
        <div className="border-b border-panel-border p-4 max-md:order-2">
          <h2 className="mb-3 text-xs font-semibold uppercase tracking-widest text-zinc-400">
            AI Settings
          </h2>
          <div className="flex flex-col gap-3">
            <label className="flex flex-col gap-1 text-xs text-zinc-400">
              キャラクター / 口調
              <select
                value={settings.persona}
                onChange={(e) =>
                  setSettings((s) => ({ ...s, persona: e.target.value as Persona }))
                }
                className="rounded-md border border-panel-border bg-panel px-2 py-1.5 text-sm text-foreground"
              >
                {(Object.keys(PERSONA_LABELS) as Persona[]).map((p) => (
                  <option key={p} value={p}>
                    {PERSONA_LABELS[p]}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-xs text-zinc-400">
              システムプロンプト（自由記述）
              <textarea
                value={settings.customPrompt}
                onChange={(e) =>
                  setSettings((s) => ({ ...s, customPrompt: e.target.value }))
                }
                rows={3}
                placeholder="例: 関西弁で、たまにツッコミを入れてください"
                className="resize-none rounded-md border border-panel-border bg-panel px-2 py-1.5 text-sm outline-none focus:border-accent"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-zinc-400">
              割り込み頻度：{settings.chattiness < 34 ? "控えめ" : settings.chattiness < 67 ? "ふつう" : "積極的"}
              <input
                type="range"
                min={0}
                max={100}
                value={settings.chattiness}
                onChange={(e) =>
                  setSettings((s) => ({ ...s, chattiness: Number(e.target.value) }))
                }
                className="accent-emerald-400"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-zinc-400">
              AIの声（Voice）
              <select
                value={settings.voice}
                onChange={(e) =>
                  setSettings((s) => ({ ...s, voice: e.target.value }))
                }
                className="rounded-md border border-panel-border bg-panel px-2 py-1.5 text-sm text-foreground"
              >
                {VOICES.map((v) => (
                  <option key={v} value={v}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
            <button
              onClick={applySettings}
              className="mt-1 self-start rounded-md border border-panel-border bg-panel px-3 py-1.5 text-xs text-zinc-300 hover:border-accent hover:text-accent"
            >
              設定を適用
            </button>
          </div>
        </div>

        {/* 下部: 文字起こしログ */}
        <div className="flex h-80 flex-col max-md:order-1 md:h-auto md:flex-1">
          <div className="flex items-center justify-between border-b border-panel-border px-4 py-2">
            <h2 className="text-xs font-semibold uppercase tracking-widest text-zinc-400">
              AI memo
            </h2>
            <button
              onClick={copyMemo}
              className="rounded-md border border-panel-border bg-panel px-2 py-1 text-xs text-zinc-300 hover:border-accent hover:text-accent"
            >
              {copied ? "コピーしました" : "メモをコピー"}
            </button>
          </div>
          <div ref={logRef} className="flex-1 overflow-y-auto p-4">
            {transcripts.length === 0 ? (
              <p className="text-sm text-zinc-500">
                通話を開始すると、ここにリアルタイム文字起こしが表示されます。
              </p>
            ) : (
              <ul className="flex flex-col gap-2">
                {transcripts.map((t) => (
                  <li key={t.id} className="text-sm leading-relaxed">
                    <span
                      className={`mr-2 font-mono text-xs ${
                        t.isAI ? "text-accent" : "text-sky-400"
                      }`}
                    >
                      {t.isAI ? "AI" : t.speaker}
                    </span>
                    <span className={t.final ? "text-zinc-200" : "text-zinc-500"}>
                      {t.text}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

// ---------- icons ----------

function MicIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M12 2a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
      <path d="M19 10v1a7 7 0 0 1-14 0v-1" />
      <line x1="12" y1="18" x2="12" y2="22" />
    </svg>
  );
}

function MicOffIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
      <line x1="2" y1="2" x2="22" y2="22" />
      <path d="M18.89 13.23A7 7 0 0 0 19 11v-1" />
      <path d="M5 10v1a7 7 0 0 0 12 5.23" />
      <path d="M12 18v4" />
      <path d="M8 22h8" />
      <path d="M12 2a3 3 0 0 0-3 3v1" />
    </svg>
  );
}
