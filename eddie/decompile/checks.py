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
from eddie.decompile.parse import SECTIONS, ProofDoc
from eddie.decompile.tags import TAG, resolver

MIN_WORDS, SOFT_MIN, SOFT_MAX, MAX_WORDS = 450, 700, 2_000, 2_600
LABEL = re.compile(r"^\s*\*\*\s*(Theorem|Lemma|Proposition|Corollary|Definition|Claim)\b[^*]*\*\*", re.I)
BANNED = re.compile(r"\b(meta|anthropic|claude)\b", re.I)
# book v3 only (never applied to a version written without the remark section, so no stored version changes):
# what the author's note says about people and software stays out of the book
NOTE_NAMES = re.compile(r"\b(openai|chat\s*gpt|gpt-?\d|deepmind|dario|bhargava|sarnak|radziwi\w*|sohl-dickstein|sussman|"
                        r"ba[lł]aban|borger)\b|250[,.]?000", re.I)
MILESTONE_REF = re.compile(r"\bmilestones?\s+((?:\d{1,2}(?:\s*(?:,|and|&|or)\s*)?)+)", re.I)
WORDING = {"exact": "states", "named": "is the archive's version of", "related": "is related to"}
STATUS_PHRASES = (("exact", re.compile(r"\bstates?\b|\bstated\b", re.I)),
                  ("named", re.compile(r"archive's version|archive’s version|version of milestone", re.I)),
                  ("related", re.compile(r"\brelated to\b", re.I)))
