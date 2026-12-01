// Typed client for Eddie's read-only API. Nothing here can trigger a paid model call.

export interface BudgetSnapshot {
  available: boolean;
  lifetime_cap_usd?: number;
  committed_usd?: number;
  inflight_worst_case_usd?: number;
  headroom_usd?: number;
  daily_cap_usd?: number;
  daily_committed_usd?: number;
  breaker?: { state: string; reason: string | null };
  kill_switch?: boolean;
  /** billable calls in the ledger, by the state they ended in (settled is a completed, charged call) */
  calls_by_state?: Record<string, number>;
  anomalous_calls?: number;
}

export type Tier = "foundations" | "machinery" | "bottleneck" | "main";

/** Net reference flow between two pillars: `to` builds on `from`. */
export interface PillarFlow {
  from: number;
  to: number;
  net: number;
  forward: number;
  backward: number;
}

/** How closely the Lean carries one of the 20 milestones of the author's remark (alpo.ge/remark.pdf): a statement
 * says it (exact), declarations are named for it (named), related machinery (related), or nothing / unused. */
export type RemarkStatus = "exact" | "named" | "related" | "not named" | "outside the cone";

/** One of the remark's milestones as one chapter's Lean carries it (the crosswalk, checked against live declarations). */
export interface RemarkHere {
  n: number;
  title: string;
  status: RemarkStatus;
  gist: string;
  anchors: { name: string; id: number; status: RemarkStatus; gloss: string }[];
}

/** The remark crosswalk as the summary page shows it: our paraphrase, never the note's own words. */
export interface Crosswalk {
  source: { author: string; title: string; url: string; sha256: string; date: string; pages: number } | null;
  idea: string;
  chain_line: string;
  status_words: Record<string, string>;
  sha: string;
  milestones: {
    n: number;
    date: string;
    title: string;
    gist: string;
    tex: string;
    status: RemarkStatus;
    absent: string | null;
    chapters: number[];
    anchors: { name: string; id: number; chapter: number; slug: string; status: RemarkStatus; gloss: string }[];
  }[];
}

export interface PillarSummary {
  id: number;
  slug: string;
  title: string;
  subtitle: string | null;
  category: string;
  ord: number;
  /** Position in the proof's flow, 0 = most foundational; `chapter` is flow_ord + 1. */
  flow_ord: number;
  chapter: number;
  tier: Tier;
  ref_in: number;
  ref_out: number;
  live: number;
  dead: number;
  decls: number;
  modules: number;
  node_id: number;
  head: { id: number | null; full_name: string | null };
  timeline: { number: number; phrase: string }[];
  /** the remark's milestones this chapter's Lean carries, checked against live declarations */
  remark?: { n: number; status: RemarkStatus; title: string }[];
}

export interface Overview {
  archive: { files: number; decls: number; live: number; dead: number; named: number; dead_named: number; dead_pct: number; sorry: number };
  cone: { edges: number; live_edges: number; max_depth: number; agreement: { precision?: number; recall?: number } };
  roots: { id: number; full_name: string }[];
  pillars: PillarSummary[];
  cross_pillar_edges: { source: number; target: number; weight: number }[];
  pillar_flows: PillarFlow[];
  flow: { forward_pct: number; method: string | null };
  featured: { decl_id: number; full_name: string; kinds: string[]; statuses: string[] }[];
  artifact_sources?: Record<string, number>;
  plan: null | {
    plan_hash: string;
    planned_usd: number;
    totals: { tier2: { decls: number }; tier3: { milestones: number } };
  };
}

export interface MapChild {
  id: number | string;
  kind: "root" | "pillar" | "dir" | "group" | "module" | "decl";
  pillar_id?: number | null;
  label: string;
  path?: string;
  decls: number;
  live: number;
  dead: number;
  modules?: number;
  verified?: number;
  triaged?: number;
  // the wheel's ring: chokepoint theorems in this part (theorems that 100 or more declarations depend on),
  // and how many of them Ember has read (a gloss, an audited explanation or a verified figure)
  choke?: number;
  choke_read?: number;
  top_decl_id?: number | null;
  // decl leaves only
  decl_id?: number;
  decl_kind?: string;
  full_name?: string | null;
  score?: number;
  status?: "verified" | "triaged" | "live" | "dead";
  is_root?: number;
}

