# Eddie

**Eddie is a Lean decompiler built on Meta's `muse-ember-1.0`. It turns a machine-checked proof that no person can read into a book that a person can read.**

**Demo video:** [A Fistful of Tokens](https://youtu.be/9B6k-gP0Vqo) (2 min) · **Ember spend:** $8.48 of the contest's $10 limit, 4,306 calls, 0 anomalous · **Proof of usage:** [`exports/eddie_ember_telemetry.json`](exports/eddie_ember_telemetry.json)

The live demo ran in the Blue Sail Technologies hybrid cloud / AI frontier sandbox and enterprise testing environment and is now offline. The demo video and the telemetry export are linked above, and the section "Run it locally" below starts it on your own machine.

## The problem

In November 2026 a Lean 4 proof of the Riemann Hypothesis was released: 175,187 files, 17.4 million lines, 1,065,486 declarations. The Lean kernel checked it, but it is far too large to read: at one file a minute that would be 121 days without sleep. A proof nobody can read teaches us nothing.

## What Eddie makes

Eddie does not re-prove or re-compile the archive. It *decompiles* it:

- **A proof in 20 steps:** the whole argument on one page. Each step has a key formula taken from the Lean, a figure, and four beats (setup, key trick, why it closes, what it hands on).
- **A 20-chapter book:** each chapter is a human proof written from the Lean source, with an item-by-item audit beside it.
- **Three interactive maps:** ζ's critical strip in 3D, a dependency wheel from the final theorem down to single declarations, and the main line of the proof.

## How it uses Ember

Four "brain regions" on one model. Every call names its region, its reasoning effort and its output cap.

- **R1** reads a declaration and says in plain English what it states. It also writes the scripts that draw it.
- **R2** looks at each drawing, with vision, and accepts or rejects it with reasons.
- **R3** audits each chapter and each explanation against the Lean, item by item.
- **R4** writes the chapters and the 20 steps from the Lean source.

## What Ember read

A local index parsed all 175,187 files and ranked what deserved a model's attention. Ember then read 79,014 declarations from 26,866 of those files (15%):

- R1 read 78,393 declarations, in 26,622 files.
- R4 wrote the book from the Lean source, proofs included, of 1,762 declarations in 1,062 files. R3 audited every chapter against the same source and found all 20 faithful. R1 had also read 1,141 of those declarations.
- R3 audited 194 plain-English explanations: 185 accepted, 9 rejected.
- R1 drew and R2 judged 189 figures: 79 accepted, 110 rejected, every rejection kept.

All four regions worked on every one of the 20 chapters. Down at single declarations, 33 of them (from 31 files) passed through all four: R1 read it and drew it, R2 judged the drawing, R3 audited its explanation, and R4 wrote the book from its source. These are counts by declaration: a file counts when Ember read at least one declaration in it.

## What it cost

$8.48 of Ember in total, under the contest's $10 limit: 4,306 calls, none anomalous. A spend governor reserves an upper bound on each call's cost in a ledger before the call is sent, holds a hard lifetime cap, and runs live work in $0.10 batches. The repository holds one telemetry row per billed call.

## The details

The archive was released on 2026-11-20: 175,187 `.lean` files, 17.4M lines and 1,065,486 declarations, checked by the Lean kernel. What Eddie makes of it, in more detail:

| You get | What it is |
|---|---|
| **Proof in 20 Steps** | The whole argument on one page. Each step has a key formula taken from the Lean, a figure, and four beats: setup, key trick, why it closes, what it hands on. Each of the 181 Lean names on the page opens to a plain-English explanation that R3 audited against the Lean statement. |
| **A 20-chapter book** | Each chapter is a human proof written from the Lean source, with R3's item-by-item audit beside it. R3 found all 20 chapters, the main line and the summary faithful to the Lean. |
| **Three maps** | A 3D critical strip that morphs between ζ and the proof's own dependency wave, a dependency wheel from `Main` down to single declarations (78,393 of them carry a plain-English reading), and the main line: the results that carry the proof, joined by exact reference paths in the Lean. |

### Four brain regions, one model

Every model call goes to `muse-ember-1.0` with an explicit region, an explicit reasoning effort and an explicit output cap. The region decides what a call may do and how hard it may think.

| Region | Effort | Job | Calls | Spend |
|---|---|---|---|---|
| **R1 Salience Cartographer** | low to read, medium and high to draw | Says in plain words what a declaration states (78,393 glosses), and writes the script that draws it. | 3,571 | $5.80 |
| **R2 Sensory Critic** | medium, with vision | Looks at each rendered figure and accepts or rejects it, with reasons (79 accepted, 110 rejected). | 192 | $0.16 |
| **R3 Workspace Arbiter** | high and xhigh | Audits every explanation, every chapter and the summary against the Lean, item by item, with citations. | 313 | $1.14 |
| **R4 Consolidator** | high | Writes the chapters, the main line and the 20 steps from the Lean source. | 230 | $1.38 |

The regions check each other, in this order:

1. **R1 reads.** A $0.0001 index picks what is worth reading: of 1,065,486 declarations, the 5,523 chokepoint theorems that 100 or more others depend on, and everything the 20-step page links to. Then R1 read outward from `Main`, nearest first, for a last $4.96: 72,448 more declarations. Now 99.8% of the live declarations within 11 steps of `Main` have a reading, and half of those 12 steps away. R1 reads statements, never proof bodies, so where a statement only names a condition, the reading says so.
2. **R1 draws, R2 looks.** For a statement that can be drawn, R1 writes a numpy, mpmath and matplotlib script, a sandbox with no network runs it, and R2 looks at the image. A rejection goes back to R1 with R2's reasons, and every rejected render is kept.
3. **R4 writes.** Each chapter, the main line and the 20 steps are written from bundles of the Lean source itself. A reply is shown only if it passes $0.0001 checks: every formula renders in KaTeX, every `[[lean:Name]]` tag names a declaration in the source it was given, and every hypothesis and exception of a tagged statement is there.
4. **R3 audits.** R3 reads each text against the Lean at high or xhigh effort. A finding sends the text back for a fix round, and the fix is audited again. A revision never replaces a version with a better audit.

The parser and index run locally (the whole archive in about 22 s), and so do the proof cone and its dominator tree, the ζ terrain, the checks, the sandbox and the explorer.

### The spend governor, and proof of usage

Spend above $10 disqualifies an entry, and a dashboard alert does not stop traffic. So every call passes through a governor that can refuse it before a socket opens.

| Lock | What it does |
|---|---|
| **Reserve, then send** | An upper bound on the call's cost is reserved in a SQLite ledger (WAL, `BEGIN IMMEDIATE`) before any I/O, and settled to the billed amount after. An anomalous reply charges the full reservation and trips a breaker that only a person can reset. |
| **Lifetime cap $9.00** | Committed spend plus the context-window worst case of every call in flight must stay under it, so it holds even if an estimate were wrong. |
| **Rolling 24 h cap $2.00** | No day can spend more, whatever the phase budgets say, unless the operator types a dated confirmation for that one day. That happened once: $5.50 on the last day, for the pass that read outward from `Main`. |
| **$0.10 micro-batches** | One process may spend at most $0.10. A driver runs live work as a chain of such batches. After each one it checks that the ledger moved by no more than $0.10, that no call was anomalous and that every stored row matches a billed call. Only then does it start the next. A violation trips the kill switch. |
| **Explicit parameters** | A call without a region, an effort and `max_output_tokens`, or with `effort="none"`, never leaves the process. Input above 190,000 tokens is refused, because Ember bills a request above 200,000 at three times the rate. |

The final total in the ledger is **$8.480960** over 4,306 calls, none of them anomalous. The last two days of live work ran as 72 micro-batches that spent $5.930055 between them; the largest was $0.097722. Sixty-one ended at their $0.10 cap, and the next batch started only after the ledger and the audits had been checked. Three calls in the last pass met an HTTP 502 from the provider: the governor charged each one's full reservation ($0.011947 in all) rather than assume it was free, and the driver stopped until the stop had been checked. Twice a quality breaker stopped a run (chapters that failed their checks, a summary that failed twice), and a person decided before it went on.

Proof of usage is [`exports/eddie_ember_telemetry.json`](exports/eddie_ember_telemetry.json): one row per billed call with its response id, region, effort, token counts, cost and running total. `python -m eddie.cli budget status` prints the same ledger, and `run-ember audit` checks every model-written row in the databases against it. The tests are offline by construction: the harness blocks every non-loopback socket and refuses to open the real ledger or key.

### Run it locally

```bash
uv sync && uv run pytest                                         # the offline suite
uv run python scripts/fetch_riemann_archive.py --sample          # a synthetic mini tree
uv run python -m eddie.cli index build --src data/sample/tree
uv run python -m eddie.cli llm ping --region R1.triage --effort minimal --max-output-tokens 16   # one governed call, mock backend
make dev                                                         # API on 127.0.0.1:8765, UI on :5173
```

The real archive, the maps and a mock rehearsal of the pipeline need no model call either: `scripts/fetch_riemann_archive.py --p0 --pdf`, then `make index cone landscape mainline figures crosswalk` and `make rehearse`. Live calls need a key that only the operator's CLI ever sees (`scripts/ember-live.sh`). No container gets the key or the ledger.

### Layout

| Path | What |
|---|---|
| `eddie/llm/` | The governor, the ledger, pricing, and the one transport that may call Ember |
| `eddie/ingest/`, `eddie/planner/` | Lean parser and index, reference graph, proof cone, chapters, main line, the ζ terrain and the proof wave |
| `eddie/pipeline/` | `run-ember` (the four regions and the figure loop) and the micro-batch driver |
| `eddie/decompile/` | The Lean-to-human decompiler: source bundles, prompts, checks, R3 audits, the 20-step summary |
| `eddie/sandbox/`, `eddie/api/`, `web/` | The script sandbox, the read-only API, the React and Three.js explorer |
| `tests/`, `scripts/`, `k8s/` | The offline suite, the fetcher and the visual checks, keyless read-only manifests |

### Data and licensing

Eddie's code is MIT-licensed and was written from scratch for this hackathon. The Lean archive and companion PDFs are third-party material. They are downloaded locally into `data/`, never committed and never redistributed; `.gitignore` and a pre-commit hygiene check enforce this. Eddie shows statements from the archive, never proof bodies. Test fixtures are synthetic Lean written for this repository.

The tour's narration is synthesized with [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) (Apache-2.0) through `kokoro-onnx` (MIT), on a local CPU; its phonemizer (GPL-3) is a build-time tool that Eddie never imports or ships.
