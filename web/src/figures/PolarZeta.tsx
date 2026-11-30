import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { SummaryFigures } from "../api";
import palette from "../palette.json";
import { COLORS, hexAlpha } from "../theme";

/**
 * ζ in polar form: the trace of ζ(σ + it) for 0 ≤ t ≤ 60 in the complex plane (radius |ζ|, angle arg ζ), on a
 * polar grid. On the critical line the trace runs through the centre at every zero; for σ > 1/2 it never does in
 * this window. The same for L(1/2 + it, χ₄). The data is precomputed at $0 by mpmath (`make figures`).
 * Lines are cased in white and mixed toward ink; nothing is additive.
 */

interface Props {
  data: SummaryFigures["polar"];
  compact: boolean;
}

const R_VIEW = 3.6; // |ζ| at the edge of the plot
const PLAY_SECONDS = 14;

function size(compact: boolean): number {
  return compact ? Math.max(240, Math.min(300, window.innerWidth - 84)) : 360;
}

export default function PolarZeta({ data, compact }: Props) {
  const [which, setWhich] = useState<"zeta" | "chi4">("zeta");
  const [si, setSi] = useState(0);
  const [t, setT] = useState(data.t_max);
  const [playing, setPlaying] = useState(false);
  const canvas = useRef<HTMLCanvasElement>(null);
  const raf = useRef<number | null>(null);

  const trace = useMemo(() => {
    if (which === "chi4") return { sigma: 0.5, step: data.chi4.t_step, re: data.chi4.re, im: data.chi4.im, tMax: data.chi4.t_max,
      zeros: data.chi4.zeros, minAbs: null as number | null, minAt: null as number | null };
    const tr = data.traces[si];
    return { sigma: tr.sigma, step: tr.t_step, re: tr.re, im: tr.im, tMax: data.t_max, zeros: tr.sigma === 0.5 ? data.zeros : [],
      minAbs: tr.min_abs, minAt: tr.min_at_t };
  }, [data, which, si]);

  const tNow = Math.min(t, trace.tMax);
  const n = Math.min(trace.re.length - 1, Math.max(0, Math.round(tNow / trace.step)));
  const passed = trace.zeros.filter((z) => z <= tNow + 1e-9);

  const draw = useCallback(() => {
    const c = canvas.current;
    if (!c) return;
    const px = size(compact);
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    c.width = px * dpr;
    c.height = px * dpr;
    const g = c.getContext("2d");
    if (!g) return;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.globalCompositeOperation = "source-over";
    g.fillStyle = COLORS.raised;
    g.fillRect(0, 0, px, px);
    const cx = px / 2;
    const cy = px / 2;
    const k = (px / 2 - 18) / R_VIEW;
    // polar grid: rings at |w| = 1, 2, 3 and spokes every 30 degrees
    g.lineWidth = 1;
    for (let r = 1; r <= 3; r++) {
      g.strokeStyle = COLORS.line;
      g.beginPath();
      g.arc(cx, cy, r * k, 0, Math.PI * 2);
      g.stroke();
      g.fillStyle = COLORS.ink3;
      g.font = "11px system-ui, sans-serif";
      g.fillText(`${r}`, cx + r * k + 3, cy - 3);
    }
    for (let a = 0; a < 12; a++) {
      const th = (a * Math.PI) / 6;
      g.strokeStyle = a % 3 === 0 ? COLORS.lineStrong : COLORS.line;
      g.beginPath();
      g.moveTo(cx, cy);
      g.lineTo(cx + Math.cos(th) * R_VIEW * k, cy - Math.sin(th) * R_VIEW * k);
      g.stroke();
    }
    g.fillStyle = COLORS.ink3;
    g.fillText("Re", px - 22, cy - 6);
    g.fillText("Im", cx + 6, 14);
    // the trace, clipped to the view
    g.save();
    g.beginPath();
    g.arc(cx, cy, R_VIEW * k, 0, Math.PI * 2);
    g.clip();
    const onLine = trace.sigma === 0.5;
    const core = onLine ? palette.criticalLine.core : COLORS.ink2;
    const casing = onLine ? palette.criticalLine.casing : COLORS.raised;
    const path = () => {
      g.beginPath();
      for (let i = 0; i <= n; i++) {
        const X = cx + trace.re[i] * k;
        const Y = cy - trace.im[i] * k;
        if (i === 0) g.moveTo(X, Y);
        else g.lineTo(X, Y);
      }
    };
    g.lineJoin = "round";
    g.lineCap = "round";
    g.strokeStyle = COLORS.raised;
    g.lineWidth = 5;
    path();
    g.stroke();
    g.strokeStyle = casing;
    g.lineWidth = onLine ? 3.2 : 2.4;
    path();
    g.stroke();
    g.strokeStyle = core;
    g.lineWidth = onLine ? 1.6 : 1.4;
    path();
    g.stroke();
    g.restore();
    // the centre: an emerald ring once the trace has passed through it
    g.beginPath();
    g.arc(cx, cy, 6, 0, Math.PI * 2);
    g.fillStyle = COLORS.raised;
    g.fill();
    g.lineWidth = 2.5;
    g.strokeStyle = passed.length ? palette.zero.ring : COLORS.lineStrong;
    g.stroke();
    if (passed.length) {
      g.beginPath();
      g.arc(cx, cy, 2.4, 0, Math.PI * 2);
      g.fillStyle = palette.zero.centre;
      g.fill();
    }
    // the moving point and its radius (the polar coordinates of ζ at this t)
    const X = cx + trace.re[n] * k;
    const Y = cy - trace.im[n] * k;
    g.setLineDash([3, 3]);
    g.strokeStyle = hexAlpha(COLORS.ink, 0.45);
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(cx, cy);
    g.lineTo(X, Y);
    g.stroke();
    g.setLineDash([]);
    g.beginPath();
    g.arc(X, Y, 4.5, 0, Math.PI * 2);
    g.fillStyle = COLORS.ink;
    g.fill();
    g.lineWidth = 2;
    g.strokeStyle = COLORS.raised;
    g.stroke();
  }, [compact, trace, n, passed.length]);

  useEffect(draw, [draw]);

  useEffect(() => {
    if (!playing) return;
    const start = performance.now();
    const from = tNow >= trace.tMax - 0.05 ? 0 : tNow;
    const tick = (now: number) => {
      const next = from + ((now - start) / 1000) * (trace.tMax / PLAY_SECONDS);
      if (next >= trace.tMax) {
        setT(trace.tMax);
        setPlaying(false);
        return;
      }
      setT(next);
      raf.current = requestAnimationFrame(tick);
    };
    raf.current = requestAnimationFrame(tick);
    return () => {
      if (raf.current != null) cancelAnimationFrame(raf.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing, which, si]);

  const re = trace.re[n];
  const im = trace.im[n];
  const mod = Math.hypot(re, im);
  const arg = (Math.atan2(im, re) * 180) / Math.PI;
  const fn = which === "zeta" ? "ζ" : "L";
  const s = which === "zeta" ? `${trace.sigma.toFixed(2)} + ${tNow.toFixed(2)}i` : `0.50 + ${tNow.toFixed(2)}i`;
  return (
    <figure className="fig fig-polar" data-testid="fig-polar" data-sigma={trace.sigma} data-t={tNow.toFixed(2)}
      data-zeros-passed={passed.length}>
      <figcaption className="fig-title">
        {which === "zeta" ? "ζ(σ + it) in polar form" : "L(½ + it, χ₄) in polar form"}
      </figcaption>
      <div className="fig-row">
        <canvas ref={canvas} style={{ width: size(compact), height: size(compact) }} role="img"
          aria-label={`${fn}(${s}) traced in the complex plane up to t = ${tNow.toFixed(1)}; ${passed.length} zeros passed`} />
        <div className="fig-side">
          <div className="seg" role="group" aria-label="Which function">
            <button type="button" className={which === "zeta" ? "on" : ""} onClick={() => { setWhich("zeta"); setPlaying(false); }}
              data-testid="polar-zeta">ζ(s)</button>
            <button type="button" className={which === "chi4" ? "on" : ""} onClick={() => { setWhich("chi4"); setPlaying(false); }}
              data-testid="polar-chi4">L(s, χ₄)</button>
          </div>
          {which === "zeta" && (
            <label className="fig-slider">
              <span>σ = {trace.sigma.toFixed(2)}{trace.sigma === 0.5 ? " (the critical line)" : ""}</span>
              <input type="range" min={0} max={data.traces.length - 1} step={1} value={si} data-testid="polar-sigma"
                onChange={(e) => setSi(Number(e.target.value))} aria-label="Real part σ" />
            </label>
          )}
          <label className="fig-slider">
            <span>t = {tNow.toFixed(2)}</span>
            <input type="range" min={0} max={trace.tMax} step={trace.step} value={tNow} data-testid="polar-t"
              onChange={(e) => { setPlaying(false); setT(Number(e.target.value)); }} aria-label="Height t" />
          </label>
          <button type="button" className="chip" data-testid="polar-play" onClick={() => setPlaying((p) => !p)}>
            {playing ? "Pause" : "▶ Trace it"}
          </button>
          <dl className="fig-read">
            <dt>|{fn}|</dt>
            <dd>{mod.toFixed(4)}</dd>
            <dt>arg {fn}</dt>
            <dd>{arg.toFixed(1)}°</dd>
            {trace.sigma === 0.5 ? (
              <>
                <dt>zeros passed</dt>
                <dd data-testid="polar-passed">{passed.length}{passed.length ? ` (last at t = ${passed[passed.length - 1].toFixed(4)})` : ""}</dd>
              </>
            ) : (
              <>
                <dt>closest to 0</dt>
                <dd data-testid="polar-closest">|ζ| = {trace.minAbs?.toFixed(4)} at t ≈ {trace.minAt?.toFixed(2)}: never 0</dd>
              </>
            )}
          </dl>
        </div>
      </div>
      <p className="fig-note">
        On the critical line the trace runs through the centre at every zero (emerald ring); to its right it misses
        the centre: the shape of the statement the proof turns on, L(s, χ) ≠ 0 for Re(s) &gt; ½. Computed with mpmath
        for 0 ≤ t ≤ {trace.tMax}: an illustration, not part of the proof.
      </p>
    </figure>
  );
}
