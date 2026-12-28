import { useEffect, useRef } from "react";

// Draw once per size change. The center stays clear for the heading and input.
export default function Wave() {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current!;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    function draw(context: CanvasRenderingContext2D) {
      const w = canvas.clientWidth,
        h = canvas.clientHeight;
      const dpr = Math.min(2, window.devicePixelRatio);
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      context.scale(dpr, dpr);
      const gradient = context.createLinearGradient(0, 0, w, 0);
      gradient.addColorStop(0, "#63ecff");
      gradient.addColorStop(0.52, "#249eff");
      gradient.addColorStop(1, "#968aff");
      context.fillStyle = gradient;
      context.globalCompositeOperation = "lighter";
      for (let row = 0; row < 68; row++) {
        const t = row / 67;
        for (let x = 0; x < w; x += 4.4) {
          const u = x / w;
          const edge = Math.abs(u - 0.5) * 2;
          const y =
            h *
            (0.58 +
              0.21 * Math.cos(u * 7.5 - 3.15 + t * 1.25) +
              0.13 * Math.sin(14 * u + t * 3) +
              0.32 * (t - 0.5) +
              0.055 * Math.cos(24 * u - 5 * t));
          const a =
            (0.35 + 0.65 * Math.sin(t * Math.PI)) * (0.06 + 0.68 * edge ** 2);
          context.globalAlpha = a;
          context.beginPath();
          context.arc(x, y, 0.55 + 0.52 * t, 0, Math.PI * 2);
          context.fill();
        }
      }
    }
    const observer = new ResizeObserver(() => draw(ctx));
    observer.observe(canvas);
    return () => observer.disconnect();
  }, []);
  return <canvas className="wave" ref={ref} aria-hidden="true" />;
}
