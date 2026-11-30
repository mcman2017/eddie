import { useCallback, useEffect, useRef, useState } from "react";
import type { SummaryFigures } from "../api";
import palette from "../palette.json";
import { COLORS, hexAlpha } from "../theme";

/**
 * The √x ceiling, two panels over 10 ≤ x ≤ 10⁷ (precomputed at $0: a sieve and mpmath's zeros).
 *
 * Left: the Lean's smoothed prime sum Gz (`Formalism.Gz`) as (Gz(x) − log 2π)/√x, against ±(2 + γ − log 4π), the
 * envelope if every zero is on the critical line, and the explicit formula with the first N zeros.
 * Right, log-log: how fast things grow. The same sum grows like √x; the ceiling the Lean proves has the shape
 * x^(1/2 + δ) (δ = (eD + eL + 7)ε, any small δ: the constants and windows are as in the Lean, not drawn to scale);
 * and the chain has about √x theta lifts (√(xδ₁) ≤ m ≤ 2√(xδ₁), drawn with ε → 0).
 */

interface Props {
  data: SummaryFigures["ceiling"];
  compact: boolean;
}

const ZEROS = ["0", "1", "3", "10", "30", "100"];
const LOG_X: [number, number] = [1, 7];

function dims(compact: boolean): [number, number] {
  // on a phone the figure sits inside the summary's padding, the main line's card and its own: about 84 px in all
  return compact ? [Math.max(240, Math.min(320, window.innerWidth - 84)), 200] : [380, 240];
}

function setup(c: HTMLCanvasElement | null, w: number, h: number): CanvasRenderingContext2D | null {
  if (!c) return null;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  c.width = w * dpr;
  c.height = h * dpr;
  const g = c.getContext("2d");
  if (!g) return null;
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.globalCompositeOperation = "source-over";
  g.fillStyle = COLORS.raised;
  g.fillRect(0, 0, w, h);
  g.font = "11px system-ui, sans-serif";
  return g;
}

function cased(g: CanvasRenderingContext2D, draw: () => void, color: string, width: number, dash?: number[]) {
  g.setLineDash(dash ?? []);
  g.strokeStyle = COLORS.raised;
  g.lineWidth = width + 2.5;
  draw();
  g.stroke();
  g.strokeStyle = color;
  g.lineWidth = width;
  draw();
  g.stroke();
  g.setLineDash([]);
}

