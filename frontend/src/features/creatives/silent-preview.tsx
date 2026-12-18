'use client';
import { useRef, useState } from 'react';

export type HookStyle = {
  x?: number;
  scale?: number;
  size: number;
  theme: string;
  align: 'left' | 'center' | 'right';
};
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
  move: (x: number, y: number, scale: number) => void;
  track?: string;
}) {
  const drag = useRef<{
    id: number;
    px: number;
    py: number;
    x: number;
    y: number;
    w: number;
    h: number;
    scale: number;
    dx: number;
    dy: number;
  } | null>(null);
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
  const scale = look.scale ?? 1;
  const x = look.x ?? 0.5;
  // Keep the scaled box inside the video even when a new hook wraps differently.
  function bounds(center: number, extent: number) {
    return (
      'clamp(calc(' +
      scale * 50 +
      '% - ' +
      center * extent +
      'cqw), 0px, calc(' +
      (1 - center) * extent +
      'cqw - ' +
      scale * 50 +
      '%))'
    );
  }
  function place(cx: number, cy: number, w: number, h: number, factor: number) {
    const clamp = (n: number, half: number) => Math.max(half, Math.min(1 - half, n));
    move(clamp(cx, w / 2), clamp(cy, h / 2), factor);
  }
  function box(el: HTMLElement) {
    const frame = el.parentElement!.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    return {
      x: (r.left + r.width / 2 - frame.left) / frame.width,
      y: (r.top + r.height / 2 - frame.top) / frame.height,
      w: r.width / frame.width,
      h: r.height / frame.height,
    };
  }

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
              left: x * 100 + '%',
              transform: 'translate(-50%, -50%) scale(' + scale + ')',
              padding: '1.111cqw 2.037cqw',
              borderRadius: '2.037cqw',
              maxWidth: Math.min(79.63, 100 / scale) + '%',
              translate: index ? undefined : bounds(x, 100) + ' ' + bounds(active.y, 1600 / 9),
              boxSizing: 'border-box',
              userSelect: 'none',
              pointerEvents: index ? 'none' : 'auto',
              touchAction: 'none',
              cursor: 'move',
              fontSize: look.size / 10.8 + 'cqw',
              textAlign: look.align,
              lineHeight: 1.16,
              whiteSpace: 'pre-wrap',
              background: look.theme === 'black' ? '#131318' : look.theme === 'yellow' ? '#FFE66B' : 'white',
              color: look.theme === 'black' ? 'white' : '#101010',
            }}
            className={index ? '' : 'ugc-hook'}
            tabIndex={index ? undefined : 0}
            aria-label={
              index
                ? undefined
                : 'Opening text. Drag to move, or use arrow keys. Use plus and minus to resize.'
            }
            onKeyDown={(e) => {
              if (index) return;
              const r = box(e.currentTarget);
              const dx = Number(e.key === 'ArrowRight') - Number(e.key === 'ArrowLeft');
              const dy = Number(e.key === 'ArrowDown') - Number(e.key === 'ArrowUp');
              const zoom = e.key === '+' || e.key === '=' ? 1.05 : e.key === '-' ? 0.95 : 1;
              if (!dx && !dy && zoom === 1) return;
              e.preventDefault();
              const ratio = Math.max(0.45 / scale, Math.min(zoom, 2 / scale, 1 / r.w, 1 / r.h));
              place(r.x + dx * 0.01, r.y + dy * 0.01, r.w * ratio, r.h * ratio, scale * ratio);
            }}
            onPointerDown={(e) => {
              if (index || e.button !== 0 || drag.current) return;
              const edge = (e.target as HTMLElement).dataset.edge ?? '';
              const dx = Number(edge.includes('e')) - Number(edge.includes('w'));
              const dy = Number(edge.includes('s')) - Number(edge.includes('n'));
              if (playing) stop();
              e.currentTarget.setPointerCapture(e.pointerId);
              drag.current = {
                id: e.pointerId,
                px: e.clientX,
                py: e.clientY,
                ...box(e.currentTarget),
                scale,
                dx,
                dy,
              };
            }}
            onLostPointerCapture={() => {
              drag.current = null;
            }}
            onPointerMove={(e) => {
              const d = drag.current;
              if (!d || d.id !== e.pointerId) return;
              const frame = e.currentTarget.parentElement!.getBoundingClientRect();
              const mx = (e.clientX - d.px) / frame.width,
                my = (e.clientY - d.py) / frame.height;
              if (!d.dx && !d.dy) return place(d.x + mx, d.y + my, d.w, d.h, d.scale);
              // Scale around the opposite edge, keeping the original text proportions.
              const rx = (d.dx * mx) / d.w,
                ry = (d.dy * my) / d.h;
              const delta = Math.abs(rx) > Math.abs(ry) ? rx : ry;
              const limit = (c: number, length: number, dir: number) =>
                dir ? (dir > 0 ? 1 - c : c) / length + 0.5 : 1 / length;
              const ratio = Math.max(
                0.45 / d.scale,
                Math.min(1 + delta, 2 / d.scale, limit(d.x, d.w, d.dx), limit(d.y, d.h, d.dy)),
              );
              place(
                d.x + (d.dx * d.w * (ratio - 1)) / 2,
                d.y + (d.dy * d.h * (ratio - 1)) / 2,
                d.w * ratio,
                d.h * ratio,
                d.scale * ratio,
              );
            }}
          >
            {active.text}
            {!index &&
              ['n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw'].map((edge) => (
                <span
                  key={edge}
                  aria-hidden="true"
                  data-edge={edge}
                  style={{
                    position: 'absolute',
                    cursor: edge + '-resize',
                    left: edge.includes('w') ? '0%' : edge.includes('e') ? '100%' : '50%',
                    top: edge.includes('n') ? '0%' : edge.includes('s') ? '100%' : '50%',
                    width: edge === 'n' || edge === 's' ? 'calc(100% - 14px)' : '14px',
                    height: edge === 'e' || edge === 'w' ? 'calc(100% - 14px)' : '14px',
                    transform: 'translate(-50%,-50%)',
                  }}
                />
              ))}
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
      <small>Drag the hook to move it. Drag any edge or corner to resize.</small>
    </div>
  );
}
