import { useEffect, useRef } from "react";
export function Signal({ level, live }: { level: number; live: boolean }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const samples = useRef<number[]>(Array(76).fill(0));
  const paint = useRef<(() => void) | null>(null);
  useEffect(() => {
    const el = canvas.current,
      ctx = el?.getContext("2d");
    if (!el || !ctx) return;
    const draw = () => {
      const w = el.clientWidth,
        h = el.clientHeight,
        scale = Math.min(2, window.devicePixelRatio || 1);
      if (!w || !h) return;
      if (el.width !== Math.round(w * scale)) el.width = Math.round(w * scale);
      if (el.height !== Math.round(h * scale))
        el.height = Math.round(h * scale);
      ctx.setTransform(scale, 0, 0, scale, 0, 0);
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = live ? "#cdf68b" : "#729384";
      ctx.lineWidth = 2.4;
      ctx.lineCap = "round";
      ctx.beginPath();
      samples.current.forEach((amplitude, index) => {
        const x = ((index + 0.5) * w) / samples.current.length,
          half = Math.max(1, amplitude * (h / 2 - 2));
        ctx.moveTo(x, h / 2 - half);
        ctx.lineTo(x, h / 2 + half);
      });
      ctx.stroke();
    };
    paint.current = draw;
    const observer = new ResizeObserver(draw);
    observer.observe(el);
    return () => {
      paint.current = null;
      observer.disconnect();
    };
  }, [live]);
  useEffect(() => {
    if (live) {
      samples.current.shift();
      samples.current.push(Math.min(1, Math.sqrt(Math.max(0, level))));
    } else samples.current.fill(0);
    paint.current?.();
  }, [level, live]);
  return (
    <canvas
      className="signal"
      ref={canvas}
      role="img"
      aria-label={live ? "Microphone input level" : "Microphone inactive"}
    />
  );
}
