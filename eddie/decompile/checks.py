"""$0 checks a decompiled chapter must pass before it may be shown.

Problems block a version (it is stored as `failed`, never served, and handed to the next refine
pass); warnings are recorded and shown to the refine pass but block nothing.

* structure: the headline and the four sections, at a sane length;
* math: every `$`/`$$` closes, every formula is structurally sound, and KaTeX (the renderer the
  UI uses, run through `scripts/katex_check.mjs` with the UI's own options) renders it;
* Lean tags: every `[[lean:X]]` names a declaration of the chapter's source, and every labelled
  Theorem/Lemma/Definition block carries one; plain `backticks` outside the source only warn;
* no graph statistics in the prose, and none of the words the film capture refuses;
* grounding hints (warnings): a symbol in the math whose Lean counterpart the source never uses.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eddie import paths
from eddie.decompile.bundle import Bundle
from eddie.decompile.latex import blocks, excerpt, math_segments, prose_text, split_math
from eddie.decompile.parse import ProofDoc

MIN_WORDS, SOFT_MIN, SOFT_MAX, MAX_WORDS = 450, 700, 2_000, 2_600
TAG = re.compile(r"\[\[lean:([^\]\s]+)\]\]")
LABEL = re.compile(r"^\s*\*\*\s*(Theorem|Lemma|Proposition|Corollary|Definition|Claim)\b[^*]*\*\*", re.I)
BANNED = re.compile(r"\b(meta|anthropic|claude)\b", re.I)
TELEMETRY = (
    (re.compile(r"\b\d[\d,]*\s+(?:live\s+|other\s+|more\s+)?declarations?\b", re.I), "a declaration count"),
    (re.compile(r"\b\d[\d,]*\s+modules?\b", re.I), "a module count"),
    (re.compile(r"\d\s*%|\bper\s?cent\b", re.I), "a percentage"),
    (re.compile(r"\bdominat\w*", re.I), "dominator language"),
    (re.compile(r"\bgates?\s+\d", re.I), "a gate count"),
    (re.compile(r"\bnet\s+ref(?:erence)?s?\b", re.I), "a reference count"),
    (re.compile(r"\blive\s+proof\b", re.I), "'live proof' statistics"),
    (re.compile(r"\b(?:fan[- ]?(?:in|out)|dom_mass|pillar)\b", re.I), "graph vocabulary"),
)
# standard Lean/Mathlib words a reader may meet in `backticks` without them being in the source
PRIMITIVES = frozenset({
    "Prop", "Type", "Sort", "ℂ", "ℕ", "ℝ", "ℤ", "ℚ", ".re", ".im", "re", "im", "NeZero", "Nat", "Int", "Complex", "Real",
    "Finset", "Set", "DirichletCharacter", "riemannZeta", "LFunction", "DirichletCharacter.LFunction", "RiemannHypothesis",
    "IsPrimitive", "MulChar", "Gamma", "Gammaℝ", "by", "fun", "theorem", "lemma", "def", "sorry", "rfl", "exact", "simp",
    "linarith", "norm_num", "ring", "intro", "rcases", "obtain", "have", "rw", "Or", "And", "Not", "True", "False",
})
SYMBOLS = (  # (TeX pattern, Lean words, any of which the source should contain)
    (re.compile(r"\\zeta\b"), ("riemannZeta", "zeta", "Zeta")),
    (re.compile(r"L\s*\(\s*[^)]*\\chi"), ("LFunction", "LSeries")),
    (re.compile(r"\\chi\b"), ("DirichletCharacter", "χ", "MulChar")),
    (re.compile(r"\\operatorname\{Re\}|\\Re\b|\\mathrm\{Re\}"), (".re", "re ")),
    (re.compile(r"\\Gamma\b"), ("Gamma", "gammaFactor", "Γ")),
)
NUMBER = re.compile(r"(?<![\w.])(\d{2,})(?![\w.])")
# words in a statement that each require a matching hypothesis in the Lean it cites
HYPOTHESIS_WORDS = (("primitive", r"\bprimitive\b", r"[Pp]rimitive"),)  # (word, in the prose, in the Lean)


class KatexUnavailable(RuntimeError):
    pass


class KatexChecker:
    """Renders formulas with the UI's own KaTeX (web/node_modules) through one `node` process."""

    def __init__(self, script: Path, node: str) -> None:
        self.script = script
        self.node = node

    @classmethod
    def find(cls, root: Path | None = None) -> KatexChecker:
        root = root or paths.repo_root()
        node = shutil.which("node")
        script = root / "scripts" / "katex_check.mjs"
        if node is None:
            raise KatexUnavailable("node is not installed")
        if not (root / "web" / "node_modules" / "katex" / "package.json").is_file():
            raise KatexUnavailable("katex is not installed: run `npm --prefix web install`")
        if not script.is_file():
            raise KatexUnavailable(f"missing {script}")
        return cls(script, node)

    def check(self, formulas: list[tuple[str, bool]]) -> list[tuple[int, str]]:
        if not formulas:
            return []
        res = subprocess.run([self.node, str(self.script)], input=json.dumps(formulas), capture_output=True, text=True,
                             timeout=120, check=False)
        if res.returncode != 0:
            raise KatexUnavailable(f"katex_check.mjs failed: {res.stderr.strip()[-300:]}")
        return [(int(i), str(msg)) for i, msg in json.loads(res.stdout or "[]")]