export interface MapPage {
  node: MapChild & { id: number };
  breadcrumb: { id: number; label: string; kind: string }[];
  children: MapChild[];
  more: null | { count: number; live: number; decls: number };
}

export interface Witness {
  id: number;
  kind: "plot" | "audio" | "spectrogram" | "animation" | "data";
  title: string | null;
  status: "pending" | "verified" | "rejected";
  url: string;
  defects: string[];
  supersedes_id: number | null;
  pair_id: number | null;
  source: string;
  critic_verdict: Record<string, unknown> | null;
  python_source: string | null;
  qc: Record<string, unknown> | null;
  bytes: number | null;
  /** schema 2: which R1 attempt drew it, and how it relates to the declaration */
  attempt?: number | null;
  origin?: string | null;
  caption?: string | null;
  relation?: "special_case_check" | "numerical_illustration" | "analogy" | null;
  call_id?: string | null;
  response_id?: string | null;
}

/** The receipt of one model call (a display copy; the ledger is the source of truth). */
export interface Receipt {
  call_id: string;
  backend: string;
  region: string;
  effort: string;
  response_id: string | null;
  status: string | null;
  input_tokens: number;
  cached_tokens: number;
  output_tokens: number;
  reasoning_tokens: number;
  cost_usd: number;
  shadow_usd: number;
  latency_ms: number | null;
}

export interface Attempt {
  attempt: number;
  origin: string;
  effort: string | null;
  outcome: string;
  title: string | null;
  caption: string | null;
  relation: string | null;
  critique: string[] | null;
  witness_id: number | null;
  source: string;
  call_id: string | null;
  response_id: string | null;
}

export interface Citation {
  decl: string;
  module: string;
  path: string;
  start_line: number;
  end_line: number;
}

export interface ArbiterNotes {
  verdict: "faithful" | "needs_fix" | "unfaithful";
  hypotheses: { name: string; plain_english: string }[];
  caveats: string[];
  confidence: string;
  reasoning_summary?: string[];
}

/** The demo film: local (the API streams the MP4) or youtube (an embed), or nothing at all. */
export interface DemoVideoMeta {
  available: boolean;
  mode?: "local" | "youtube";
  title?: string;
  duration_s?: number | null;
  duration_label?: string | null;
  width?: number | null;
  height?: number | null;
  cut?: "draft" | "final";
  poster?: boolean;
  poster_src?: string | null;
  src?: string;
  embed_src?: string;
  watch_url?: string;
  youtube_id?: string;
  external?: boolean;
}

export interface DeclDetail {
  id: number;
  kind: string;
  full_name: string | null;
  signature: string;
  docstring: string | null;
  context: string | null;
  citation: { module: string; path: string; start_line: number; end_line: number };
  metrics: {
    live: boolean;
    depth: number;
    dom_mass: number;
    dominator: string | null;
    dominator_id: number | null;
    score: number;
    fan_in: number;
    fan_out: number;
    pillar_rank: number | null;
    is_root: boolean;
  };
  pillar: { id: number; title: string; slug: string };
  node_id: number | null;
  status: "verified" | "triaged" | "live" | "dead";
  triage: {
    gloss: string;
    source: string;
    role?: string | null;
    area?: string | null;
    visualizability?: number | null;
    visual_hint?: string | null;
    call_id?: string | null;
  } | null;
  intuition: {
    intuition_md: string;
    verdict: string;
    source: string;
    arbiter_notes?: ArbiterNotes | null;
    citation?: Citation[] | null;
    call_id?: string | null;
  } | null;
  witnesses: Witness[];
  /** verified Ember figures drawn for a step of the 20-step summary (never in `witnesses`), with R3's caption check */
  step_figures?: (Witness & { for_step: number; r3: { verdict: string; reasons: string[] | null; source: string } | null })[];
  reviews: Review[];
  attempts?: Attempt[];
  receipts?: Record<string, Receipt>;
  /** false where the archive is not on disk (the public deployment): proof bodies are not served */
  source_available?: boolean;
  planned: { tier: number; kind: string; scheduled_day: string | null; status: string } | null;
}

