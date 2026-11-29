import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import { api, type ChapterSummary, type Overview } from "./api";
import { ChapterGuide, type GuideView } from "./ChapterGuide";
import { Inspector } from "./Inspector";
import { scrollMotion, useCompactLayout } from "./layout";
import { ProofMap } from "./ProofMap";
import { routeFlag, routeNumber, routeText, writeRoute } from "./route";
import { TopBar } from "./TopBar";

const StripView = lazy(() => import("./strip/StripView"));
// the summary typesets with KaTeX, so it loads (with it) only when its tab is opened
const SummaryView = lazy(() => import("./SummaryView"));

type View = "strip" | "wheel" | "summary";

function viewFromRoute(cinema: boolean): View {
  const v = routeText("view");
  if (v === "summary" && !cinema) return "summary"; // #cinema never shows the summary: its frame stays as it was
  return v === "wheel" || routeNumber("node") != null ? "wheel" : "strip";
}
type Panel = "guide" | "inspector";

/**
 * Three views of one proof share the stage: the 3D critical strip (the default), the dependency
 * wheel and the proof in 20 steps (the summary). The right panel is either the chapter guide or the
 * declaration inspector; a step of the summary opens its chapter there.
 * Deep links are documented in route.ts.
 *
 * With #cinema the stage is laid out for capture: the top bar and the view fill the frame, and
 * the right panel is a drawer that stays away until a chapter is opened (by a beacon, or by the
 * visual tour when it reaches the summit).
 *
 * On a phone or a tablet (layout.ts) the page is one scroll instead: the view at a bounded height
 * with its controls below it, then the panel, whose tabs stay at the top while you read. The panel
 * is then out of sight while you use the view, so a chapter or a declaration opened from the view
 * raises a pill that says where it went.
 */
export function App() {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [chapters, setChapters] = useState<ChapterSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<View>(() => viewFromRoute(routeFlag("cinema")));
  // the strip mounts first even under the summary: the capture hooks (__eddieStrip, the tour) live there
  const [visited, setVisited] = useState<Record<View, boolean>>({ strip: view !== "wheel", wheel: view === "wheel",
                                                                  summary: view === "summary" });
  const [guideAsk, setGuideAsk] = useState<{ view: GuideView; nonce: number } | null>(null);
  const [panel, setPanel] = useState<Panel>(() => (routeNumber("decl") != null && !routeText("chapter") ? "inspector" : "guide"));
  const [chapter, setChapter] = useState<string | null>(() => routeText("chapter"));
  const [selected, setSelected] = useState<number | null>(null);
  const [reveal, setReveal] = useState<{ declId: number; nonce: number; instant?: boolean } | null>(null);
  const [initialNode, setInitialNode] = useState<number | null>(null);
  const [cinema, setCinema] = useState(() => routeFlag("cinema"));
  const [drawer, setDrawer] = useState(() => !!routeText("chapter"));
  const compact = useCompactLayout(cinema);
  const [hint, setHint] = useState<string | null>(null);
  const hintAt = useRef(0);
  const viewsRef = useRef<HTMLDivElement>(null);
  const sideRef = useRef<HTMLElement>(null);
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

  // under #cinema the summary is never on stage (the tabs are put away there too)
  useEffect(() => {
    if (cinema && view === "summary") show("strip");
  }, [cinema, view, show]);

  const select = useCallback((declId: number, fly: boolean) => {
    setSelected(declId);
    setPanel("inspector");
    writeRoute({ decl: declId });
    if (fly) setReveal({ declId, nonce: performance.now() });
    follow("The declaration");
  }, [follow]);

  const openChapter = useCallback((slug: string | null) => {
    setChapter(slug);
    setPanel("guide");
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
    follow(next === "guide" ? chapterLabel(chapter) : "The declaration");
  };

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
      if (el && /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName)) return;
      const here = chapters.find((c) => c.slug === chapter);
      const to = e.key === "ArrowRight" ? here?.next : e.key === "ArrowLeft" ? here?.prev : undefined;
      if (to) {
        openChapter(to);
        e.preventDefault();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [panel, chapter, chapters, openChapter, cinema, drawer]);

  const tabs = (
    <div className="side-tabs" role="tablist" aria-label="Panel">
      <button type="button" role="tab" aria-selected={panel === "guide"} onClick={() => showPanel("guide")}>
        Chapter guide
      </button>
      <button type="button" role="tab" aria-selected={panel === "inspector"} onClick={() => showPanel("inspector")}>
        Declaration
      </button>
    </div>
  );

  return (
    <div className={`app${cinema ? " app-cinema" : ""}${cinema && drawer ? " drawer-open" : ""}${compact ? " app-compact" : ""}`}>
      <TopBar overview={overview} />
      <main className="stage">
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
            <button type="button" role="tab" aria-selected={view === "summary"} data-testid="view-summary" onClick={() => show("summary")}>
              <span className="tab-long">Proof in 20 Steps</span>
              <span className="tab-short" aria-hidden="true">20 Steps</span>
            </button>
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
            {visited.summary && !cinema && (
              <Suspense fallback={<section className="summary summary-empty"><p className="muted">Opening the summary…</p></section>}>
                <SummaryView active={view === "summary"} chapter={chapter} onChapter={openStep} compact={compact}
                  onSelectDecl={(id) => select(id, false)} />
              </Suspense>
            )}
          </div>
        </div>
        <aside className="side" ref={sideRef} aria-label={panel === "guide" ? "Chapter guide" : "Theorem inspector"} inert={cinema && !drawer}>
          {compact ? (
            <div className="side-bar">
              {tabs}
              <button type="button" className="side-back" data-testid="back-to-view"
                onClick={() => viewsRef.current?.scrollIntoView({ block: "start", behavior: scrollMotion() })}>
                <span aria-hidden="true">↑</span> {view === "strip" ? "3D view" : view === "wheel" ? "Wheel" : "Summary"}
              </button>
            </div>
          ) : (
            tabs
          )}
          {panel === "guide" ? (
            <div className="side-body">
              <ChapterGuide slug={chapter} chapters={chapters} onChapter={openChapter} onSelectDecl={(id) => select(id, view === "wheel")}
                cinema={cinema} ask={guideAsk} onReadSummary={() => show("summary")} />
            </div>
          ) : (
            <Inspector declId={selected} onSelect={(id, fly) => select(id, fly && view === "wheel")} />
          )}
        </aside>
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