@dataclass
class CheckReport:
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.problems


def check_doc(doc: ProofDoc, bundle: Bundle, *, katex: KatexChecker | None, require_katex: bool = True) -> CheckReport:
    rep = CheckReport(problems=list(doc.problems), warnings=list(doc.warnings))
    md = doc.markdown
    words = doc.words
    rep.stats["words"] = words
    if words < MIN_WORDS or words > MAX_WORDS:
        rep.problems.append(f"{words} words: a chapter needs {MIN_WORDS} to {MAX_WORDS:,}")
    elif not SOFT_MIN <= words <= SOFT_MAX:
        rep.warnings.append(f"{words} words (aim for {SOFT_MIN} to {SOFT_MAX:,})")
    if doc.headline and len(doc.headline.split()) > 20:
        rep.warnings.append("the headline is longer than 20 words")

    # math
    formulas, math_problems = math_segments(md)
    rep.problems += math_problems
    rep.stats["formulas"] = len(formulas)
    rep.stats["display"] = sum(1 for f in formulas if f.kind == "display")
    if not formulas:
        rep.problems.append("no formulas: state the results in symbols as well as words")
    if katex is not None:
        for i, msg in katex.check([(f.text, f.kind == "display") for f in formulas]):
            rep.problems.append(f"KaTeX cannot render {excerpt(formulas[i].text)!r}: {msg}")
        rep.stats["katex"] = "checked"
    elif require_katex:
        rep.problems.append("the KaTeX check did not run (install web dependencies: npm --prefix web install)")
    else:
        rep.stats["katex"] = "skipped"

    # Lean tags and names
    names = bundle.names
    tags = TAG.findall(md)
    rep.stats["tags"] = len(tags)
    if not tags:
        rep.problems.append("no [[lean:…]] tags: cite the Lean declaration behind each statement")
    for t in sorted(set(tags)):
        if t.startswith("Example."):
            rep.problems.append(f"[[lean:{t}]] is a style-example tag, not a declaration of this chapter")
        elif t not in names:
            rep.problems.append(f"[[lean:{t}]] is not a declaration in this chapter's source")
    for block in blocks(md):
        m = LABEL.match(block)
        if m and not TAG.search(block):
            rep.problems.append(f"the {m.group(1)} block {excerpt(block, 50)!r} has no [[lean:…]] tag")
    for block in blocks(md):
        for seg in split_math(block):
            if seg.kind == "code":
                word = seg.text.strip()
                if word and word not in names and word not in PRIMITIVES and not word.startswith("Example."):
                    rep.warnings.append(f"`{excerpt(word, 40)}` is not a declaration of this chapter's source")

    # prose: no statistics, no banned words
    prose = prose_text(md)
    for pattern, what in TELEMETRY:
        m = pattern.search(prose)
        if m:
            rep.problems.append(f"graph statistics in the prose ({what}: {m.group(0)!r}); the audit view shows those")
    for text in (md, doc.headline or ""):
        m = BANNED.search(text)
        if m:
            rep.problems.append(f"the word {m.group(0)!r} may not appear (the film capture refuses it)")
            break

    # hypotheses a statement names that its tagged Lean text does not have (warnings, fed to the refine pass)
    texts = {**{m.name: m.text for m in bundle.mathlib}, **{d.name: d.text for d in bundle.decls}}
    for block in blocks(md):
        if not LABEL.match(block):
            continue
        tagged = [texts[t] for t in TAG.findall(block) if t in texts]
        words = prose_text(block)
        for word, said, lean in HYPOTHESIS_WORDS:
            if tagged and re.search(said, words, re.I) and not any(re.search(lean, x) for x in tagged):
                rep.warnings.append(f"the block {excerpt(block, 50)!r} says {word!r}, but the Lean it cites has no such "
                                    "hypothesis")

    # grounding hints
    source = "\n".join(d.text for d in bundle.decls) + "\n" + "\n".join(m.text for m in bundle.mathlib)
    tex = "\n".join(f.text for f in formulas)
    for pattern, words_ in SYMBOLS:
        if pattern.search(tex) and not any(w in source for w in words_):
            rep.warnings.append(f"the math uses {pattern.pattern!r} but the Lean source never mentions {words_[0]}")
    known = set(NUMBER.findall(source))
    for n in sorted(set(NUMBER.findall(tex)) - known)[:5]:
        rep.warnings.append(f"the number {n} appears in the math but nowhere in the Lean source")
    rep.warnings = list(dict.fromkeys(rep.warnings))
    rep.problems = list(dict.fromkeys(rep.problems))
    return rep
