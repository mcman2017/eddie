"""The numbers a worked example may use: computed here with mpmath ($0), never typed in by hand.

A worked example instantiates a chapter's statements at concrete values. Every decimal it writes
must come from this table, so a slip such as a trivial zero at -2n, a misremembered zero ordinate or
a wrong special value is caught before the example can be shown. The table is small on purpose:
the values a reader meets around zeta(s), L(s, chi) and the critical strip.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal
from functools import lru_cache

DIGITS = 30  # working precision (decimal digits)
SHOWN = 6  # decimals shown in the table
ZEROS = 10  # first nontrivial zeros of zeta listed
CHI4 = [0, 1, 0, -1]  # the nontrivial character modulo 4: chi(n) for n = 0, 1, 2, 3 (mod 4)


@dataclass(frozen=True)
class Fact:
    label: str  # what the value is, in words and symbols
    value: str  # the value as shown (exact, or to SHOWN decimals)


@dataclass(frozen=True)
class Facts:
    items: tuple[Fact, ...]

    @property
    def sha(self) -> str:
        h = hashlib.sha256()
        for f in self.items:
            h.update(f"{f.label}\0{f.value}\0".encode())
        return h.hexdigest()

    def render(self) -> str:
        lines = ["NUMERIC FACTS (computed by Eddie with mpmath at 30 digits; the only numbers a worked example may use, "
                 "with fewer decimals if you like):"]
        lines += [f"- {f.label}: {f.value}" for f in self.items]
        return "\n".join(lines)

    def decimals(self) -> list[Decimal]:
        """Every decimal value in the table (labels included: 'zeta(1/2)' has none, 'N(50)' has 50)."""
        out: list[Decimal] = []
        for f in self.items:
            for m in NUM.finditer(f"{f.label} {f.value}"):
                out.append(Decimal(m.group(0).replace("−", "-")))
        return out

    def integers(self) -> set[int]:
        return {int(d) for d in self.decimals() if d == d.to_integral_value()}


NUM = re.compile(r"[-−]?\d+(?:\.\d+)?")


def _fmt(x, places: int = SHOWN) -> str:
    d = Decimal(str(x)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
    return f"{d:f}"


@lru_cache(maxsize=1)
def compute() -> Facts:
    import mpmath as mp

    mp.mp.dps = DIGITS
    items: list[Fact] = []
    for n in range(4):
        s = -2 * (n + 1)
        if abs(mp.zeta(s)) > mp.mpf(10) ** -20:
            raise RuntimeError(f"zeta({s}) is not zero: the table cannot be trusted")
        items.append(Fact(f"trivial zero for n = {n}: s = -2(n+1) = {s}, zeta({s})", "0"))
    items.append(Fact("zeta(0)", f"-1/2 = {_fmt(mp.zeta(0))}"))
    items.append(Fact("zeta(-1)", f"-1/12 = {_fmt(mp.zeta(-1))} (to 6 decimals)"))
    if abs(mp.zeta(0) + mp.mpf(1) / 2) > 1e-25 or abs(mp.zeta(-1) + mp.mpf(1) / 12) > 1e-25:
        raise RuntimeError("zeta(0) or zeta(-1) disagrees with its closed form")
    items.append(Fact("pi", _fmt(mp.pi)))
    items.append(Fact("zeta(2) = pi^2/6", _fmt(mp.zeta(2))))
    items.append(Fact("zeta(1/2)", _fmt(mp.zeta(mp.mpf(1) / 2))))
    for k in range(1, ZEROS + 1):
        rho = mp.zetazero(k)
        if abs(rho.real - mp.mpf(1) / 2) > 1e-20:
            raise RuntimeError(f"zetazero({k}) is off the critical line: {rho}")
        items.append(Fact(f"nontrivial zero rho_{k} = 1/2 + i*gamma_{k}, gamma_{k}", _fmt(rho.imag)))

    def gamma_r(s):
        return mp.pi ** (-s / 2) * mp.gamma(s / 2)

    lam2, lam_m1 = gamma_r(2) * mp.zeta(2), gamma_r(-1) * mp.zeta(-1)
    if abs(lam2 - lam_m1) > 1e-20 or abs(lam2 - mp.pi / 6) > 1e-20:
        raise RuntimeError("the completed zeta's functional equation check failed at s = 2")
    items.append(Fact("Gamma_R(s) = pi^(-s/2) Gamma(s/2), Gamma_R(1)", _fmt(gamma_r(1))))
    items.append(Fact("Gamma_R(2) = 1/pi", _fmt(gamma_r(2))))
    items.append(Fact("Lambda(s) = Gamma_R(s) zeta(s): Lambda(2) = Lambda(1 - 2) = Lambda(-1) = pi/6", _fmt(lam2)))
    items.append(Fact("chi_4, the nontrivial character mod 4: chi_4(n) for n = 1, 2, 3, 4 (mod 4)", "1, 0, -1, 0"))
    l1 = mp.dirichlet(1, CHI4)
    if abs(l1 - mp.pi / 4) > 1e-20:
        raise RuntimeError("L(1, chi_4) is not pi/4")
    items.append(Fact("L(1, chi_4) = pi/4", _fmt(l1)))
    t = mp.findroot(lambda x: mp.dirichlet(mp.mpc(0.5, x), CHI4), 6.02)
    if abs(mp.dirichlet(mp.mpc(0.5, t), CHI4)) > 1e-15:
        raise RuntimeError("the first zero of L(s, chi_4) did not converge")
    items.append(Fact("first zero of L(s, chi_4) on the critical line: 1/2 + i*t, t", _fmt(mp.re(t))))
    for s in (-1, -3):
        if abs(mp.dirichlet(s, CHI4)) > 1e-20:
            raise RuntimeError(f"L({s}, chi_4) is not zero")
    items.append(Fact("trivial zeros of L(s, chi_4) (chi_4 is odd): L(-1, chi_4) and L(-3, chi_4)", "0"))
    n50 = int(mp.nzeros(50))
    items.append(Fact("number of zeros of zeta with 0 < Im(rho) <= 50, N(50)", str(n50)))
    return Facts(tuple(items))


def matches(value: Decimal, table: list[Decimal]) -> bool:
    """Whether a decimal written with p fractional digits is a table value rounded or cut to p digits."""
    exp = value.as_tuple().exponent
    places = -exp if isinstance(exp, int) and exp < 0 else 0
    q = Decimal(1).scaleb(-places)
    for t in table:
        for mode in (ROUND_HALF_EVEN, ROUND_DOWN):
            if t.quantize(q, rounding=mode) == value:
                return True
    return False