export interface Review {
  region: string;
  verdict: string;
  reasons: string[];
  source: string;
  witness_id: number | null;
  call_id?: string | null;
  response_id?: string | null;
}

export interface ChapterNeighbour {
  slug: string;
  title: string;
  chapter: number;
  net: number;
}

export interface ChapterTheorem {
  id: number;
  kind: string;
  full_name: string;
  signature: string;
  dom_mass: number;
  dom_share: number;
  status: "verified" | "triaged" | "live" | "dead";
}

export interface ChapterSummary {
  pillar_id: number;
  slug: string;
  title: string;
  tier: Tier;
  tier_label: string;
  chapter: number;
  chapters: number;
  modules: number;
  live: number;
  dead: number;
  net: number;
  ref_in: number;
  ref_out: number;
  remark_steps: { number: number; phrase: string }[];
  /** the remark's milestones this chapter's Lean carries ([] when none: then nothing is shown) */
  remark?: RemarkHere[];
  prev: string | null;
  next: string | null;
  /** Who wrote the chapter text: "seed" is a $0 structural stub, never model output. */
  source: string | null;
  badge: string | null;
  node_id: number | null;
  verified_witnesses: number;
  /** A decompiled proof chapter passed every check (shown only where the API serves one). */
  has_proof?: boolean;
  /** Who wrote the shown proof chapter: Ember, or a $0 gemma4 or mock draft (never presented as Ember). */
  proof_source?: ProofSource | null;
  audit_verdict?: AuditVerdict | null;
  has_example?: boolean;
}

export type ProofSource = "ember" | "gemma4" | "mock";
export type AuditVerdict = "faithful" | "needs_fix" | "unfaithful";

/** Who wrote a proof-side text, with the ledger ids and the call's receipt. */
export interface WrittenBy {
  source: ProofSource;
  model: string | null;
  call_id: string | null;
  response_id: string | null;
  created_at: number | null;
  receipt: Receipt | null;
}

/** R3's rigor audit of exactly one chapter version. */
export interface ProofAudit {
  verdict: AuditVerdict | null;
  round: number;
  notes_md: string;
  items: { ref: string; verdict: AuditVerdict; note: string }[];
  chapter_version: number;
  written_by: WrittenBy | null;
}

/** A worked example for one chapter version: its numbers were checked against values Eddie computed. */
export interface ProofExample {
  title: string | null;
  md: string;
  stats: Record<string, number | string>;
  written_by: WrittenBy | null;
}

export interface SummaryStep {
  step: number;
  chapter: number;
  slug: string;
  title: string;
  full_title: string;
  tier: Tier;
  act: string | null;
  text_md: string | null;
  headline: string | null;
  uses: { chapter: number; slug: string }[];
  has_proof: boolean;
  proof_source: ProofSource | null;
  verified_witnesses: number;
  audit: { verdict: AuditVerdict | null; source: ProofSource } | null;
  has_example: boolean;
  gate: { decl_id: number; full_name: string; r3_verdict: string | null } | null;
  /** the figure the step shows: drawn for it (R1, verified by R2, caption checked by R3), else its chapter's newest
   * verified Ember witness; never a seed one */
  figure: (Witness & { for_step: boolean; r3: { verdict: string; reasons: string | null; source: string } | null }) | null;
  /** R3 fix rounds behind the shown chapter version */
  fix_rounds: number;
  /** book v3: the step's intuition and its key formula (the summary's), and the remark's milestones it carries */
  intuition_md?: string | null;
  key_tex?: string | null;
  key_ref?: string | null;
  remark?: RemarkHere[];
  /** book v4: the step in four beats (what it starts from, the idea that makes it work, why that gives the result,
   * what it hands on), and the chapters it hands to (only chapters the cone says build on this one) */
  setup_md?: string | null;
  trick_md?: string | null;
  closes_md?: string | null;
  hands_md?: string | null;
  hands?: { chapter: number; slug: string }[];
}

