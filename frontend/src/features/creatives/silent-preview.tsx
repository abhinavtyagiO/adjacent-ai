'use client';
import { useRef, useState } from 'react';

export type HookStyle = { size: number; theme: string; align: 'left' | 'center' | 'right' };
export const standard: HookStyle = { size: 61, theme: 'white', align: 'center' };
export function readSeconds(line: string) {
  return Math.ceil(Math.max(1.4, Array.from(line.trim()).length / 21, line.trim().split(/\s+/).length / 3.2));
}
type Scene = { url: string; start: number; length: number; text: string; y: number };
export function SilentPreview({
  scenes,
  style,
  move,
  track,
}: {
  scenes: Scene[];
  style: HookStyle;
  move: (v: number) => void;
  track?: string;
}) {
  const videos = useRef<(HTMLVideoElement | null)[]>([]);
  const audio = useRef<HTMLAudioElement>(null);
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [failed, fail] = useState(false);
  const active = scenes[index];
  const total = scenes.reduce((a, b) => a + b.length, 0);
  function stop() {
    videos.current.forEach((v) => v?.pause());
    audio.current?.pause();
    setPlaying(false);
  }
  function go(t: number, run: boolean) {
    stop();
    const next = scenes.length > 1 && t >= scenes[0].length ? 1 : 0;
    const v = videos.current[next];
    if (!v) return;
    setIndex(next);
    setTime(t);
    v.currentTime = scenes[next].start + t - (next ? scenes[0].length : 0);
    if (run) {
      setPlaying(true);
      void v.play().catch((e) => {
        if (e.name !== 'AbortError') {
          stop();
          fail(true);
        }
      });
      if (audio.current) {
        audio.current.currentTime = t;
        void audio.current.play().catch(() => {});
      }
    }
  }
  function advance() {
    if (index + 1 < scenes.length) go(scenes[0].length, true);
    else {
      stop();
      setTime(total);
    }
  }
  const look = index ? standard : style;
  return (
    <div className="ugc-fields">
      <div className="ugc-preview" style={{ containerType: 'inline-size' }}>
        {scenes.map((scene, i) => (
          <video
            key={i}
            ref={(el) => {
              videos.current[i] = el;
            }}
            muted
            playsInline
            preload="auto"
            style={{ display: i === index ? 'block' : 'none', objectFit: 'cover' }}
            aria-label={i ? 'Recording preview' : 'Activity preview'}
            src={scene.url}
            onLoadedMetadata={(e) => {
              e.currentTarget.currentTime = scene.start;
            }}
            onError={() => fail(true)}
            onEnded={() => {
              if (index === i && playing) advance();
            }}
            onTimeUpdate={(e) => {
              const v = e.currentTarget;
              if (i !== index || v.paused || !playing) return;
              const elapsed = v.currentTime - scene.start;
              if (elapsed >= scene.length) advance();
              else setTime(Math.max(0, elapsed) + (i ? scenes[0].length : 0));
            }}
          />
        ))}
        {track && <audio ref={audio} src={track} />}
        {active.text && (
          <strong
            style={{
              top: active.y * 100 + '%',
              pointerEvents: index ? 'none' : 'auto',
              touchAction: 'none',
              cursor: 'ns-resize',
              fontSize: look.size / 10.8 + 'cqw',
              textAlign: look.align,
              lineHeight: 1.16,
              whiteSpace: 'pre-wrap',
              background: look.theme === 'black' ? '#131318' : look.theme === 'yellow' ? '#FFE66B' : 'white',
              color: look.theme === 'black' ? 'white' : '#101010',
            }}
            onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
            onPointerMove={(e) => {
              if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
              const rect = e.currentTarget.parentElement!.getBoundingClientRect();
              move(Math.min(0.75, Math.max(0.15, (e.clientY - rect.top) / rect.height)));
            }}
          >
            {active.text}
          </strong>
        )}
      </div>
      <div className="workflow-actions">
        <button className="text-link" onClick={() => (playing ? stop() : go(time >= total ? 0 : time, true))}>
          {playing ? 'Pause' : 'Play full preview'}
        </button>
        <small>
          {time.toFixed(1)} / {total}s · {index ? 'Demo' : 'Reaction'}
        </small>
      </div>
      <input
        type="range"
        aria-label="Preview timeline"
        min={0}
        max={total}
        step=".01"
        value={time}
        onChange={(e) => go(+e.target.value, false)}
      />
      <div style={{ display: 'flex', gap: 4 }}>
        {scenes.map((s, i) => (
          <button
            className="ugc-scene"
            style={{ flex: s.length }}
            key={i}
            onClick={() => go(i ? scenes[0].length : 0, false)}
          >
            {i ? 'Demo' : 'Reaction'} · {s.length}s
          </button>
        ))}
      </div>
      {failed && <p role="alert">Preview unavailable. Refresh to retry.</p>}
      <small>Drag the hook vertically to keep the face clear. Preview timing is approximate.</small>
    </div>
  );
}