TELEMETRY = (
    (re.compile(r"\b\d[\d,]*\s+(?:live\s+|other\s+|more\s+)?declarations?\b", re.I), "a declaration count"),
    (re.compile(r"\b\d[\d,]*\s+modules?\b", re.I), "a module count"),
    (re.compile(r"\d\s*%|\bper\s?cent\b", re.I), "a percentage"),
    # only phrases the old rule (\bdominat\w*) also caught: a narrowing can never hide a stored version
    (re.compile(r"\bdominators?\b|\bdominat\w*\s+(?:about\s+|over\s+|nearly\s+|almost\s+|roughly\s+)?\d"
                r"|\bdominat\w*\s+(?:\w+\s+){0,3}(?:cone|declarations?|modules?)\b", re.I), "dominator language"),
    (re.compile(r"\bgates?\s+\d", re.I), "a gate count"),
    (re.compile(r"\bnet\s+ref(?:erence)?s?\b", re.I), "a reference count"),
    (re.compile(r"\blive\s+proof\b", re.I), "'live proof' statistics"),
    (re.compile(r"\b(?:fan[- ]?(?:in|out)|dom_mass)\b", re.I), "graph vocabulary"),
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
# (word, in the prose, in the Lean): "primitive" adds a hypothesis only when it qualifies a character (a primitive root,
# frame or element is other mathematics); a narrowing of the old rule, which caught any "primitive"
HYPOTHESIS_WORDS = (("primitive", r"\bprimitive\s+(?:\w+\s+)?(?:characters?\b|χ|\$?\\chi)|(?:χ|\\chi\$?)\s+(?:is\s+)?primitive\b|"
                                  r"\bcharacters?\s+(?:\w+\s+){0,2}(?:are|is)\s+primitive\b", r"[Pp]rimitive"),)
EQUIV_PROSE = re.compile(r"\b(?:equivalent|if and only if|iff)\b", re.I)
EQUIV_TEX = re.compile(r"\\(?:iff|Leftrightarrow|Longleftrightarrow|leftrightarrow)\b")
EQUIV_LEAN = re.compile(r"↔|\bIff\b|_iff\b|\biff\b")
TRIVIAL_LEAN = re.compile(r"-2 \* \(\(?n")  # Mathlib's RiemannHypothesis: s = -2 * (n + 1)
STATEMENT_MIN_WORDS = 10  # a labelled Theorem/Lemma/Definition block must say what it states
NAMED_HYPOTHESIS = re.compile(r"\(\s*\w+\s*:\s*([A-Za-z_][\w.]*)\s*\)")  # (h : UpperTheory.EveryCharacter)
PLAIN_GAMMA = re.compile(r"\\Gamma(?!_)")
REAL_GAMMA = re.compile(r"\\Gamma_\{?\\mathbb\{?R")
TRIVIAL_WRONG = re.compile(r"(?:=|\bat|\bare|\bis|\bzeros?(?:\s+at)?|\bzeroes)\s*\$?\s*[-−]\s*2\s*(?:\\?cdot\s*)?n\b"
                           r"(?!\s*\+)", re.I)


def _statement(kind: str, text: str) -> str:
    """What a declaration says: a definition is its whole text; a theorem, its statement (before `:=`)."""
    if kind in ("def", "abbrev", "structure", "class", "inductive", "instance"):
        return text
    return text.split(":=", 1)[0]


ITEM_LINE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+")
NEW_UNIT = re.compile(r"^\s*(?:\*\*\s*Proof|#|[-*]\s|\d+\.\s)")


def _statement_units(doc: ProofDoc) -> list[tuple[str, str]]:
    """(label, text) for what states a result: each labelled block with the display formulas and lower-case
    continuation paragraphs right after it, and ("item", text) for each list item of the definitions and lemmas."""
    units: list[tuple[str, str]] = []
    for title, body in doc.sections:
        bs = blocks(body)
        i = 0
        while i < len(bs):
            m = LABEL.match(bs[i])
            if m:
                j = i + 1
                while j < len(bs) and not LABEL.match(bs[j]) and not NEW_UNIT.match(bs[j]) and \
                        (bs[j].lstrip().startswith(("$$", "\\[")) or bs[j].lstrip()[:1].islower()):
                    j += 1
                units.append((m.group(1), "\n\n".join(bs[i:j])))
                i = j
                continue
            if title in (SECTIONS[1], SECTIONS[2]):
                units += [("item", u) for u in _units(bs[i]) if ITEM_LINE.match(u)]
            i += 1
    return units


LABEL_NUMBER = re.compile(r"^\s*\*\*\s*(Theorem|Lemma|Proposition|Corollary|Definition|Claim)\s+(\d+)", re.I)
REFERENCE = re.compile(r"\b(Theorem|Lemma|Proposition|Corollary|Definition|Claim)\s+(\d+)\b", re.I)


def _referenced(block: str, labelled: dict[str, str]) -> list[str]:
    """The other labelled blocks of the chapter this one refers to by label ("as Theorem 4")."""
    own = LABEL_NUMBER.match(block)
    me = f"{own.group(1).lower()} {own.group(2)}" if own else None
    keys = {f"{k.lower()} {n}" for k, n in REFERENCE.findall(prose_text(block))} - {me}
    return [labelled[k] for k in sorted(keys) if k in labelled]


def _states_a_proposition(kind: str | None, text: str) -> bool:
    """A theorem or lemma, or a definition of a Prop: what the text must state in full."""
    if kind in ("theorem", "lemma"):
        return True
    return kind in ("def", "abbrev") and bool(re.search(r":\s*Prop\s*:=", text))


# conditions on a real part, as (relation, value) with the real part on the left: 0 < s.re is (">", "0")
_FLIP = {"<": ">", "≤": "≥", ">": "<", "≥": "≤", "=": "=", "≠": "≠"}
_LEAN_VAL = r"\(?\s*(1\s*/\s*2|\d+)(?:\s*:\s*ℝ\s*\))?"
_LEAN_RE = r"(?:[\w)]+\.re\b|\bre\s+\w+)"
LEAN_VAL_RE = re.compile(_LEAN_VAL + r"\s*(<|≤|=|≠)\s*" + _LEAN_RE)
LEAN_RE_VAL = re.compile(_LEAN_RE + r"\s*(<|≤|=|≠|>|≥)\s*" + _LEAN_VAL)
TEX_RE_TERM = re.compile(r"(?:\\operatorname\s*\{\s*Re\s*\}|\\mathrm\s*\{\s*Re\s*\}|\\text\s*\{\s*Re\s*\}|\\Re(?![A-Za-z])|"
                         r"(?<![A-Za-z\\])Re(?![A-Za-z]))\s*(?:(?:\\left)?\((?:[^()]|\([^()]*\))*(?:\\right)?\)|\{[^{}]*\}|"
                         r"\\[A-Za-z]+|[A-Za-z]'?)")
TEX_HALF = re.compile(r"\\[td]?frac\s*(?:\{\s*1\s*\}\s*\{\s*2\s*\}|12(?!\d))|\b1\s*/\s*2\b|\b0\.5\b|½")
TEX_REL = ((re.compile(r"\\(?:leq?|leqslant)(?![A-Za-z])"), "≤"), (re.compile(r"\\(?:geq?|geqslant)(?![A-Za-z])"), "≥"),
           (re.compile(r"\\neq?(?![A-Za-z])"), "≠"), (re.compile(r"\\lt(?![A-Za-z])"), "<"),
           (re.compile(r"\\gt(?![A-Za-z])"), ">"))
TEX_VAL_RE = re.compile(r"(HALF|\b\d+)\s*(<|>|≤|≥|=|≠)\s*RE\b")
TEX_RE_VAL = re.compile(r"\bRE\s*(<|>|≤|≥|=|≠)\s*(HALF|\d+\b)")
WORD_FACTS = ((re.compile(r"\bcritical strip\b", re.I), {(">", "0"), ("<", "1")}),
              (re.compile(r"\bcritical line\b", re.I), {("=", "1/2")}),
              (re.compile(r"\bright of the critical line\b", re.I), {(">", "1/2")}))


def _val(v: str) -> str:
    return "1/2" if ("/" in v or v == "HALF") else v.strip()


def re_facts_lean(text: str) -> set[tuple[str, str]]:
    facts = {(_FLIP[m.group(2)], _val(m.group(1))) for m in LEAN_VAL_RE.finditer(text)}
    return facts | {(m.group(1), _val(m.group(2))) for m in LEAN_RE_VAL.finditer(text)}


def re_facts_text(block: str) -> set[tuple[str, str]]:
    """The real-part conditions a passage states, in its formulas or in standard words."""
    facts = re_facts_math(block)
    words = prose_text(block)
    for pattern, implied in WORD_FACTS:
        if pattern.search(words):
            facts |= implied
    return facts


def re_facts_math(block: str) -> set[tuple[str, str]]:
    """The real-part conditions a passage's formulas state."""
    facts: set[tuple[str, str]] = set()
    for seg in split_math(block):
        if seg.kind not in ("inline", "display"):
            continue
        s = TEX_RE_TERM.sub(" RE ", seg.text)
        s = TEX_HALF.sub(" HALF ", s)
        for pattern, rel in TEX_REL:
            s = pattern.sub(f" {rel} ", s)
        facts |= {(_FLIP[m.group(2)], _val(m.group(1))) for m in TEX_VAL_RE.finditer(s)}
        facts |= {(m.group(1), _val(m.group(2))) for m in TEX_RE_VAL.finditer(s)}
    return facts


def _fact(f: tuple[str, str]) -> str:
    return f"Re(s) {f[0]} {f[1]}"


MALFORMED_TAG = re.compile(r"\[\[(?!lean:)[^\]\n]{1,80}\]\]")
# the two classic slips about where the zeros are: they lie ON the critical line, inside the strip. A clause that
# says "except (possibly) on the critical line", "off the line" or "not non-vanishing" states it correctly, and a
# match never crosses a comma or a semicolon into the next clause.
_CLAUSE = r"(?:(?!\b(?:except|other than|apart from|off|outside|away from|zeros?)\b)[^.,;])"
MISSTATEMENTS = (
    (re.compile(rf"(?<!\bnot )(?<!n't )\bnon-?vanishing\b{_CLAUSE}{{0,60}}\bon the critical line\b|"
                rf"\bdoes not vanish\b{_CLAUSE}{{0,40}}\bon the critical line\b|"
                rf"\bno zeros?\b{_CLAUSE}{{0,40}}\bon the critical line\b", re.I),
     "puts the non-vanishing on the critical line; the zeros lie on it, and the non-vanishing is to its right"),
    (re.compile(rf"\bno zeros?\b{_CLAUSE}{{0,40}}\b(?:in|within|inside) (?:the|this) (?:open )?(?:critical )?strip\b"
                r"(?![^.;]{0,50}\b(?:except|other than|apart from|off the|outside the)\b)|"
                rf"\bcannot vanish\b{_CLAUSE}{{0,30}}\b(?:in|within) (?:the|this) (?:open )?(?:critical )?strip\b"
                r"(?![^.;]{0,50}\b(?:except|other than|apart from|off the|outside the)\b)|"
                rf"(?<!\bnot )\bnon-?vanishing\b{_CLAUSE}{{0,30}}\b(?:in|within|on) (?:the|this) (?:open )?(?:critical )?strip\b"
                r"(?![^.;]{0,50}\b(?:except|other than|apart from|off the|outside the)\b)", re.I),
     "says there are no zeros in the critical strip; the source puts them on the line Re(s) = 1/2 inside it"),
)
SAME_AS = re.compile(r"\b(?:the same as|same as the|as above|likewise|analogous(?:ly)? to)\b", re.I)
HAND_WAVE = re.compile(r"\b(?:bridges? (?:this|the) gap|the proof in the (?:Lean )?source)\b", re.I)


def _named(full: str, block: str) -> bool:
    """Whether a passage refers to a declaration by name: its tag; a name of two or more parts as a word or
    spelled out (EveryCharacter, "Riemann hypothesis", "Half-Plane"); a one-word name such as Strip only
    quoted or emphasized, since the plain word is ordinary prose."""
    if f"[[lean:{full}]]" in block:
        return True
    short = full.rsplit(".", 1)[-1]
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", short)
    if len(parts) >= 2:
        prose = re.sub(r"[\s-]+", " ", prose_text(block).lower())
        if re.search(rf"\b{re.escape(short)}\b", block) or " ".join(p.lower() for p in parts) in prose:
            return True
    return bool(re.search(rf"(?:\"|“|\*|\\textit\{{|\\emph\{{|\\mathrm\{{|\\text\{{){re.escape(short)}(?:\"|”|\*|\}})", block))


def _stated_by_names(name: str, after: str, texts: dict[str, str], kinds: dict[str, str], raw: dict[str, str],
                     table: dict[str, str]) -> bool:
    """A theorem whose statement is only named propositions, (h : EveryCharacter) : RiemannHypothesis, is
    stated in full by naming each of them after its label: "Assume EveryCharacter. Then the Riemann hypothesis
    holds." A title alone names nothing."""
    if kinds.get(name) not in ("theorem", "lemma"):
        return False
    head = texts.get(name, "")
    props = [table.get(t) for t in re.findall(r"[A-Za-z_][\w.']*", _conclusion(head))]
    props = [p for p in props if p and _states_a_proposition(kinds.get(p), raw.get(p, ""))]
    hyps = [table.get(h, h) for h in NAMED_HYPOTHESIS.findall(head)]
    hyps = [h for h in hyps if kinds.get(h) in ("def", "abbrev")]
    return bool(props) and all(_named(p, after) for p in props + hyps)


def _conclusion(statement: str) -> str:
    """What a theorem concludes: the type after its last top-level colon."""
    depth, last = 0, -1
    for i, ch in enumerate(statement):
        if ch in "([{⟨":
            depth += 1
        elif ch in ")]}⟩":
            depth -= 1
        elif ch == ":" and depth == 0 and statement[i + 1:i + 2] != "=":
            last = i
    return statement[last + 1:] if last >= 0 else ""


def _units(block: str) -> list[str]:
    """A paragraph, or a list split into its items (a lead line stays with the first item's paragraph)."""
    lines = block.split("\n")
    if not any(ITEM_LINE.match(line) for line in lines):
        return [block]
    units: list[str] = []
    current: list[str] = []
    for line in lines:
        if ITEM_LINE.match(line) and current:
            units.append("\n".join(current))
            current = []
        current.append(line)
    if current:
        units.append("\n".join(current))
    return units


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


# Book v4: the four beats a revised Goal section carries, as bold paragraph labels.
BEAT_LABELS = ("Setup", "Key trick", "Why it closes", "Hands on")
BEAT_HEAD = re.compile(r"^[ \t]*(?:[-*][ \t]+)?\*\*[ \t]*(Setup|Key trick|Why it closes|Hands on)[ \t]*[.:]?[ \t]*\*\*[ \t]*[.:]?[ \t]*",
                       re.I | re.M)
BEAT_MIN_WORDS = 8
V4_PROBLEM = "book v4: "  # how every book-v4 problem starts (a version stored with one is never shown: store.REPLY_PROBLEMS)


def chapter_beats(goal_md: str) -> dict[str, str]:
    """The four beats of a book-v4 Goal section: label -> its paragraph (to the next beat or blank line). The first
    paragraph of each label counts."""
    canon = {b.lower(): b for b in BEAT_LABELS}
    heads = list(BEAT_HEAD.finditer(goal_md or ""))
    out: dict[str, str] = {}
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(goal_md)
        body = goal_md[h.end():end]
        blank = re.search(r"\n[ \t]*\n", body)
        if blank:
            body = body[:blank.start()]
        out.setdefault(canon[" ".join(h.group(1).lower().split())], body.strip())
    return out


def beats_problems(goal_md: str) -> list[str]:
    """What a book-v4 chapter's Goal section must have: the four beats, in order, each saying something."""
    found = chapter_beats(goal_md)
    missing = [b for b in BEAT_LABELS if b not in found]
    if missing:
        return [f"{V4_PROBLEM}the Goal section has no **{missing[0]}.** paragraph: it needs four short paragraphs "
                f"labelled {', '.join(f'**{b}.**' for b in BEAT_LABELS)}, in this order"]
    out = []
    if [b for b in found if b in BEAT_LABELS] != list(BEAT_LABELS):
        out.append(f"{V4_PROBLEM}the Goal section's beats must come in this order: {', '.join(BEAT_LABELS)}")
    for b in BEAT_LABELS:
        n = len(prose_text(TAG.sub(" ", found[b])).split())
        if n < BEAT_MIN_WORDS:
            out.append(f"{V4_PROBLEM}the **{b}.** paragraph says too little ({n} words)")
    return out


STATUS_RANK = {"exact": 0, "named": 1, "related": 2}


def overclaims(said: str, best: str) -> bool:
    """Whether a clause claims more than the strongest anchor allows: "states" needs an exact anchor, "the archive's
    version" a named or exact one; a weaker word than the best is always honest (one anchor may be named where
    another is exact)."""
    return STATUS_RANK.get(said, 2) < STATUS_RANK.get(best, 2)


def milestone_wording(md: str) -> list[tuple[int, str]]:
    """(milestone, the status its clause claims) for each milestone named with a status word in the same clause: the
    clause is the text between the nearest delimiters (, ; . : and the start or end) around the mention."""
    text = prose_text(md)
    out: list[tuple[int, str]] = []
    for m in MILESTONE_REF.finditer(text):
        start = max(text.rfind(c, 0, m.start()) for c in ",;.:") + 1
        ends = [i for i in (text.find(c, m.end()) for c in ",;.:") if i >= 0]
        clause = text[start:min(ends) if ends else len(text)]
        claimed = [status for status, rx in STATUS_PHRASES if rx.search(clause)]
        if len(claimed) == 1:
            out += [(int(x), claimed[0]) for x in re.findall(r"\d{1,2}", m.group(1))]
    return out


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

    # fidelity: what each paragraph or list item claims about the declarations it cites, against what they
    # state (a theorem's statement, before its proof; a definition's whole text, which is its meaning)
    texts = {**{m.name: _statement(m.kind, m.text) for m in bundle.mathlib},
             **{d.name: _statement(d.kind, d.text) for d in bundle.decls}}
    numbered = {f"{m.group(1).lower()} {m.group(2)}": b for _, b in _statement_units(doc) if (m := LABEL_NUMBER.match(b))}
    for block in (unit for b in blocks(md) for unit in _units(b)):
        tagged = [texts[t] for t in TAG.findall(block) if t in texts]
        if not tagged:
            continue
        words = prose_text(block)
        tex = " ".join(s.text for s in split_math(block) if s.kind in ("inline", "display"))
        # a statement the block refers to by its number ("by Theorem 3, whose character is primitive") is cited
        # too: the hypotheses of the declaration that statement tags count for this block
        cited = tagged + [texts[t] for ref in _referenced(block, numbered) for t in TAG.findall(ref) if t in texts]
        for word, said, lean in HYPOTHESIS_WORDS:
            if re.search(said, words, re.I) and not any(re.search(lean, x) for x in cited):
                rep.problems.append(f"{excerpt(block, 60)!r} says {word!r}, but no declaration it cites has that hypothesis "
                                    "in its Lean statement")
        if (EQUIV_PROSE.search(words) or EQUIV_TEX.search(tex)) and not any(EQUIV_LEAN.search(x) for x in tagged):
            rep.problems.append(f"{excerpt(block, 60)!r} claims an equivalence, but the Lean it cites proves only an "
                                "implication")
    kinds = {**{m.name: m.kind for m in bundle.mathlib}, **{d.name: d.kind for d in bundle.decls}}
    raw = {**{m.name: m.text for m in bundle.mathlib}, **{d.name: d.text for d in bundle.decls}}
    table = resolver(bundle)
    prev: set[tuple[str, str]] = set()
    units = _statement_units(doc)
    labelled = {f"{m.group(1).lower()} {m.group(2)}": b for _, b in units if (m := LABEL_NUMBER.match(b))}
    for label, block in units:
        have = re_facts_text(block)
        if SAME_AS.search(prose_text(block)):  # "the same as the statement above, but for primitive χ"
            have |= prev
        prev = have
        stated = TAG.search(block)
        if stated and _states_a_proposition(kinds.get(stated.group(1)), raw.get(stated.group(1), "")):
            name = stated.group(1)
            need = re_facts_lean(texts[name])
            allowed = set(need)
            if kinds.get(name) in ("theorem", "lemma"):
                head = texts[name]
                # a conclusion that is a named Prop (`: Strip`) is stated by its conditions unless it is named;
                # stating the content of a named conclusion or hypothesis is always allowed
                for token in dict.fromkeys(re.findall(r"[A-Za-z_][\w.']*", _conclusion(head))):
                    full = table.get(token)
                    if full and full != name and _states_a_proposition(kinds.get(full), raw.get(full, "")):
                        allowed |= re_facts_lean(texts[full])
                        if not _named(full, block):
                            need |= re_facts_lean(texts[full])
                for short in NAMED_HYPOTHESIS.findall(head):
                    full = table.get(short, short)
                    if full in texts and _states_a_proposition(kinds.get(full), raw.get(full, "")):
                        allowed |= re_facts_lean(texts[full])
            missing = need - have
            if missing:
                rep.problems.append(f"the statement of {name} in {excerpt(block, 40)!r} leaves out "
                                    f"{', '.join(sorted(_fact(f) for f in missing))}, which its Lean statement has")
            allowed |= {f for x in TAG.findall(block) if x in texts and x != name for f in re_facts_lean(texts[x])}
            extra = re_facts_math(block) - allowed
            if extra:
                rep.problems.append(f"the statement of {name} in {excerpt(block, 40)!r} adds "
                                    f"{', '.join(sorted(_fact(f) for f in extra))}, which neither its Lean statement nor "
                                    "anything it cites has")
        if label == "item":
            continue
        m = LABEL.match(block)
        assert m is not None
        after = block[m.end():]
        body = TAG.sub(" ", after)
        has_math = any(s.kind in ("inline", "display") for s in split_math(body))
        if not has_math and len(prose_text(body).split()) < STATEMENT_MIN_WORDS and \
                not (stated and _stated_by_names(stated.group(1), after, texts, kinds, raw, table)):
            rep.problems.append(f"the {m.group(1)} block {excerpt(block, 50)!r} names its result without stating it: "
                                "state it in words and symbols")
        for tag in TAG.findall(block):
            if kinds.get(tag) not in ("theorem", "lemma"):
                continue
            for short in NAMED_HYPOTHESIS.findall(texts.get(tag, "")):
                prop = table.get(short, short)  # (h : HalfPlane) inside namespace Claim is Claim.HalfPlane
                # a hypothesis is a named Prop: `(φ : Mero)` with `abbrev Mero : Type` is a type ascription
                if not (kinds.get(prop) in ("def", "abbrev") and _states_a_proposition(kinds.get(prop), raw.get(prop, ""))):
                    continue
                # named here, or in the block this one refers back to ("the same hypotheses as Theorem 4")
                if _named(prop, block) or any(_named(prop, ref) for ref in _referenced(block, labelled)):
                    continue
                rep.problems.append(f"the statement of {tag} drops its hypothesis {prop}: say 'Assume "
                                    f"{prop.rsplit('.', 1)[-1]}' and cite [[lean:{prop}]]")
        tex = " ".join(s.text for s in split_math(block) if s.kind in ("inline", "display"))
        cited = [texts[x] for x in TAG.findall(block) if x in texts]
        if any("Gammaℝ" in x for x in cited) and PLAIN_GAMMA.search(tex) and not REAL_GAMMA.search(tex):
            rep.problems.append(f"{excerpt(block, 50)!r} writes Γ where the Lean it cites uses Γ_ℝ (Mathlib's Gammaℝ)")
    for bad in sorted(set(MALFORMED_TAG.findall(md)))[:6]:
        rep.problems.append(f"{bad} is not a tag the reader can open: write [[lean:Name]] with a name from the source")
    for block in blocks(md):
        for pattern, why in MISSTATEMENTS:
            if pattern.search(prose_text(block)):
                rep.problems.append(f"{excerpt(block, 50)!r} {why}")
    proof = dict(doc.sections).get(SECTIONS[3], "")
    for block in blocks(proof):
        if HAND_WAVE.search(prose_text(block)):
            rep.problems.append(f"{excerpt(block, 60)!r} defers to the source instead of giving the step: "
                                "write the step the Lean takes, or leave the claim out")
    if bundle.remark is not None:  # book v3: the chapter's claims about the author's remark
        listed = {m["n"] for m in bundle.remark.get("milestones") or []}
        for m in MILESTONE_REF.finditer(prose_text(md)):
            for n in (int(x) for x in re.findall(r"\d{1,2}", m.group(1))):
                if n not in listed:
                    rep.problems.append(f"the chapter names milestone {n} of the note, which this chapter's Lean does not "
                                        f"carry (listed: {', '.join(str(k) for k in sorted(listed)) or 'none'})")
        hit = NOTE_NAMES.search(md)
        if hit:
            rep.problems.append(f"{hit.group(0)!r} comes from the note's other pages: the book never repeats them")
        here = {m["n"]: m["status"] for m in bundle.remark.get("milestones") or []}
        for n, said in milestone_wording(md):
            if n in here and overclaims(said, here[n]):
                rep.problems.append(f"milestone {n} is worded as {said}, but this chapter's Lean is at most {here[n]} for "
                                    f"it: say \"{WORDING[here[n]]}\"")
    if any(TRIVIAL_LEAN.search(x) for x in texts.values()):
        for block in blocks(md):
            if TRIVIAL_WRONG.search(prose_text(block)) or any(TRIVIAL_WRONG.search(s.text) for s in split_math(block)
                                                             if s.kind in ("inline", "display")):
                rep.problems.append(f"{excerpt(block, 60)!r} writes the trivial zeros as -2n; the source has -2(n+1) "
                                    "for n in N (so 0 is not one)")
                break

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
