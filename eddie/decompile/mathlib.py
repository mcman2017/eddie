"""Pinned Mathlib declarations for the decompiler: their exact statements and docstrings.

The archive's statements are written against Mathlib (`RiemannHypothesis`, `riemannZeta`,
`DirichletCharacter.LFunction`, ...), and Mathlib is not part of the index. `eddie.cli decompile
mathlib-fetch` downloads a few Mathlib folders at the revision the archive's `lake-manifest.json`
pins (into the git-ignored `data/raw/mathlib-refs/<rev>/`), and `build_refs` parses them with
Eddie's own Lean parser into `refs.json`: name -> kind, docstring, statement (the full text for
definitions, which *are* their meaning; the signature only for theorems).

Nothing here touches the network; the fetch lives in `eddie.ingest.fetch`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from eddie.ingest.lean_parser import parse_source

REFS_FILE = "refs.json"
# the folders a Dirichlet-L-function / zeta proof leans on
PREFIXES = (
    "Mathlib/NumberTheory/LSeries/",
    "Mathlib/NumberTheory/DirichletCharacter/",
    "Mathlib/NumberTheory/MulChar/",
    "Mathlib/NumberTheory/EulerProduct/",
    "Mathlib/NumberTheory/Harmonic/",
    "Mathlib/Analysis/SpecialFunctions/Gamma/",
)
DEF_KINDS = frozenset({"def", "abbrev", "structure", "class", "inductive", "opaque"})
DEF_TEXT_CAP = 1_200
DOC_CAP = 600
# names too basic to be worth a reader's attention, even when Mathlib defines them
STOP = frozenset({"Nat", "Int", "Real", "Complex", "NeZero", "Prop", "Type", "Set", "Finset", "Function", "Or", "And",
                  "Not", "Eq", "Ne", "True", "False", "id", "Fin", "List", "Option"})


def refs_root(data_dir: Path) -> Path:
    return Path(data_dir) / "raw" / "mathlib-refs"


def pinned_rev(lean_root: Path) -> str | None:
    """The Mathlib revision the archive's lake-manifest.json pins."""
    try:
        manifest = json.loads((Path(lean_root) / "lake-manifest.json").read_text())
    except (OSError, ValueError):
        return None
    for pkg in manifest.get("packages", []):
        if pkg.get("name") == "mathlib" and isinstance(pkg.get("rev"), str):
            return pkg["rev"]
    return None


def build_refs(src_root: Path, out: Path, *, rev: str) -> dict[str, Any]:
    """Parse every .lean file under `src_root` (an extracted Mathlib subset) into `out`."""
    entries: dict[str, dict[str, Any]] = {}
    files = 0
    for path in sorted(Path(src_root).rglob("*.lean")):
        rel = path.relative_to(src_root).as_posix()
        data = path.read_bytes()
        rec = parse_source(rel, data)
        files += 1
        text = data.decode("utf-8", "replace")
        for d in rec.decls:
            if not d.full_name or d.kind in ("example", "instance") or "private" in d.modifiers:
                continue
            if d.kind in DEF_KINDS and d.start_char >= 0:
                body = text[d.start_char:d.end_char].strip()
                stmt = body if len(body) <= DEF_TEXT_CAP else d.signature + " := …"
            else:
                stmt = d.signature
            entries[d.full_name] = {
                "name": d.full_name, "kind": d.kind, "path": rel, "line": d.start_line,
                "doc": (d.docstring or "").strip()[:DOC_CAP] or None, "text": stmt,
            }
    payload = {"rev": rev, "files": files, "entries": entries}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False))
    tmp.replace(out)
    return {"rev": rev, "files": files, "decls": len(entries)}


class MathlibIndex:
    def __init__(self, rev: str, entries: dict[str, dict[str, Any]]) -> None:
        self.rev = rev
        self.entries = entries
        self.by_last: dict[str, list[str]] = {}
        for name in entries:
            self.by_last.setdefault(name.rsplit(".", 1)[-1], []).append(name)

    @classmethod
    def load(cls, data_dir: Path, rev: str | None = None) -> MathlibIndex | None:
        root = refs_root(data_dir)
        candidates = [root / rev / REFS_FILE] if rev else sorted(root.glob(f"*/{REFS_FILE}"))
        for path in candidates:
            if path.is_file():
                payload = json.loads(path.read_text())
                return cls(payload["rev"], payload["entries"])
        return None

    def lookup(self, ident: str, *, opens: list[str] | tuple[str, ...] = ()) -> dict[str, Any] | None:
        """The Mathlib declaration an identifier in Lean text most likely names (None if unsure).

        `χ.IsPrimitive` is tried as written, then without its leading parts; a bare name is
        accepted when exactly one declaration ends with it, or when an `open` namespace in scope
        decides between several."""
        if ident in self.entries:
            return None if ident in STOP else self.entries[ident]
        parts = ident.split(".")
        for i in range(len(parts)):
            suffix = ".".join(parts[i:])
            if suffix in STOP or ("." not in suffix and len(suffix) < 6):  # `ext`, `comp`: too generic to guess
                continue
            if suffix in self.entries:
                return self.entries[suffix]
            names = [n for n in self.by_last.get(parts[-1], []) if n == suffix or n.endswith("." + suffix)]
            if len(names) == 1:
                return self.entries[names[0]]
            scoped = [n for n in names if any(n == f"{ns}.{suffix}" for ns in opens)]
            if len(scoped) == 1:
                return self.entries[scoped[0]]
        return None
