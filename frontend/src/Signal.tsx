import { useEffect, useRef } from "react";

const count = 118;
const outline = (t: number) => {
  const pulse = (center: number, width: number, height: number) =>
    height * Math.exp(-(((t - center) / width) ** 2));
  return (
    0.045 +
    pulse(0.14, 0.041, 0.58) +
    pulse(0.205, 0.032, 0.42) +
    pulse(0.3, 0.042, 0.28) +
    pulse(0.4, 0.042, 0.91) +
    pulse(0.47, 0.034, 0.48) +
    pulse(0.55, 0.031, 0.25) +
    pulse(0.655, 0.055, 0.84) +
    pulse(0.74, 0.045, 0.48) +
    pulse(0.82, 0.029, 0.37) +
    pulse(0.89, 0.021, 0.16)
  );
};
const jitter = (i: number) =>
  0.33 + 0.67 * Math.abs(Math.sin(i * 1.71 + 0.6) * Math.cos(i * 0.41));
const reference = Array.from(
  { length: count },
  (_, i) => outline(i / (count - 1)) * jitter(i),
);

export function Signal({
  level,
  live,
  simulation,
}: {
  level: number;
  live: boolean;
  simulation: boolean;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const volume = useRef(0);
  useEffect(() => {
    volume.current = level;
  }, [level]);
  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    const history = Array.from({ length: count }, () => 0);
    let frame = 0;
    let start = 0;
    const reduced = window.matchMedia(
      "(prefers-reduced-motion: reduce)",
    ).matches;
    function draw(now: number) {
      if (!el || !ctx) return;
      if (now - start > 40 || !start) {
        start = now;
        const width = el.clientWidth,
          height = el.clientHeight;
        const ratio = Math.min(window.devicePixelRatio || 1, 2);
        if (
          el.width !== Math.round(width * ratio) ||
          el.height !== Math.round(height * ratio)
        ) {
          el.width = Math.round(width * ratio);
          el.height = Math.round(height * ratio);
        }
        ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
        ctx.clearRect(0, 0, width, height);
        if (live) {
          history.shift();
          history.push(
            Math.min(1, Math.sqrt(Math.max(0, volume.current)) * 1.35),
          );
        }
        const middle = height / 2,
          gap = width / count;
        ctx.lineWidth = 1;
        ctx.strokeStyle = "rgba(159,200,193,.10)";
        ctx.beginPath();
        for (let x = 0; x < width; x += width / 10) {
          ctx.moveTo(x, 0.5);
          ctx.lineTo(x, height);
        }
        for (let y = 0; y < height; y += height / 4) {
          ctx.moveTo(0, y + 0.5);
          ctx.lineTo(width, y + 0.5);
        }
        ctx.stroke();
        const glow = ctx.createLinearGradient(0, 0, width, 0);
        glow.addColorStop(0, "#60887e");
        glow.addColorStop(0.2, "#a7dba1");
        glow.addColorStop(0.43, "#d9fd89");
        glow.addColorStop(0.62, "#b9f3a1");
        glow.addColorStop(1, "#648f86");
        ctx.strokeStyle = glow;
        ctx.lineWidth = Math.max(1.4, Math.min(3, gap * 0.58));
        ctx.lineCap = "round";
        ctx.beginPath();
        for (let i = 0; i < count; i++) {
          const animate =
            simulation && !reduced
              ? 0.71 + 0.29 * Math.sin(now * 0.003 + i * 0.12)
              : 1;
          const signal = live ? history[i] : reference[i] * animate;
          const half = Math.max(1, signal * (middle - 3));
          ctx.moveTo((i + 0.5) * gap, middle - half);
          ctx.lineTo((i + 0.5) * gap, middle + half);
        }
        ctx.stroke();
      }
      if (live || (simulation && !reduced)) frame = requestAnimationFrame(draw);
    }
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      draw(performance.now() + 50);
    });
    observer.observe(el);
    draw(performance.now());
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [live, simulation]);
  return (
    <canvas
      ref={canvas}
      className="signal"
      aria-label={
        live
          ? "Microphone amplitude"
          : simulation
            ? "Simulated voice waveform"
            : "Standby waveform preview"
      }
      role="img"
    />
  );
}
