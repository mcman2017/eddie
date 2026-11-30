"""Data for the summary's figures ($0: mpmath and numpy, no model): ζ in polar form, the √x ceiling, and the
chain length. Written to `data/index/landscape/summary_figures.json`, which ships with every release.

* **ζ in polar form.** ζ(σ+it) for 0 ≤ t ≤ 60 traced in the complex plane (radius |ζ|, angle arg ζ) at a few
  σ. On the critical line the trace runs through 0 at every zero; for σ > 1/2 it does not in this window
  (its smallest |ζ| is recorded). The same trace for L(1/2+it, χ₄), χ₄ the character modulo 4.
* **The √x ceiling.** The Lean's sum is `Formalism.Gz`: Gz(x) = Σ_{n≤x} Λ(n)(x/n − 1) − x log x + (1+γ)x. Its
  explicit formula is Gz(x) = log 2π − Σ_ρ x^ρ/(ρ(ρ−1)) − Σ_{k≥1} x^(−2k)/(2k(2k+1)); if every zero has real part
  1/2, each term is at most √x/|ρ|² and |Gz(x) − log 2π| ≤ (2 + γ − log 4π)·√x up to the tiny trivial-zero sum.
  The figure plots Gz(x) − log 2π against that envelope and the partial explicit sums over the first N zeros.
  An illustration, computed for 10 ≤ x ≤ 10⁷: numbers prove nothing about the zeros.
* **The chain length.** `RankVal` asks for √(x δ₁) ≤ m ≤ 2√(x δ₁) theta lifts with δ₁ = x^(−ε/8), so the
  chain grows like x^(1/2 − ε/16); the band is drawn client-side from the constants recorded here.
* **The remark.** Our paraphrase of the remark's line on the chain's length, with its page in the sha-pinned PDF.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import mpmath as mp
import numpy as np

from eddie.config import Settings

SCHEMA = "eddie-summary-figures/1"
REMARK_SHA256 = "3fc97784b71ddd44ff8aa0a177e99622a1c61b13cfa843a0989ee4a7a0cfeb8d"  # alpo.ge/remark.pdf, trusted on first use
REMARK_PATTERN = re.compile(r"The line: for the von Mangoldt sum of length\s+X, .*?was\s*√\s*X\.", re.S)
CHI4 = [0, 1, 0, -1]
SIGMAS = (0.5, 0.55, 0.6, 0.65, 0.75, 0.9)  # the polar figure's slider stops (0.5 is drawn finest; σ = 1 is a pole at t = 0)
T_MAX = 60.0
X_MAX = 10_000_000
ZERO_COUNTS = (1, 3, 10, 30, 100)


def _round(values: Any, places: int = 5) -> list[float]:
    return [round(float(v), places) for v in values]


def polar_traces(*, quick: bool = False) -> dict[str, Any]:
    mp.mp.dps = 15
    fine, coarse = (0.05, 0.25) if quick else (0.01, 0.025)
    t_max = 30.0 if quick else T_MAX
    traces = []
    for sigma in (SIGMAS[:3] if quick else SIGMAS):
        step = fine if sigma == 0.5 else coarse
        ts = np.arange(0.0, t_max + step / 2, step)
        vals = [complex(mp.zeta(mp.mpf(sigma) + 1j * float(t))) for t in ts]
        mods = [abs(v) for v in vals]
        lo = 0 if sigma == 0.5 else int(np.argmin(mods))
        traces.append({"sigma": sigma, "t_step": step, "re": _round([v.real for v in vals]),
                       "im": _round([v.imag for v in vals]),
                       "min_abs": None if sigma == 0.5 else round(mods[lo], 4),
                       "min_at_t": None if sigma == 0.5 else round(float(ts[lo]), 3)})
    zeros = []
    k = 1
    while True:
        g = float(mp.zetazero(k).imag)
        if g > t_max:
            break
        zeros.append(round(g, 6))
        k += 1
    step = 0.05 if quick else 0.02
    ts = np.arange(0.0, (20.0 if quick else 40.0) + step / 2, step)
    lvals = [complex(mp.dirichlet(mp.mpf("0.5") + 1j * float(t), CHI4)) for t in ts]
    lzeros = _l_zeros(ts, lvals)
    return {"t_max": t_max, "traces": traces, "zeros": zeros,
            "chi4": {"t_step": step, "t_max": float(ts[-1]), "re": _round([v.real for v in lvals]),
                     "im": _round([v.imag for v in lvals]), "zeros": lzeros}}


def _l_zeros(ts: np.ndarray, vals: list[complex]) -> list[float]:
    """Zeros of L(1/2+it, χ₄) in the window: local minima of |L| refined by golden-section search."""
    mods = np.array([abs(v) for v in vals])
    out = []
    for i in range(1, len(mods) - 1):
        if mods[i] < mods[i - 1] and mods[i] <= mods[i + 1] and mods[i] < 0.05:
            a, b = float(ts[i - 1]), float(ts[i + 1])
            f = lambda t: abs(complex(mp.dirichlet(mp.mpf("0.5") + 1j * t, CHI4)))  # noqa: E731
            for _ in range(40):
                c, d = b - (b - a) / 1.618033988749895, a + (b - a) / 1.618033988749895
                if f(c) < f(d):
                    b = d
                else:
                    a = c
            t0 = (a + b) / 2
            if f(t0) < 1e-6:
                out.append(round(t0, 6))
    return out


def von_mangoldt(n_max: int) -> np.ndarray:
    """Λ(n) for 0 ≤ n ≤ n_max (Λ(0) = 0)."""
    sieve = np.ones(n_max + 1, dtype=bool)
    sieve[:2] = False
    for p in range(2, int(n_max ** 0.5) + 1):
        if sieve[p]:
            sieve[p * p::p] = False
    lam = np.zeros(n_max + 1)
    for p in np.nonzero(sieve)[0]:
        lp = math.log(int(p))
        q = int(p)
        while q <= n_max:
            lam[q] = lp
            q *= int(p)
    return lam


def gz_at_integers(n_max: int) -> np.ndarray:
    """Gz(k) for k = 0..n_max: Sz(k) = Σ_{n≤k} Λ(n)(k/n − 1) = k·Σ Λ(n)/n − ψ(k)."""
    lam = von_mangoldt(n_max)
    n = np.arange(n_max + 1, dtype=np.float64)
    a = np.cumsum(np.divide(lam, n, out=np.zeros_like(lam), where=n > 0))
    psi = np.cumsum(lam)
    gamma = float(mp.euler)
    with np.errstate(divide="ignore", invalid="ignore"):
        gz = n * a - psi - n * np.log(np.where(n > 0, n, 1)) + (1 + gamma) * n
    gz[0] = 0.0
    return gz


def ceiling(*, quick: bool = False) -> dict[str, Any]:
    x_max = 100_000 if quick else X_MAX
    bins = 300 if quick else 1_200
    gamma = float(mp.euler)
    log2pi = math.log(2 * math.pi)
    c = 2 + gamma - math.log(4 * math.pi)
    gz = gz_at_integers(x_max)
    edges = np.unique(np.round(np.logspace(1, math.log10(x_max), bins + 1)).astype(np.int64))
    xs, lo, hi = [], [], []
    for a, b in zip(edges[:-1], edges[1:], strict=True):
        seg = gz[a:b + 1] - log2pi
        xs.append(float(math.sqrt(a * b)))
        lo.append(float(seg.min()))
        hi.append(float(seg.max()))
    k = np.arange(10, x_max + 1, dtype=np.float64)
    ratio = np.abs(gz[10:] - log2pi) / (c * np.sqrt(k))
    worst = int(np.argmax(ratio))
    mp.mp.dps = 20
    n_max = max(ZERO_COUNTS)
    zeros = [mp.zetazero(j) for j in range(1, (10 if quick else n_max) + 1)]
    grid = np.array(xs)
    partial: dict[str, list[float]] = {}
    term = np.zeros(len(grid))
    for j, rho in enumerate(zeros, start=1):
        r = complex(rho)
        w = np.exp(r * np.log(grid)) / (r * (r - 1))  # x^ρ / (ρ(ρ−1))
        term += 2 * w.real  # ρ and its conjugate
        if j in ZERO_COUNTS:
            partial[str(j)] = _round(-term, 4)  # Gz − log 2π from the first j zeros (trivial zeros: negligible)
    samples = {str(x): round(float(gz[x] - log2pi), 4) for x in (10**3, 10**4, 10**5, 10**6, 10**7) if x <= x_max}
    return {"x_max": x_max, "x": _round(xs, 2), "lo": _round(lo, 4), "hi": _round(hi, 4),
            "envelope_c": round(c, 6), "log_2pi": round(log2pi, 6), "gamma": round(gamma, 6),
            "max_ratio": round(float(ratio[worst]), 4), "max_ratio_at": int(worst + 10),
            "explicit": partial, "samples": samples}


def remark_quote(pdf: Path) -> dict[str, Any] | None:
    """The remark's line on the chain length, as our paraphrase (`remark_notes.CHAIN_LINE`), with the page it is on.

    The sentence is found in the PDF whose sha256 is pinned (None if the file is absent or different), so the page
    is real; its own words are not copied, because they name people and software the book never quotes.
    """
    if not pdf.exists():
        return None
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != REMARK_SHA256:
        return None
    from pypdf import PdfReader

    from eddie.planner.remark_notes import CHAIN_LINE

    reader = PdfReader(str(pdf))
    for page_no, page in enumerate(reader.pages, start=1):
        if REMARK_PATTERN.search(page.extract_text() or ""):
            return {"text": CHAIN_LINE, "kind": "paraphrase", "page": page_no, "source": "remark.pdf",
                    "url": "https://alpo.ge/remark.pdf", "author": "Levent Alpöge", "sha256": REMARK_SHA256}
    return None


def build_figures(settings: Settings, *, quick: bool = False, log: Callable[[str], None] = print) -> dict[str, Any]:
    t0 = time.time()
    polar = polar_traces(quick=quick)
    log(f"ζ traces: {len(polar['traces'])} values of σ, {len(polar['zeros'])} zeros up to t = {polar['t_max']:g}, "
        f"L(s, χ₄) zeros {polar['chi4']['zeros'][:3]} … ({time.time() - t0:.1f} s)")
    t1 = time.time()
    ceil = ceiling(quick=quick)
    log(f"√x ceiling: Gz to {ceil['x_max']:,}; |Gz − log 2π| reaches {ceil['max_ratio']} of {ceil['envelope_c']}·√x "
        f"(at x = {ceil['max_ratio_at']:,}) ({time.time() - t1:.1f} s)")
    quote = remark_quote(settings.data_dir / "raw" / "pdfs" / "remark.pdf")
    log("remark: " + (f"p. {quote['page']}" if quote else "not found (no pinned PDF here): the figure shows no quote"))
    data = {"schema": SCHEMA, "quick": quick, "polar": polar, "ceiling": ceil,
            "chain": {"exponent": "1/2 - eps/16", "eps_max": "1/52", "factor": 2,
                      "lean": "GlobalTheory.EX.RankVal", "sum_lean": "Formalism.Gz",
                      "ceiling_lean": "Formalism.HC.ChebyshevInequalityOnWindows"},
            "remark": quote}
    data["sha"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return data


def write_figures(data: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "summary_figures.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)
    return path