/** R3's audit of the summary itself: one bullet per step, the arc and the outlook. */
export interface SummaryReview {
  verdict: AuditVerdict | null;
  round: number;
  notes_md: string;
  items: { ref: string; verdict: AuditVerdict; note: string }[];
  written_by: WrittenBy | null;
}

/** One declaration on the main line ($0, from exact reference paths in the cone). */
export interface MainLineNode {
  id: number;
  name: string;
  kind: string;
  anchor: boolean;
  label: string | null;
  branch: "summit" | "junction" | "ceiling" | "lifts" | null;
  chapter: number | null;
  slug: string | null;
  chapter_title: string | null;
  act: string | null;
  tier: Tier | null;
  statement: string;
}

export interface MainLineGraph {
  anchors: { name: string; id: number; label: string; branch: string }[];
  nodes: MainLineNode[];
  edges: { from: number; to: number; hops: number; via: number[]; weak: boolean }[];
  branches: Record<string, string>;
  chapters_on_line: number[];
  roles: Record<string, string>;
}

/** The book's main line: its graph ($0) and, once written, its text (a decompiled "chapter 0") with R3's audit. */
export interface MainLine {
  graph: MainLineGraph | null;
  text: (ProofChapter & { fix_rounds: number }) | null;
}

/** The $0 data behind the summary's figures (mpmath and numpy; no model). */
export interface SummaryFigures {
  available: boolean;
  hint?: string;
  polar: {
    t_max: number;
    traces: { sigma: number; t_step: number; re: number[]; im: number[]; min_abs: number | null; min_at_t: number | null }[];
    zeros: number[];
    chi4: { t_step: number; t_max: number; re: number[]; im: number[]; zeros: number[] };
  };
  ceiling: {
    x_max: number;
    x: number[];
    lo: number[];
    hi: number[];
    envelope_c: number;
    log_2pi: number;
    gamma: number;
    max_ratio: number;
    max_ratio_at: number;
    explicit: Record<string, number[]>;
    samples: Record<string, number>;
  };
  chain: { exponent: string; eps_max: string; factor: number; lean: string; sum_lean: string; ceiling_lean: string };
  /** the remark's line on the chain length: our paraphrase (kind "paraphrase"), with its page in the pinned PDF */
  remark: { text: string; page: number; source: string; url: string; sha256: string; kind?: string; author?: string } | null;
}

/** The proof in 20 steps: written (Ember, or a $0 draft), or a $0 outline from structure when none is. */
export interface ProofSummary {
  available: boolean;
  chapters: number;
  source: ProofSource | "structure";
  badge: string | null;
  title: string | null;
  arc_md: string | null;
  outlook_md: string | null;
  steps: SummaryStep[];
  refs: Record<string, LeanRef>;
  provenance: (WrittenBy & { version: number; stale: boolean; inputs: Record<string, unknown>[]; fix_rounds?: number }) | null;
  review?: SummaryReview | null;
  mainline?: MainLine | null;
  /** "v3": arc_md is the overview ("How the proof works"), steps carry an intuition and a key formula, and a horizon */
  format?: "v1" | "v3";
  horizon_md?: string | null;
  crosswalk?: Crosswalk | null;
}

/** What a [[lean:Name]] tag in a proof chapter points at (decl_id is null for a Mathlib name). */
export interface LeanRef {
  decl_id: number | null;
  label: string;
  chapter: number | null;
  kind: string;
  mathlib?: boolean;
}

/** One declaration of the Lean source a proof chapter was written from. */
export interface ProofSourceDecl {
  label: string;
  id: number;
  name: string;
  kind: string;
  role: string;
  chapter: number;
  chapter_title: string;
  path: string;
  lines: [number, number];
  imported: boolean;
  truncated: boolean;
  text: string;
}

export interface ProofMathlibDecl {
  label: string;
  name: string;
  kind: string;
  path: string;
  line: number;
  doc: string | null;
  text: string;
}