export default function CeilingFigure({ data, compact }: Props) {
  const [zi, setZi] = useState(0);
  const [delta, setDelta] = useState(0.05);
  const left = useRef<HTMLCanvasElement>(null);
  const right = useRef<HTMLCanvasElement>(null);
  const [w, h] = dims(compact);
  const pad = { l: 44, r: 10, t: 12, b: 26 };
  const X = useCallback((x: number) => pad.l + ((Math.log10(x) - LOG_X[0]) / (LOG_X[1] - LOG_X[0])) * (w - pad.l - pad.r),
    [w, pad.l, pad.r]);

  const drawLeft = useCallback(() => {
    const g = setup(left.current, w, h);
    if (!g) return;
    const lim = 0.08;
    const Y = (v: number) => pad.t + ((lim - v) / (2 * lim)) * (h - pad.t - pad.b);
    // axes and ticks
    g.strokeStyle = COLORS.line;
    g.lineWidth = 1;
    for (let e = LOG_X[0]; e <= LOG_X[1]; e++) {
      g.beginPath();
      g.moveTo(X(10 ** e), pad.t);
      g.lineTo(X(10 ** e), h - pad.b);
      g.stroke();
      g.fillStyle = COLORS.ink3;
      g.fillText(`10${"⁰¹²³⁴⁵⁶⁷"[e]}`, X(10 ** e) - 8, h - 8);
    }
    for (const v of [-0.06, -0.03, 0, 0.03, 0.06]) {
      g.strokeStyle = v === 0 ? COLORS.lineStrong : COLORS.line;
      g.beginPath();
      g.moveTo(pad.l, Y(v));
      g.lineTo(w - pad.r, Y(v));
      g.stroke();
      g.fillStyle = COLORS.ink3;
      g.fillText(v.toFixed(2), 4, Y(v) + 4);
    }
    // the data: each pixel bin's range of (Gz − log 2π)/√x, mixed toward ink on paper
    g.fillStyle = hexAlpha(COLORS.ink, 0.72);
    for (let i = 0; i < data.x.length; i++) {
      const s = Math.sqrt(data.x[i]);
      const top = Y(Math.min(lim, data.hi[i] / s));
      const bot = Y(Math.max(-lim, data.lo[i] / s));
      g.fillRect(X(data.x[i]) - 0.6, top, 1.4, Math.max(1, bot - top));
    }
    // the envelope if every zero is on the line: ±(2 + γ − log 4π)
    for (const sign of [1, -1]) {
      cased(g, () => {
        g.beginPath();
        g.moveTo(pad.l, Y(sign * data.envelope_c));
        g.lineTo(w - pad.r, Y(sign * data.envelope_c));
      }, palette.criticalLine.casing, 1.4, [5, 4]);
    }
    // the explicit formula with the first N zeros
    const key = ZEROS[zi];
    const curve = key !== "0" ? data.explicit[key] : null;
    if (curve) {
      cased(g, () => {
        g.beginPath();
        curve.forEach((v, i) => {
          const px = X(data.x[i]);
          const py = Y(Math.max(-lim, Math.min(lim, v / Math.sqrt(data.x[i]))));
          if (i === 0) g.moveTo(px, py);
          else g.lineTo(px, py);
        });
      }, hexAlpha(palette.plotCycle[0], 0.9), 1.1);
    }
  }, [data, zi, w, h, X, pad.t, pad.b, pad.l, pad.r]);

  const drawRight = useCallback(() => {
    const g = setup(right.current, w, h);
    if (!g) return;
    const LY: [number, number] = [-1, 5];
    const Y = (v: number) => pad.t + ((LY[1] - Math.log10(Math.max(v, 1e-9))) / (LY[1] - LY[0])) * (h - pad.t - pad.b);
    g.strokeStyle = COLORS.line;
    g.lineWidth = 1;
    for (let e = LOG_X[0]; e <= LOG_X[1]; e++) {
      g.beginPath();
      g.moveTo(X(10 ** e), pad.t);
      g.lineTo(X(10 ** e), h - pad.b);
      g.stroke();
      g.fillStyle = COLORS.ink3;
      g.fillText(`10${"⁰¹²³⁴⁵⁶⁷"[e]}`, X(10 ** e) - 8, h - 8);
    }
    for (let e = LY[0]; e <= LY[1]; e += 2) {
      g.beginPath();
      g.moveTo(pad.l, Y(10 ** e));
      g.lineTo(w - pad.r, Y(10 ** e));
      g.stroke();
      g.fillStyle = COLORS.ink3;
      g.fillText(e < 0 ? `0.1` : `10${"⁰¹²³⁴⁵⁶⁷"[e]}`, 6, Y(10 ** e) + 4);
    }
    const xs = Array.from({ length: 121 }, (_, i) => 10 ** (LOG_X[0] + (i / 120) * (LOG_X[1] - LOG_X[0])));
    const line = (f: (x: number) => number) => () => {
      g.beginPath();
      xs.forEach((x, i) => (i === 0 ? g.moveTo(X(x), Y(f(x))) : g.lineTo(X(x), Y(f(x)))));
    };
    // the chain length: √(xδ₁) ≤ m ≤ 2√(xδ₁) theta lifts (ε → 0), a band
    g.fillStyle = hexAlpha(palette.act.machinery, 0.14);
    g.beginPath();
    xs.forEach((x, i) => (i === 0 ? g.moveTo(X(x), Y(2 * Math.sqrt(x))) : g.lineTo(X(x), Y(2 * Math.sqrt(x)))));
    [...xs].reverse().forEach((x) => g.lineTo(X(x), Y(Math.sqrt(x))));
    g.closePath();
    g.fill();
    cased(g, line((x) => Math.sqrt(x)), palette.act.machinery, 1.2, [2, 3]);
    cased(g, line((x) => 2 * Math.sqrt(x)), palette.act.machinery, 1.2, [2, 3]);
    // the ceiling's shape the Lean proves, x^(1/2 + δ), and the envelope c·√x
    cased(g, line((x) => x ** (0.5 + delta)), palette.act.main, 2);
    cased(g, line((x) => data.envelope_c * Math.sqrt(x)), palette.criticalLine.casing, 1.3, [5, 4]);
    // the data: |Gz − log 2π|, the largest in each bin
    g.fillStyle = COLORS.ink;
    for (let i = 0; i < data.x.length; i += 6) {
      const v = Math.max(Math.abs(data.lo[i]), Math.abs(data.hi[i]));
      g.fillRect(X(data.x[i]) - 1, Y(v) - 1, 2.2, 2.2);
    }
  }, [data, delta, w, h, X, pad.t, pad.b, pad.l, pad.r]);

  useEffect(drawLeft, [drawLeft]);
  useEffect(drawRight, [drawRight]);

  const pct = Math.round(data.max_ratio * 100);
  return (
    <figure className="fig fig-ceiling" data-testid="fig-ceiling" data-zeros={ZEROS[zi]} data-delta={delta.toFixed(2)}>
      <figcaption className="fig-title">The √x ceiling: a smoothed prime sum and the chain that bounds it</figcaption>
      <div className="fig-panels">
        <div className="fig-panel">
          <canvas ref={left} style={{ width: w, height: h }} role="img"
            aria-label="(Gz(x) − log 2π)/√x for 10 ≤ x ≤ 10^7 against the envelope ±(2 + γ − log 4π)" />
          <p className="fig-legend">
            <i className="swatch swatch-band" /> (Gz − log 2π)/√x · <i className="swatch swatch-dash" /> ±{data.envelope_c.toFixed(4)},
            the envelope if every zero is on the line · <i className="swatch swatch-zeros" /> explicit formula
          </p>
          <label className="fig-slider">
            <span>zeros in the explicit formula: {ZEROS[zi] === "0" ? "none" : `the first ${ZEROS[zi]}`}</span>
            <input type="range" min={0} max={ZEROS.length - 1} step={1} value={zi} data-testid="ceiling-zeros"
              onChange={(e) => setZi(Number(e.target.value))} aria-label="Zeros in the explicit formula" />
          </label>
        </div>
        <div className="fig-panel">
          <canvas ref={right} style={{ width: w, height: h }} role="img"
            aria-label="Growth on log-log axes: |Gz − log 2π|, c√x, the ceiling x^(1/2+δ) and the chain length √x" />
          <p className="fig-legend">
            <i className="swatch swatch-dot" /> |Gz − log 2π| · <i className="swatch swatch-ceiling" /> the ceiling's shape
            x<sup>½+δ</sup> · <i className="swatch swatch-chain" /> chain length: √x to 2√x theta lifts
          </p>
          <label className="fig-slider">
            <span>δ = {delta.toFixed(2)} (the Lean proves the ceiling for every small δ)</span>
            <input type="range" min={0.01} max={0.15} step={0.01} value={delta} data-testid="ceiling-delta"
              onChange={(e) => setDelta(Number(e.target.value))} aria-label="The exponent's margin δ" />
          </label>
        </div>
      </div>
      <p className="fig-note">
        The Lean's sum is Gz(x) = Σ<sub>n≤x</sub> Λ(n)(x/n − 1) − x log x + (1 + γ)x. Up to 10⁷ it reaches at most {pct}% of
        the ±{data.envelope_c.toFixed(4)}√x envelope (at x = {data.max_ratio_at.toLocaleString()}). The
        Lean proves the one-sided ceiling G<sub>m</sub>(x) ≤ x<sup>½+(e<sub>D</sub>+e<sub>L</sub>+7)ε</sup> on windows from a chain of
        about √x theta lifts, and Landau's step turns it into L(s, χ) ≠ 0 for Re(s) &gt; ½. Numbers illustrate; they prove nothing.
      </p>
    </figure>
  );
}
