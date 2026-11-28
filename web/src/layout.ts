import { useEffect, useState } from "react";

/**
 * Which page a screen gets. Phones, tablets and any window up to 1100px wide get the compact page:
 * one vertical scroll, with the view at a bounded height, its controls in the flow below it, and
 * the chapter guide or the declaration after them. Wider screens with a mouse get the desktop
 * stage, which is built for a 1920x1080 frame. The capture layout (#cinema) is always the stage.
 *
 * This query is the only place the breakpoint lives: the CSS keys on the .app-compact class the
 * app sets from it, and scripts/verify_mobile.mjs reads data-layout on <html>.
 */
export const COMPACT_QUERY = "(max-width: 1100px), (pointer: coarse) and (max-width: 1400px)";

function screenIsCompact(): boolean {
  return window.matchMedia?.(COMPACT_QUERY).matches ?? false;
}

/** True while the screen asks for the compact page; it follows rotation and window resizes. */
export function useCompactLayout(cinema: boolean): boolean {
  const [small, setSmall] = useState(screenIsCompact);
  useEffect(() => {
    const mq = window.matchMedia?.(COMPACT_QUERY);
    if (!mq) return;
    const on = () => setSmall(mq.matches);
    on();
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  const compact = small && !cinema;
  useEffect(() => {
    document.documentElement.dataset.layout = compact ? "compact" : "desktop";
  }, [compact]);
  return compact;
}

/** Smooth scrolling, unless the reader asked for less motion. */
export function scrollMotion(): ScrollBehavior {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
}