/** A chapter decompiled from its Lean source: four sections of prose and LaTeX, never Ember unless provider says so. */
export interface ProofChapter {
  version: number;
  pass: number;
  provider: "mock" | "local" | "ember";  // the lane; who wrote it is written_by.source
  model: string | null;
  created_at: number;
  headline: string | null;
  sections: { title: string; md: string }[];
  refs: Record<string, LeanRef>;
  source: ProofSourceDecl[];
  mathlib: ProofMathlibDecl[];
  mathlib_rev: string | null;
  stats: Record<string, number | string>;
  warnings: string[];
  /** name -> what it states (a theorem's statement, a definition's text; statements only where the archive is not on disk) */
  statements: Record<string, string>;
  written_by: WrittenBy | null;
  audit: ProofAudit | null;
  example: ProofExample | null;
}

export interface ChapterDetail extends ChapterSummary {
  live_total: number;
  synthesis_md: string | null;
  builds_on: ChapterNeighbour[];
  feeds: ChapterNeighbour[];
  bottlenecks: ChapterTheorem[];
  final_theorems: ChapterTheorem[];
  witnesses: (Witness & { decl_id: number; decl_full_name: string })[];
  reviews: DeclDetail["reviews"];
  planned: { milestones: number; first_day: string | null; consolidation_day: string | null } | null;
  headline?: string | null;
  receipt?: Receipt | null;
  receipts?: Record<string, Receipt>;
  pipeline?: { steps: Record<string, Record<string, number>>; errors: string[] } | null;
  proof?: ProofChapter | null;
}

export interface Neighbors {
  uses: { id: number; full_name: string; kind: string; live: number }[];
  used_by: { id: number; full_name: string; kind: string; live: number }[];
}

export interface Activity {
  region: string | null;
  decl_full_name?: string | null;
  message?: string | null;
  source?: string | null;
}

/** A failed request. The message keeps the old `url: HTTP status` prefix and adds the API's own hint. */
export class ApiError extends Error {
  constructor(
    readonly url: string,
    readonly status: number,
    readonly detail: string | null,
  ) {
    super(`${url}: HTTP ${status}${detail ? ` (${detail})` : ""}`);
  }
}

async function fail(url: string, res: Response): Promise<never> {
  let detail: string | null = null;
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch {
    /* not JSON */
  }
  throw new ApiError(url, res.status, detail);
}

export async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { headers: { Accept: "application/json" } });
  if (!res.ok) return fail(url, res);
  return (await res.json()) as T;
}

export async function getBuffer(url: string): Promise<ArrayBuffer> {
  const res = await fetch(url);
  if (!res.ok) return fail(url, res);
  return res.arrayBuffer();
}

export const api = {
  overview: () => getJson<Overview>("/api/overview"),
  budget: () => getJson<BudgetSnapshot>("/api/budget"),
  activity: () => getJson<Activity>("/api/activity"),
  node: (id: number, include?: number) =>
    getJson<MapPage>(`/api/map/node/${id}${include != null ? `?include=${include}` : ""}`),
  decl: (id: number) => getJson<DeclDetail>(`/api/decl/${id}`),
  neighbors: (id: number) => getJson<Neighbors>(`/api/decl/${id}/neighbors?limit=8`),
  declBody: (id: number) => getJson<{ body?: string | null; body_note?: string }>(`/api/decl/${id}?body=1`),
  demoVideoMeta: () => getJson<DemoVideoMeta>("/api/demo-video/meta"),
  chapters: () => getJson<{ chapters: ChapterSummary[]; stub_badge: string; flow: { forward_pct: number } }>("/api/chapters"),
  chapter: (slug: string) => getJson<ChapterDetail>(`/api/chapters/${encodeURIComponent(slug)}`),
  summary: () => getJson<ProofSummary>("/api/summary"),
  summaryFigures: () => getJson<SummaryFigures>("/api/summary/figures"),
  search: (q: string) =>
    getJson<{ results: { id: number; kind: string; full_name: string | null; module: string; signature: string }[] }>(
      `/api/search?q=${encodeURIComponent(q)}&limit=12`,
    ),
};
