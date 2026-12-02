import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import type { CSSProperties, KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent } from "react";
import { api, type ChapterSummary, type Overview } from "./api";
import { ChapterGuide, type GuideView } from "./ChapterGuide";
import { Inspector } from "./Inspector";
import { scrollMotion, useCompactLayout } from "./layout";
import { ProofMap } from "./ProofMap";
import { routeFlag, routeNumber, routeText, writeRoute } from "./route";
import { TopBar } from "./TopBar";

const StripView = lazy(() => import("./strip/StripView"));
// the 20 steps typeset with KaTeX, so they load (with it) only when they are opened
const SummaryView = lazy(() => import("./SummaryView"));

type View = "strip" | "wheel" | "summary";
type Panel = "guide" | "inspector" | "steps";

/** The panel's sections in tab order, each with its name in the URL (#panel=…). */
const PANELS: { key: Panel; route: string; label: string }[] = [
  { key: "guide", route: "guide", label: "Chapter guide" },
  { key: "inspector", route: "decl", label: "Declaration" },
  { key: "steps", route: "steps", label: "Proof in 20 steps" },
];
const PANEL_ARIA: Record<Panel, string> = { guide: "Chapter guide", inspector: "Theorem inspector", steps: "The proof in 20 steps" };

// The sidebar of the desktop stage: its width when it first opens, the narrowest it goes, and the least it
// leaves the view. styles.css clamps with the same two limits, so a shrinking window never squeezes either.
const SIDE_DEFAULT = 600;
const SIDE_MIN = 500;
const STAGE_MIN = 480;

/** Only the compact page puts the 20 steps on the stage; everywhere else the stage is the strip or the wheel. */
function viewFromRoute(compact: boolean): View {
  const v = routeText("view");
  if (compact && (v === "summary" || routeText("panel") === "steps")) return "summary";
  return v === "wheel" || routeNumber("node") != null ? "wheel" : "strip";
}

/**
 * The section a link asks the panel for, or null when it names nothing there (the start page: on the desktop
 * the panel is then collapsed). `desk` is the desktop stage, the one layout whose panel holds the 20 steps.
 */
function panelFromRoute(desk: boolean): Panel | null {
  const asked = routeText("panel");
  const chapter = routeText("chapter");
  if (desk && asked === "steps") return "steps";
  if (asked === "decl") return "inspector";
  if (asked === "guide") return "guide";
  // A link without #panel. A declaration on its own opens the inspector. An older #view=summary had the 20
  // steps on the stage: it opens them here, at the step of the chapter it names, unless it also asked for one
  // of that chapter's tabs (guide=…), which was read in the guide beside them.
  if (routeNumber("decl") != null && !chapter) return "inspector";
  if (desk && routeText("view") === "summary" && !routeText("guide")) return "steps";
  return chapter || routeText("guide") ? "guide" : null;
}

function Chevron({ open }: { open: boolean }) {
  // points at where the panel will go: left to open it, right to put it away
  return (
    <svg width={14} height={14} viewBox="0 0 14 14" aria-hidden="true">
      <path d={open ? "M 5 2.5 L 9.5 7 L 5 11.5" : "M 9 2.5 L 4.5 7 L 9 11.5"} fill="none" stroke="currentColor" strokeWidth={1.8}
        strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/**
 * Two views of one proof share the stage: the 3D critical strip (the default) and the dependency wheel.
 * The panel beside them has three sections: the chapter guide, the declaration inspector and the proof in
 * 20 steps, whose steps open their chapters in the guide. Deep links are documented in route.ts.
 *
 * On the desktop stage the panel is a sidebar. It starts collapsed to a rail that names its sections, opens
 * on the right when a section, a chapter or a declaration is asked for, and the border between it and the
 * view can be dragged: left for a wider panel, right for a narrower one.
 *
 * With #cinema the stage is laid out for capture: the top bar and the view fill the frame, and the panel is
 * a drawer that stays away until a chapter is opened (by a beacon, or by the visual tour when it reaches the
 * summit). The 20 steps are never rendered there.
 *
 * On a phone or a tablet (layout.ts) the page is one scroll instead: the view at a bounded height with its
 * controls below it, then the panel, whose tabs stay at the top while you read. There is no sidebar there, so
 * the 20 steps are a third view. The panel is out of sight while you use the view, so a chapter or a
 * declaration opened from the view raises a pill that says where it went.
 */
export function App() {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [chapters, setChapters] = useState<ChapterSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [cinema, setCinema] = useState(() => routeFlag("cinema"));
  const compact = useCompactLayout(cinema);
  const desk = !cinema && !compact;
  const [view, setView] = useState<View>(() => viewFromRoute(compact));
  // the strip mounts first even under the summary: the capture hooks (__eddieStrip, the tour) live there
  const [visited, setVisited] = useState<Record<View, boolean>>({ strip: view !== "wheel", wheel: view === "wheel",
                                                                  summary: view === "summary" });
  const [guideAsk, setGuideAsk] = useState<{ view: GuideView; nonce: number } | null>(null);
  const [panel, setPanel] = useState<Panel>(() => panelFromRoute(desk) ?? "guide");
  const [sideOpen, setSideOpen] = useState(() => panelFromRoute(desk) != null);
  const [sideW, setSideW] = useState(SIDE_DEFAULT);
  const [dragging, setDragging] = useState(false);
  // the 20 steps stay mounted once opened: coming back from a chapter finds the page where it was left
  const [stepsSeen, setStepsSeen] = useState(panel === "steps");
  const [chapter, setChapter] = useState<string | null>(() => routeText("chapter"));
  const [selected, setSelected] = useState<number | null>(null);
  const [reveal, setReveal] = useState<{ declId: number; nonce: number; instant?: boolean } | null>(null);
  const [initialNode, setInitialNode] = useState<number | null>(null);
  const [drawer, setDrawer] = useState(() => !!routeText("chapter"));
  const [hint, setHint] = useState<string | null>(null);
  const hintAt = useRef(0);
  const stageRef = useRef<HTMLElement>(null);
  const viewsRef = useRef<HTMLDivElement>(null);
  const sideRef = useRef<HTMLElement>(null);
  const drag = useRef<{ right: number; width: number; now: number | null } | null>(null);
  const compactRef = useRef(compact);
  compactRef.current = compact;
  const chaptersRef = useRef(chapters);
  chaptersRef.current = chapters;

  useEffect(() => {
    const onHash = () => setCinema(routeFlag("cinema"));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    api
      .overview()
      .then((o) => {
        setOverview(o);
        const decl = routeNumber("decl");
        const node = routeNumber("node");
        if (decl != null) {
          setSelected(decl);
          if (node == null) setReveal({ declId: decl, nonce: 1, instant: true });
        } else if (o.roots.length) setSelected(o.roots[0].id);
        if (node != null) setInitialNode(node);
      })
      .catch((e: Error) => setError(e.message));
    api
      .chapters()
      .then((c) => setChapters(c.chapters))
      .catch(() => setChapters([]));
  }, []);

  /**
   * The compact page, as the panel's content is about to change: from the view, with the panel below
   * the screen, a pill says where it went; from inside the panel, scrolled into it, its top comes
   * back into view, so a new chapter or declaration is read from its head. This runs before React
   * swaps the content (the panel keeps at least a screen's height meanwhile, so nothing is clamped).
   */
  const follow = useCallback((label: string) => {
    const side = sideRef.current;
    if (!compactRef.current || !side) return;
    const top = side.getBoundingClientRect().top;
    if (top > window.innerHeight - 48) {
      hintAt.current = performance.now();
      setHint(label);
    } else if (top < 0) side.scrollIntoView({ block: "start" });
  }, []);

  const chapterLabel = (slug: string | null) => {
    const c = chaptersRef.current.find((x) => x.slug === slug);
    return c ? `Chapter ${c.chapter}: ${c.title.split(" · ").pop()}` : "All chapters";
  };

  const show = useCallback((next: View) => {
    setView(next);
    setVisited((v) => ({ ...v, [next]: true }));
    writeRoute({ view: next === "strip" ? null : next });
  }, []);

  // The 20 steps live in one place per layout: a section of the panel on the desktop stage, a view on the
  // compact page, nowhere under #cinema (its frame stays as it was). A resize or a rotation carries them across.
  useEffect(() => {
    if (desk) {
      if (view !== "summary") return;
      show("strip");
      setPanel("steps");
      setSideOpen(true);
    } else {
      if (panel === "steps") {
        setPanel("guide");
        if (compact) show("summary");
      }
      if (cinema && view === "summary") show("strip");
    }
  }, [desk, compact, cinema, panel, view, show]);

  useEffect(() => {
    if (panel === "steps") setStepsSeen(true);
  }, [panel]);

  // #panel names the open section, so a link reopens what its reader had open; a collapsed panel leaves no
  // key. A link to the 20 steps is rewritten for the layout that read it (the panel's section here, the view
  // on the compact page). A capture link is never touched.
  useEffect(() => {
    if (cinema) return;
    writeRoute({
      panel: desk && sideOpen ? (PANELS.find((p) => p.key === panel)?.route ?? null) : null,
      ...(desk && routeText("view") === "summary" ? { view: null } : {}),
      ...(compact && view === "summary" ? { view: "summary" } : {}),
    });
  }, [cinema, desk, compact, sideOpen, panel, view]);

  // The button that put the panel away, or brought it back, had the keyboard's focus: it goes to the button
  // that undoes the move. A panel that opens by itself (a beacon, the tour's end) takes no focus.
  const refocus = useRef(false);
  useEffect(() => {
    if (!refocus.current) return;
    refocus.current = false;
    const to = sideOpen ? sideRef.current?.querySelector<HTMLElement>(".side-tabs [aria-selected=true]")
      : stageRef.current?.querySelector<HTMLElement>(".rail-open");
    to?.focus({ preventScroll: true });
  }, [sideOpen]);

  const select = useCallback((declId: number, fly: boolean) => {
    setSelected(declId);
    setPanel("inspector");
    setSideOpen(true);
    writeRoute({ decl: declId });
    if (fly) setReveal({ declId, nonce: performance.now() });
    follow("The declaration");
  }, [follow]);

  const openChapter = useCallback((slug: string | null) => {
    setChapter(slug);
    setPanel("guide");
    setSideOpen(true);
    setDrawer(slug != null);
    writeRoute({ chapter: slug });
    follow(chapterLabel(slug));
  }, [follow]); // eslint-disable-line react-hooks/exhaustive-deps

  /** A step of the summary: open its chapter on the tab the chip asked for. */
  const openStep = useCallback((slug: string, tab: GuideView) => {
    setGuideAsk({ view: tab, nonce: performance.now() });
    writeRoute({ guide: tab === "proof" ? null : tab });
    openChapter(slug);
  }, [openChapter]);

  const showPanel = (next: Panel) => {
    setPanel(next);
    setSideOpen(true);
    follow(next === "guide" ? chapterLabel(chapter) : next === "steps" ? "The proof in 20 steps" : "The declaration");
  };

  /** The 20 steps, from the chapter list's link: the panel's section on the desktop, the view on a phone. */
  const readSummary = () => (desk ? showPanel("steps") : show("summary"));

  // a link to a chapter, opened on a phone: the chapter is below the view, so say so once
  const greeted = useRef(false);
  useEffect(() => {
    if (greeted.current || !chapters.length) return;
    greeted.current = true;
    const slug = routeText("chapter");
    if (slug) follow(chapterLabel(slug));
  }, [chapters, follow]); // eslint-disable-line react-hooks/exhaustive-deps

  // the pill goes after a while on its own: it has said where the chapter went, and it covers the view
  useEffect(() => {
    if (!hint) return;
    const timer = window.setTimeout(() => setHint(null), 8000);
    return () => window.clearTimeout(timer);
  }, [hint]);

  // the pill goes once the panel is in view (or the page is no longer compact)
  useEffect(() => {
    const side = sideRef.current;
    if (!hint) return;
    if (!compact || !side) {
      setHint(null);
      return;
    }
    const observer = new IntersectionObserver(([entry]) => entry.isIntersecting && setHint(null), { rootMargin: "0px 0px -48px 0px" });
    observer.observe(side);
    return () => observer.disconnect();
  }, [compact, hint]);

  // a take starts with the drawer away; it comes back when the tour opens the last chapter
  const onTouring = useCallback((running: boolean) => {
    if (running) {
      setDrawer(false);
      setHint(null);
    }
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (document.querySelector("dialog[open]")) return; // the film's lightbox has the keyboard
      if (e.key === "Escape" && cinema && drawer) {
        setDrawer(false);
        return;
      }
      if (panel !== "guide" || !chapter || e.metaKey || e.ctrlKey || e.altKey) return;
      if (desk && !sideOpen) return; // a collapsed panel turns no pages
      if (el && (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.getAttribute("role") === "separator")) return;
      const here = chapters.find((c) => c.slug === chapter);
      const to = e.key === "ArrowRight" ? here?.next : e.key === "ArrowLeft" ? here?.prev : undefined;
      if (to) {
        openChapter(to);
        e.preventDefault();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [panel, chapter, chapters, openChapter, cinema, drawer, desk, sideOpen]);

  // --- the border between the view and the sidebar ------------------------------------------------------

  const fitSide = (width: number, stage: number) => Math.round(Math.max(SIDE_MIN, Math.min(width, stage - STAGE_MIN)));

  const onResizeDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    const stage = stageRef.current;
    if (!stage || e.button !== 0) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    const box = stage.getBoundingClientRect();
    drag.current = { right: box.right, width: box.width, now: null };
    setDragging(true);
  };

  // The border follows the pointer through the stage's CSS variable alone: nothing re-renders until the
  // drag ends, so the 3D view and a long chapter are only laid out again, never rebuilt, on the way.
  const onResizeMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    d.now = fitSide(d.right - e.clientX, d.width);
    stageRef.current?.style.setProperty("--side-w", `${d.now}px`);
  };

  const onResizeEnd = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    drag.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    setDragging(false);
    if (d.now != null) setSideW(d.now);
  };

  const onResizeKey = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const stage = stageRef.current?.getBoundingClientRect().width;
    if (!stage) return;
    const step = e.shiftKey ? 96 : 32;
    const next = e.key === "ArrowLeft" ? sideW + step : e.key === "ArrowRight" ? sideW - step
      : e.key === "Home" ? stage : e.key === "End" ? SIDE_MIN : e.key === "Enter" ? SIDE_DEFAULT : null;
    if (next == null) return;
    e.preventDefault();
    setSideW(fitSide(next, stage));
  };

  const tabs = (
    <div className="side-tabs" role="tablist" aria-label="Panel">
      {PANELS.filter((p) => desk || p.key !== "steps").map((p) => (
        <button key={p.key} type="button" role="tab" aria-selected={panel === p.key} data-testid={`side-tab-${p.route}`}
          onClick={() => showPanel(p.key)}>
          {p.label}
        </button>
      ))}
    </div>
  );

  return (
    <div className={`app${cinema ? " app-cinema" : ""}${cinema && drawer ? " drawer-open" : ""}${compact ? " app-compact" : ""}`}>
      <TopBar overview={overview} />
      <main ref={stageRef} className={`stage${desk ? ` stage-desk ${sideOpen ? "side-open" : "side-closed"}${dragging ? " side-dragging" : ""}` : ""}`}
        style={desk ? ({ "--side-w": `${sideW}px` } as CSSProperties) : undefined} data-side={desk ? (sideOpen ? "open" : "closed") : undefined}>
        <div className="views" ref={viewsRef}>
          <div className="view-tabs" role="tablist" aria-label="View">
            <button type="button" role="tab" aria-selected={view === "strip"} onClick={() => show("strip")}>
              <span className="tab-long">3D Critical Strip &amp; Wave</span>
              <span className="tab-short" aria-hidden="true">3D Strip</span>
            </button>
            <button type="button" role="tab" aria-selected={view === "wheel"} onClick={() => show("wheel")}>
              <span className="tab-long">Dependency Wheel</span>
              <span className="tab-short" aria-hidden="true">Wheel</span>
            </button>
            {!desk && (
              // the compact page has no sidebar, so the 20 steps are its third view (hidden with the row under #cinema)
              <button type="button" role="tab" aria-selected={view === "summary"} data-testid="view-summary" onClick={() => show("summary")}>
                <span className="tab-long">Proof in 20 Steps</span>
                <span className="tab-short" aria-hidden="true">20 Steps</span>
              </button>
            )}
          </div>
          <div className={`view ${view === "strip" ? "" : "view-off"}`} inert={view !== "strip"}>
            {visited.strip && (
              <Suspense fallback={<section className="map map-empty"><p>Loading the 3D view…</p></section>}>
                <StripView active={view === "strip"} chapter={chapter} onChapter={openChapter} cinema={cinema} compact={compact} onTouring={onTouring} />
              </Suspense>
            )}
          </div>
          <div className={`view ${view === "wheel" ? "" : "view-off"}`} inert={view !== "wheel"}>
            {visited.wheel &&
              (overview ? (
                <ProofMap overview={overview} selected={selected} reveal={reveal} initialNode={initialNode} onSelect={select} />
              ) : (
                <section className="map map-empty">
                  <p>
                    {error
                      ? error.includes("503")
                        ? "Eddie has no proof map yet. Build the index and the cone (make cone), then reload."
                        : `The API did not answer: ${error}. Start it with make api.`
                      : "Loading the proof map…"}
                  </p>
                </section>
              ))}
          </div>
          <div className={`view view-summary ${view === "summary" ? "" : "view-off"}`} inert={view !== "summary"}>
            {compact && visited.summary && (
              <Suspense fallback={<section className="summary summary-empty"><p className="muted">Opening the summary…</p></section>}>
                <SummaryView active={view === "summary"} chapter={chapter} onChapter={openStep} compact
                  onSelectDecl={(id) => select(id, false)} />
              </Suspense>
            )}
          </div>
        </div>
        <aside className={`side${desk ? " side-desk" : ""}`} ref={sideRef} aria-label={PANEL_ARIA[panel]}
          inert={(cinema && !drawer) || (desk && !sideOpen)}>
          {desk && sideOpen && (
            <div className="side-resizer" role="separator" aria-orientation="vertical" tabIndex={0} data-testid="side-resizer"
              aria-label="Width of the panel" aria-valuemin={SIDE_MIN} aria-valuenow={sideW}
              title="Drag to resize the panel (double-click for its first width)"
              onPointerDown={onResizeDown} onPointerMove={onResizeMove} onPointerUp={onResizeEnd} onPointerCancel={onResizeEnd}
              onDoubleClick={() => setSideW(SIDE_DEFAULT)} onKeyDown={onResizeKey} />
          )}
          {compact ? (
            <div className="side-bar">
              {tabs}
              <button type="button" className="side-back" data-testid="back-to-view"
                onClick={() => viewsRef.current?.scrollIntoView({ block: "start", behavior: scrollMotion() })}>
                <span aria-hidden="true">↑</span> {view === "strip" ? "3D view" : view === "wheel" ? "Wheel" : "Summary"}
              </button>
            </div>
          ) : desk ? (
            <div className="side-head">
              {tabs}
              <button type="button" className="side-collapse" data-testid="side-collapse" aria-label="Collapse the panel"
                title="Collapse the panel"
                onClick={() => {
                  refocus.current = true;
                  setSideOpen(false);
                }}>
                <Chevron open />
              </button>
            </div>
          ) : (
            tabs
          )}
          {panel === "guide" ? (
            <div className="side-body">
              <ChapterGuide slug={chapter} chapters={chapters} onChapter={openChapter} onSelectDecl={(id) => select(id, view === "wheel")}
                cinema={cinema} ask={guideAsk} onReadSummary={readSummary} />
            </div>
          ) : panel === "inspector" ? (
            <Inspector declId={selected} onSelect={(id, fly) => select(id, fly && view === "wheel")} />
          ) : null}
          {desk && stepsSeen && (
            <div className={`side-steps${panel === "steps" ? "" : " side-steps-off"}`} inert={panel !== "steps"}>
              <Suspense fallback={<section className="summary summary-empty"><p className="muted">Opening the summary…</p></section>}>
                <SummaryView active={panel === "steps" && sideOpen} chapter={chapter} onChapter={openStep} compact={false}
                  onSelectDecl={(id) => select(id, false)} />
              </Suspense>
            </div>
          )}
        </aside>
        {desk && !sideOpen && (
          <nav className="side-rail" data-testid="side-rail" aria-label="Open the panel">
            <button type="button" className="rail-open" data-testid="side-open" aria-label={`Open the panel: ${PANELS.find((p) => p.key === panel)?.label}`}
              title="Open the panel"
              onClick={() => {
                refocus.current = true;
                setSideOpen(true);
              }}>
              <Chevron open={false} />
            </button>
            {PANELS.map((p) => (
              <button key={p.key} type="button" className="rail-tab" data-testid={`rail-${p.route}`} aria-current={panel === p.key ? "true" : undefined}
                title={`Open: ${p.label}`}
                onClick={() => {
                  refocus.current = true;
                  showPanel(p.key);
                }}>
                <span>{p.label}</span>
              </button>
            ))}
          </nav>
        )}
      </main>
      {compact && hint && (
        <button type="button" className="jump-hint" data-testid="jump-hint" aria-label={`${hint}: read it below`}
          onClick={() => {
            // A tap that opens a chapter ends before the browser sends its click, and the pill can
            // appear under that finger: a click in the pill's first moments is the same tap.
            if (performance.now() - hintAt.current < 450) return;
            sideRef.current?.scrollIntoView({ block: "start", behavior: scrollMotion() });
            setHint(null);
          }}>
          <span className="jump-text">{hint}</span>
          <span className="jump-go" aria-hidden="true">
            Read ↓
          </span>
        </button>
      )}
    </div>
  );
}
