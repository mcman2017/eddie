#!/usr/bin/env node
// Drives headless Chrome over the DevTools protocol to check the compact layout: the one scrolling
// page that phones and tablets get (web/src/layout.ts). Each device is emulated with its screen
// size, pixel ratio and touch screen, and driven with real touch events. The page must not scroll
// sideways; the controls sit in the flow below the view and overlap nothing; a pin opens its
// chapter and the page says where it went; one finger turns the 3D view, two zoom it and the
// wheel; a swipe beside the view scrolls the page; the film plays inside the screen. A desktop
// screen must still get the desktop frame. Loopback only; needs Node 22+.
//
//   node scripts/verify_mobile.mjs [--base http://127.0.0.1:8765] [--out data/verify/mobile] [--port 9334]
//     [--devices phone,phone-se,phone-land,tablet,tablet-land,narrow,desktop] [--label after]
//     [--shots-only 1]     screenshots and measurements only, nothing can fail (the "before" set)
//     [--desktop-frames 1] also frozen desktop frames (1920x1080, 1440x900, 1280x800) for a pixel diff
//
// Screenshots land in --out (git-ignored under data/): <label>-<device>-<what>.png, one screen each.

import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const args = Object.fromEntries(process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]]] : acc), []));
const base = args.base ?? "http://127.0.0.1:8765";
const out = resolve(args.out ?? "data/verify/mobile");
const port = Number(args.port ?? 9334);
const label = args.label ?? "after";
const shotsOnly = !!args["shots-only"];
if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(base)) throw new Error("--base must be a loopback address");
mkdirSync(out, { recursive: true });

// CSS pixels, device pixel ratio, touch screen. "narrow" is a desktop browser in a narrow window.
const DEVICES = {
  phone: { width: 390, height: 844, dpr: 3, touch: true },
  "phone-se": { width: 375, height: 667, dpr: 2, touch: true },
  "phone-land": { width: 844, height: 390, dpr: 3, touch: true },
  tablet: { width: 820, height: 1180, dpr: 2, touch: true },
  "tablet-land": { width: 1180, height: 820, dpr: 2, touch: true },
  narrow: { width: 1000, height: 800, dpr: 1, touch: false },
  desktop: { width: 1920, height: 1080, dpr: 1, touch: false, desktop: true },
};
const LAPTOPS = [[1280, 800], [1440, 900], [1512, 982], [1600, 900], [1728, 1117]];
const devices = String(args.devices ?? Object.keys(DEVICES).join(",")).split(",").map((d) => d.trim()).filter(Boolean);
for (const d of devices) if (!DEVICES[d]) throw new Error(`unknown device ${d} (${Object.keys(DEVICES).join(", ")})`);
// every chapter and a declaration from each are opened on the narrowest compact screen of the run
const sweepOn = devices.filter((d) => !DEVICES[d].desktop).sort((a, b) => DEVICES[a].width - DEVICES[b].width)[0];

// what sits below the 3D view on a compact page, and every control a finger has to hit
const CONTROLS = [".strip-caption", ".strip-hint", ".strip-shots", ".strip-console", ".strip-card", "[data-testid=film-card]", "[data-testid=film-pill]", "[data-testid=strip-legend]"];
const TARGETS = [".view-tabs button", ".side-tabs button", "[data-testid=back-to-view]", "[data-testid=tour-play]", "[data-testid=tour-sound]", "[data-testid=shot-pill]",
  ".shot-extras button", ".strip-mode button", ".strip .segmented button", "[data-testid=harmonics-play]", "[data-testid=findings-toggle]", ".guide-steps button", ".film-open"];
const OVERLAYS = [".view-tabs", ".strip-caption", ".strip-shots", ".strip-console", "[data-testid=strip-legend]", "[data-testid=film-card]", "[data-testid=film-pill]"];

// installed in every page: geometry helpers the checks share
const HELPERS = `
window.__vm = {
  box(target) {
    const el = typeof target === "string" ? document.querySelector(target) : target;
    if (!el) return null;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return null;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    return { x: r.left, y: r.top, w: r.width, h: r.height, right: r.right, bottom: r.bottom };
  },
  center(target) {
    const b = this.box(target);
    return b ? [b.x + b.w / 2, b.y + b.h / 2] : null;
  },
  collisions(selectors, tol = 1) {
    const found = [];
    const boxes = selectors.map((s) => [s, this.box(s)]).filter(([, b]) => b);
    for (let i = 0; i < boxes.length; i++) {
      for (let j = i + 1; j < boxes.length; j++) {
        const [sa, a] = boxes[i];
        const [sb, b] = boxes[j];
        const w = Math.min(a.right, b.right) - Math.max(a.x, b.x);
        const h = Math.min(a.bottom, b.bottom) - Math.max(a.y, b.y);
        if (w > tol && h > tol) found.push(sa + " x " + sb + " (" + Math.round(w) + "x" + Math.round(h) + " px)");
      }
    }
    return found;
  },
  // elements reaching past the screen's width (a phone widens and zooms out the whole page for them);
  // the page's own guard on .app does not count: what it would clip is a bug all the same
  offenders(width = innerWidth, limit = 6) {
    const found = [];
    for (const el of document.querySelectorAll("body *")) {
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height || (r.right <= width + 1 && r.left >= -1)) continue;
      let clipped = false;
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        if (p.classList.contains("app")) continue;
        if (getComputedStyle(p).overflowX !== "visible") {
          const pr = p.getBoundingClientRect();
          if (pr.right <= width + 1 && pr.left >= -1) { clipped = true; break; }
        }
      }
      if (clipped) continue;
      const name = typeof el.className === "string" && el.className.trim() ? "." + el.className.trim().split(/\\s+/).join(".") : el.tagName.toLowerCase();
      found.push(name + " [" + Math.round(r.left) + ".." + Math.round(r.right) + "]");
      if (found.length >= limit) break;
    }
    return found;
  },
  small(selectors, min = 40) {
    const found = [];
    for (const s of selectors) {
      for (const el of document.querySelectorAll(s)) {
        const b = this.box(el);
        if (b && (b.h < min - 0.5 || b.w < min - 0.5)) found.push(s + " " + Math.round(b.w) + "x" + Math.round(b.h));
      }
    }
    return found;
  },
  scrollTo(target, block = "start") {
    if (typeof target === "number") window.scrollTo({ top: target, behavior: "instant" });
    else document.querySelector(target)?.scrollIntoView({ block, behavior: "instant" });
    return window.scrollY;
  },
  // every image on screen has arrived and is decoded, and two frames have been drawn since
  async settleImages() {
    const shown = [...document.images].filter((img) => { const r = img.getBoundingClientRect(); return r.width && r.bottom > 0 && r.top < innerHeight; });
    for (let i = 0; i < 100 && shown.some((img) => !img.complete); i++) await new Promise((r) => setTimeout(r, 50));
    await Promise.all(shown.map((img) => img.decode().catch(() => undefined)));
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    return true;
  },
};
`;

const browser = spawn(args.chrome ?? "google-chrome", [
  "--headless=new", `--user-data-dir=${out}/chrome-profile`, `--remote-debugging-port=${port}`, "--remote-debugging-address=127.0.0.1",
  "--window-size=1920,1080", "--hide-scrollbars", "--force-color-profile=srgb", "--disable-lcd-text",
  "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",
  "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-component-update",
  "--disable-background-networking", "--mute-audio", "--autoplay-policy=no-user-gesture-required",
  // nothing here may leave the machine, a YouTube embed included
  "--host-resolver-rules=MAP *.youtube-nocookie.com ~NOTFOUND, MAP *.youtube.com ~NOTFOUND",
  "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "about:blank",
], { stdio: "ignore" });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const failures = [];
const notes = [];
const check = (ok, what) => {
  (ok ? notes : failures).push(`${ok ? "ok  " : "FAIL"} ${what}`);
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
};
const note = (what) => console.log(`note ${what}`);

async function connect() {
  for (let i = 0; i < 60; i++) {
    try {
      return await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: "PUT" })).json();
    } catch {
      await sleep(250);
    }
  }
  throw new Error("Chrome did not open its debugging port");
}

async function main() {
  // the checks drive one tab at a time; attach() opens a new one and closes the last (see freshTab)
  let ws = null;
  let tab = null;
  const attach = async () => {
    const target = await connect();
    const sock = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((r, j) => {
      sock.onopen = r;
      sock.onerror = j;
    });
    sock.onmessage = onMessage;
    const [old, oldTab] = [ws, tab];
    [ws, tab] = [sock, target.id];
    if (old) {
      old.close();
      await fetch(`http://127.0.0.1:${port}/json/close/${oldTab}`).catch(() => undefined);
    }
  };
  let next = 0;
  const waiting = new Map();
  const errors = [];
  const onMessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && waiting.has(msg.id)) {
      const { ok, bad } = waiting.get(msg.id);
      waiting.delete(msg.id);
      if (msg.error) bad(new Error(msg.error.message));
      else ok(msg.result);
    } else if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.exception?.description ?? msg.params.exceptionDetails.text);
    else if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") errors.push(msg.params.args.map((a) => a.value ?? a.description).join(" "));
    else if (msg.method === "Log.entryAdded" && msg.params.entry.level === "error") errors.push(`${msg.params.entry.text} ${msg.params.entry.url ?? ""}`);
  };
  await attach();
  const send = (method, params = {}) => new Promise((ok, bad) => {
    const id = ++next;
    waiting.set(id, { ok, bad });
    ws.send(JSON.stringify({ id, method, params }));
  });
  const evaluate = async (expression) => {
    const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text);
    return r.result.value;
  };
  const until = async (expression, what, ms = 20000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
      if (await evaluate(expression).catch(() => false)) return true;
      await sleep(100);
    }
    check(false, `timed out waiting for ${what}`);
    return false;
  };
  const open = async (hash) => {
    await send("Page.navigate", { url: "about:blank" });
    await sleep(120);
    await send("Page.navigate", { url: `${base}/${hash ? `#${hash}` : ""}` });
  };
  const ready = () => until("document.documentElement.dataset.strip === 'ready' && window.__eddieStrip.settled()", "the strip to settle", 40000);
  const shot = async (name) => {
    await evaluate("__vm.settleImages()").catch(() => undefined);
    const { data } = await send("Page.captureScreenshot", { format: "png" });
    writeFileSync(`${out}/${name}.png`, Buffer.from(data, "base64"));
  };
  const emulate = async (dev, rotated = false) => {
    const [width, height] = rotated ? [dev.height, dev.width] : [dev.width, dev.height];
    const landscape = width > height;
    await send("Emulation.setDeviceMetricsOverride", {
      width, height, deviceScaleFactor: dev.dpr, mobile: dev.touch,
      screenOrientation: { type: landscape ? "landscapePrimary" : "portraitPrimary", angle: landscape && dev.touch ? 90 : 0 },
    });
    await send("Emulation.setTouchEmulationEnabled", dev.touch ? { enabled: true, maxTouchPoints: 5 } : { enabled: false });
  };
  // touch input, in CSS pixels of the screen
  const touches = (type, points) => send("Input.dispatchTouchEvent", { type, touchPoints: points.map(([x, y], id) => ({ x, y, id, radiusX: 3, radiusY: 3, force: 1 })) });
  const tap = async ([x, y]) => {
    await touches("touchStart", [[x, y]]);
    await sleep(60);
    await touches("touchEnd", []);
    await sleep(100);
  };
  const swipe = async ([x0, y0], [x1, y1], steps = 12, ms = 260) => {
    await touches("touchStart", [[x0, y0]]);
    for (let k = 1; k <= steps; k++) {
      await sleep(ms / steps);
      await touches("touchMove", [[x0 + ((x1 - x0) * k) / steps, y0 + ((y1 - y0) * k) / steps]]);
    }
    await touches("touchEnd", []);
  };
  const pinch = async ([cx, cy], from, to, steps = 12) => {
    const at = (d) => [[cx - d, cy], [cx + d, cy]];
    await touches("touchStart", at(from));
    for (let k = 1; k <= steps; k++) {
      await sleep(30);
      await touches("touchMove", at(from + ((to - from) * k) / steps));
    }
    await touches("touchEnd", []);
  };
  const mouseAt = async ([x, y]) => {
    for (const type of ["mouseMoved", "mousePressed", "mouseReleased"]) {
      await send("Input.dispatchMouseEvent", { type, x, y, button: type === "mouseMoved" ? "none" : "left", clickCount: type === "mouseMoved" ? 0 : 1 });
    }
    await sleep(100);
  };
  // a finger on a touch screen, the mouse elsewhere; the element is brought on screen first, unless it
  // is pinned there (a sticky or fixed control is tapped where it is)
  const press = async (dev, selector, block = "center") => {
    if (block) {
      await evaluate(`__vm.scrollTo(${JSON.stringify(selector)}, ${JSON.stringify(block)})`);
      await sleep(120);
    }
    const at = await evaluate(`__vm.center(${JSON.stringify(selector)})`);
    if (!at) return false;
    await (dev.touch ? tap(at) : mouseAt(at));
    return true;
  };
  const key = async (k, code) => {
    for (const type of ["keyDown", "keyUp"]) await send("Input.dispatchKeyEvent", { type, key: k, code: k, windowsVirtualKeyCode: code });
  };
  const camera = async () => (await evaluate("window.__eddieStrip.state()")).camera;
  // nothing may reach past the screen: a phone would widen the layout and zoom the whole page out
  const fits = async (name, dev, where) => {
    const w = await evaluate(`({ iw: innerWidth, sw: document.documentElement.scrollWidth, off: __vm.offenders(${dev.width}) })`);
    const ok = w.iw === dev.width && w.sw <= dev.width + 1 && w.off.length === 0;
    check(ok, `${name}: ${where}: nothing is wider than the ${dev.width} px screen${ok ? "" : ` (layout ${w.iw} px, page ${w.sw} px${w.off.length ? `: ${w.off.join(", ")}` : ""})`}`);
    return ok;
  };
  const dist = (a, b) => Math.hypot(...a.map((v, i) => v - b[i]));

  const setup = async () => {
    await send("Page.enable");
    await send("Runtime.enable");
    await send("Log.enable");
    await send("Page.addScriptToEvaluateOnNewDocument", { source: HELPERS });
  };
  await setup();
  // Headless Chrome's emulated touch breaks a tab after a two-finger pinch on a phone-sized screen once the site
  // has a favicon: from the next page on, a tap reaches the page as a bare click, with no touch or pointer events,
  // so nothing drawn on a canvas can be tapped. The same build with no favicon (or a fresh tab) is not affected,
  // and the app's code plays no part in it, so each page after a pinch is opened in a fresh tab.
  const freshTab = async (dev) => {
    await attach();
    await setup();
    await emulate(dev);
  };

  const chapters = await (await fetch(`${base}/api/chapters`)).json().then((j) => j.chapters);
  const last = chapters[chapters.length - 1].slug;
  const film = await (await fetch(`${base}/api/demo-video/meta`)).json();

  // one screen at a time down the whole page: the strip and its controls, then the chapter guide
  const screens = async (name, hash, max = 6) => {
    await open(hash);
    if (hash.includes("view=wheel")) await until("!!document.querySelector('.view:not(.view-off) .legend')", "the wheel");
    else await ready();
    await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(last)} || !${JSON.stringify(hash)}.includes('chapter=')`, "the chapter guide");
    await sleep(500);
    const { sh, ih } = await evaluate("({ sh: document.documentElement.scrollHeight, ih: innerHeight })");
    const step = Math.round(ih * 0.9);
    const count = Math.min(max, Math.max(1, Math.ceil((sh - ih) / step) + 1));
    for (let k = 0; k < count; k++) {
      await evaluate(`__vm.scrollTo(${k * step})`);
      await sleep(250);
      await shot(`${label}-${name}-${String(k).padStart(2, "0")}`);
    }
    await evaluate("__vm.scrollTo(0)");
    return count;
  };

  const measure = async (name) => {
    const m = await evaluate("({ sw: document.documentElement.scrollWidth, iw: innerWidth, sh: document.documentElement.scrollHeight, ih: innerHeight, layout: document.documentElement.dataset.layout ?? 'none', coarse: matchMedia('(pointer: coarse)').matches })");
    const host = await evaluate("__vm.box('.strip-host')");
    const hits = await evaluate(`__vm.collisions(${JSON.stringify([...OVERLAYS, ".strip-hint", ".strip-card"])})`);
    const wide = await evaluate("__vm.offenders()");
    note(`${name}: layout ${m.layout}, coarse ${m.coarse}, page ${m.sw}x${m.sh} on a ${m.iw}x${m.ih} screen, 3D view ${host ? `${Math.round(host.w)}x${Math.round(host.h)}` : "hidden"}`
      + `${hits.length ? `; overlapping: ${hits.join("; ")}` : "; no overlaps"}${wide.length ? `; off-screen: ${wide.join(", ")}` : ""}`);
    return { m, host, hits, wide };
  };

  for (const name of devices) {
    const dev = DEVICES[name];
    console.log(`--- ${name} (${dev.width}x${dev.height} @${dev.dpr}${dev.touch ? ", touch" : ", mouse"})`);
    await emulate(dev);
    await open("freeze=12.5");
    if (!(await ready())) continue;
    const { m, host } = await measure(name);
    const W = dev.width;
    const count = await screens(name, `freeze=12.5&chapter=${last}`);
    await screens(`${name}-wheel`, "view=wheel", 2);
    note(`${name}: ${count} screens of the strip and the guide`);
    if (shotsOnly) continue;

    if (dev.desktop) {
      check(m.layout === "desktop" && m.iw === dev.width, `${name}: a ${dev.width}x${dev.height} screen keeps the desktop layout`);
      await open("freeze=12.5");
      await ready();
      check(await evaluate("!document.querySelector('.app-compact, [data-testid=jump-hint], [data-testid=back-to-view], .strip-hint')"), `${name}: none of the compact parts are rendered`);
      continue;
    }

    // 1) the layout the screen asks for, and a page that scrolls one way only
    check(m.layout === "compact", `${name}: compact layout (data-layout=${m.layout})`);
    if (dev.touch) check(m.coarse, `${name}: the touch screen is emulated as a coarse pointer`);
    await open("freeze=12.5");
    await ready();
    await fits(name, dev, "the strip and the contents");
    check(m.sh > m.ih + 100, `${name}: the page scrolls (${m.sh} px tall on a ${m.ih} px screen)`);
    check(!!host && Math.abs(host.w - W) <= 1 && host.h >= 219 && host.h <= 0.75 * m.ih + 1,
      `${name}: the 3D view is full width and ${host ? Math.round(host.h) : 0} px tall (220 to ${Math.round(0.75 * m.ih)}, so a swipe beside it scrolls)`);

    // 2) pins (at the overview, where every chapter is in frame), the controls below the view, and
    //    targets a finger can hit (in wave mode with a chapter open, so every kind of button is there)
    await open("freeze=12.5");
    await ready();
    const pins = await evaluate(`(() => { const host = __vm.box('.strip-host'); const all = [...document.querySelectorAll('[data-testid=beacon]')];
      const seen = all.filter((b) => { const r = __vm.box(b.querySelector('b')); return r && r.x >= host.x && r.right <= host.right && r.y >= host.y && r.bottom <= host.bottom; });
      return { all: all.length, seen: seen.length }; })()`);
    check(pins.all === chapters.length && pins.seen >= Math.min(12, chapters.length), `${name}: one pin per chapter (${pins.all}); at the overview ${pins.seen} are inside the view`);
    await shot(`${label}-${name}-overview`);
    await open(`freeze=12.5&mode=wave&chapter=${chapters[Math.min(6, chapters.length - 1)].slug}`);
    await ready();
    const flow = await evaluate(`(() => { const host = __vm.box('.strip-host'); return ${JSON.stringify(CONTROLS)}.map((s) => [s, __vm.box(s)]).filter(([, b]) => b).map(([s, b]) => [s, Math.round(b.y - host.bottom)]); })()`);
    check(flow.length >= 5 && flow.every(([, dy]) => dy >= -1), `${name}: the controls sit below the view (${flow.map(([s, dy]) => `${s.replace(/\[data-testid=|\]/g, "")} +${dy}`).join(", ")})`);
    const hits = await evaluate(`__vm.collisions(${JSON.stringify(CONTROLS)})`);
    check(hits.length === 0, `${name}: the controls overlap nothing${hits.length ? `: ${hits.join("; ")}` : ""}`);
    if (dev.touch) {
      const small = await evaluate(`__vm.small(${JSON.stringify(TARGETS)})`);
      check(small.length === 0, `${name}: every button is at least 40x40 px${small.length ? ` (too small: ${small.slice(0, 8).join(", ")})` : ""}`);
    }

    // 3) a pin opens its chapter; the pill says where it went and takes the reader there. A finger
    //    lands beside the disc (6 px past its edge): the nearest disc within reach is the one it meant.
    await open("");
    await ready();
    await evaluate("__vm.scrollTo('.strip-host', 'start')");
    await sleep(150);
    const pin = await evaluate(`(() => { const host = __vm.box('.strip-host'); const pins = [...document.querySelectorAll('[data-testid=beacon]')].map((el) => ({ el, r: __vm.box(el.querySelector('b')) }))
      .filter(({ r }) => r && r.x > host.x + 36 && r.right < host.right - 36 && r.y > host.y + 36 && r.bottom < host.bottom - 36);
      const c = ({ r }) => [r.x + r.w / 2, r.y + r.h / 2];
      const alone = pins.filter((p) => pins.every((q) => q === p || Math.hypot(c(p)[0] - c(q)[0], c(p)[1] - c(q)[1]) > 64));
      const p = alone[0] ?? pins[0]; return p ? { chapter: Number(p.el.dataset.chapter), at: c(p), radius: p.r.w / 2, alone: alone.length > 0 } : null; })()`);
    if (!pin) check(false, `${name}: a pin inside the view to tap`);
    else {
      const slug = chapters.find((c) => c.chapter === pin.chapter)?.slug;
      const at = dev.touch && pin.alone ? [pin.at[0] - pin.radius - 6, pin.at[1]] : pin.at;
      await (dev.touch ? tap(at) : mouseAt(at));
      await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(slug)}`, `${name}: pin ${pin.chapter} to open its chapter`);
      check((await evaluate("location.hash")).includes(`chapter=${slug}`),
        `${name}: ${dev.touch && pin.alone ? "a tap 6 px beside" : "a tap on"} pin ${pin.chapter} opened its chapter, and the URL says so`);
      await sleep(400);
      await fits(name, dev, `chapter ${pin.chapter} open`);
      await until("(() => { const b = __vm.box('[data-testid=jump-hint]'); return !!b && b.y >= 0 && b.bottom <= innerHeight; })()", `${name}: the pill pointing to the chapter`);
      const pill = await evaluate("document.querySelector('[data-testid=jump-hint]')?.textContent ?? ''");
      check(pill.includes(`Chapter ${pin.chapter}`), `${name}: the pill names the chapter ("${pill.trim()}")`);
      await shot(`${label}-${name}-pill`);
      await sleep(500); // a reader's next tap, not the one that opened the chapter
      check(await press(dev, "[data-testid=jump-hint]", null), `${name}: tapped the pill`);
      await until("(() => { const b = __vm.box('.side'); return !!b && b.y > -3 && b.y < 80; })()", `${name}: the pill to bring the chapter guide up`);
      await until("!__vm.box('[data-testid=jump-hint]')", `${name}: the pill to go once the guide is in view`);
      await shot(`${label}-${name}-guide`);
      await evaluate("__vm.scrollTo(window.scrollY + innerHeight)");
      await sleep(250);
      const sticky = await evaluate("({ tabs: __vm.box('.side-tabs'), side: __vm.box('.side') })");
      check(!!sticky.tabs && Math.abs(sticky.tabs.y) <= 1 && sticky.side.y < -100, `${name}: the panel's tabs stay at the top while the chapter scrolls`);
      await shot(`${label}-${name}-sticky`);
      check(await press(dev, "[data-testid=back-to-view]", null), `${name}: tapped back to the view`);
      await until("(() => { const b = __vm.box('.views'); return !!b && b.y > -3 && b.y < 12; })()", `${name}: back to the 3D view`);
    }

    // 4) gestures on the 3D view: one finger turns it, two zoom it, a swipe beside it scrolls the page
    if (dev.touch) {
      await open("");
      await ready();
      const top = await evaluate("__vm.scrollTo('.strip-host', 'start')");
      await sleep(150);
      const h = await evaluate("__vm.box('.strip-host')");
      const c0 = await camera();
      await swipe([h.x + h.w * 0.3, h.y + h.h * 0.55], [h.x + h.w * 0.7, h.y + h.h * 0.5]);
      await sleep(800);
      const c1 = await camera();
      check(dist(c0, c1) > 0.5 && (await evaluate("window.scrollY")) === top, `${name}: one finger on the view turns the camera (moved ${dist(c0, c1).toFixed(1)}) and leaves the page where it was`);
      await pinch([h.x + h.w / 2, h.y + h.h / 2], 30, Math.min(140, h.w * 0.4));
      await sleep(800);
      const c2 = await camera();
      check(dist(c1, c2) > 0.5, `${name}: two fingers zoom the camera (moved ${dist(c1, c2).toFixed(1)})`);
      await evaluate("__vm.scrollTo('.strip-caption', 'center')");
      await sleep(150);
      const y0 = await evaluate("window.scrollY");
      const at = await evaluate("__vm.center('.strip-caption')");
      await swipe(at, [at[0], at[1] - 220]);
      await sleep(500);
      const y1 = await evaluate("window.scrollY");
      check(y1 > y0 + 60, `${name}: a swipe beside the view scrolls the page (${Math.round(y0)} to ${Math.round(y1)})`);

      // a tap on a zero reads it out (touch has no hover), inside the view (a fresh tab after the pinch: see freshTab)
      await freshTab(dev);
      await open("freeze=12.5");
      await ready();
      await evaluate("__vm.scrollTo('.strip-host', 'start')");
      await sleep(150);
      const zero = await evaluate(`(() => { const host = __vm.box('.strip-host'); for (const el of document.querySelectorAll('.zero-label')) { const r = __vm.box(el);
        if (r && r.x - 14 > host.x + 8 && r.y > host.y + 8 && r.bottom < Math.min(host.bottom, innerHeight) - 8) return [r.x - 14, r.y + r.h / 2]; } return null; })()`);
      if (!zero) note(`${name}: no zero label in view to tap`);
      else {
        await tap(zero);
        await until("!!__vm.box('.strip .tooltip')", `${name}: a tap on a zero to read it out`);
        const tip = await evaluate("({ tip: __vm.box('.strip .tooltip'), host: __vm.box('.strip-host'), text: document.querySelector('.strip .tooltip')?.textContent ?? '' })");
        check(!!tip.tip && /Zero \d+ of ζ/.test(tip.text) && tip.tip.x >= tip.host.x - 1 && tip.tip.right <= tip.host.right + 1 && tip.tip.bottom <= tip.host.bottom + 1,
          `${name}: a tap on a zero reads it out inside the view ("${tip.text.slice(0, 40)}")`);
        await shot(`${label}-${name}-zero`);
      }
    }

    // 5) the dependency wheel: stacked, pinched, entered, searched
    await open("view=wheel");
    await until("!!window.__eddieMap && !!__vm.box('.map-canvas')", `${name}: the wheel`);
    await sleep(700);
    await evaluate("__vm.scrollTo('.map-canvas', 'center')");
    await sleep(150);
    const mc = await evaluate("__vm.box('.map-canvas')");
    check(!!mc && Math.abs(mc.w - W) <= 1 && mc.h >= 219 && mc.h <= 0.75 * m.ih + 1, `${name}: the wheel is full width and ${mc ? Math.round(mc.h) : 0} px tall`);
    const stack = await evaluate("__vm.collisions(['.search', '.crumbs', '.map-canvas', '.view:not(.view-off) .map-hint', '.view:not(.view-off) .legend'])");
    check(stack.length === 0, `${name}: search, crumbs, wheel, hint and legend are stacked${stack.length ? ` but overlap: ${stack.join("; ")}` : ""}`);
    const part = await evaluate(`(() => { const b = __vm.box('.map-canvas'); for (const fy of [0.5, 0.35, 0.65, 0.25, 0.75]) for (const fx of [0.5, 0.3, 0.7, 0.2, 0.8, 0.4, 0.6]) {
      const n = window.__eddieMap.pick(b.w * fx, b.h * fy); if (n && n.kind !== 'root' && n.kind !== 'decl' && n.kind !== 'more') return [b.x + b.w * fx, b.y + b.h * fy, n.label]; } return null; })()`);
    if (part) {
      const depth = await evaluate("window.__eddieMap.path().length");
      await (dev.touch ? tap(part.slice(0, 2)) : mouseAt(part.slice(0, 2)));
      await until(`window.__eddieMap.path().length > ${depth}`, `${name}: a tap on ${part[2]} to enter it`);
      check(true, `${name}: a tap on a part of the wheel enters it (${part[2]})`);
      await sleep(900);
    } else check(false, `${name}: a part of the wheel to tap`);
    if (dev.touch) {
      await evaluate("__vm.scrollTo('.map-canvas', 'center')");
      await sleep(150);
      const mc2 = await evaluate("__vm.box('.map-canvas')");
      const s0 = (await evaluate("window.__eddieMap.frame()")).scale;
      await pinch([mc2.x + mc2.w / 2, mc2.y + mc2.h / 2], 30, Math.min(140, mc2.w * 0.4, mc2.h * 0.45));
      await sleep(400);
      const s1 = (await evaluate("window.__eddieMap.frame()")).scale;
      check(s1 > s0 * 1.3, `${name}: two fingers zoom the wheel (scale ${s0.toFixed(2)} to ${s1.toFixed(2)})`);
    }
    await shot(`${label}-${name}-wheel-touched`);
    if (dev.touch) {
      // after the pinch, the search runs on the wheel in a fresh tab (see freshTab)
      await freshTab(dev);
      await open("view=wheel");
      await until("!!window.__eddieMap && !!__vm.box('.map-canvas')", `${name}: the wheel again, in a fresh tab`);
      await sleep(700);
    }
    check(await press(dev, ".search input"), `${name}: tapped the search box`);
    await send("Input.insertText", { text: "allChi" });
    await until("!!__vm.box('.search-hits')", `${name}: search results`);
    const moved = await evaluate(`(() => { const b = __vm.box('.map-canvas'); const hits = __vm.box('.search-hits'); const input = __vm.box('.search input');
      return { canvasTop: b.y, hitsTop: hits.y, inputBottom: input.bottom, fontSize: parseFloat(getComputedStyle(document.querySelector('.search input')).fontSize) }; })()`);
    const before = await evaluate("__vm.box('.crumbs')?.y ?? null");
    check(moved.hitsTop >= moved.inputBottom - 1 && moved.hitsTop < moved.canvasTop + 40, `${name}: search results open over the wheel, under the box`);
    if (dev.touch) check(moved.fontSize >= 16, `${name}: the search box uses ${moved.fontSize}px type (iOS zooms the page below 16)`);
    await shot(`${label}-${name}-search`);
    await key("Escape", 27);
    await until("!__vm.box('.search-hits')", `${name}: Escape to close the results`);
    check((await evaluate("__vm.box('.crumbs')?.y ?? null")) === before, `${name}: the results did not push the page down`);
    await fits(name, dev, "the wheel, entered and searched");

    // 6) the film: an inline poster card, and a lightbox inside the screen
    if (film.available) {
      await open("");
      await ready();
      await until("!!document.querySelector('[data-testid=film-card], [data-testid=film-pill]')", `${name}: the film card`);
      check(await evaluate("!!document.querySelector('[data-testid=film-card]') && !document.querySelector('[data-testid=film-pill]')"), `${name}: the film shows as a poster card, not the pill`);
      await evaluate("__vm.scrollTo('[data-testid=film-card]', 'center')");
      await shot(`${label}-${name}-film-card`);
      check(await press(dev, "[data-testid=film-card] .film-open"), `${name}: tapped the film`);
      await until("!!document.querySelector('dialog[open][data-testid=film-modal]') && !!document.querySelector('[data-testid=film-video], [data-testid=film-iframe]')", `${name}: the lightbox`);
      await sleep(500);
      const dlg = await evaluate("({ d: __vm.box('dialog[open]'), iw: innerWidth, ih: innerHeight, inner: (() => { const d = document.querySelector('dialog[open]'); return d ? d.scrollHeight - d.clientHeight : 0; })() })");
      check(!!dlg.d && dlg.d.x >= -1 && dlg.d.y >= -1 && dlg.d.right <= W + 1 && dlg.d.bottom <= dlg.ih + 1 && dlg.inner <= 1,
        `${name}: the lightbox fits the screen (${dlg.d ? `${Math.round(dlg.d.w)}x${Math.round(dlg.d.h)}` : "none"})`);
      await shot(`${label}-${name}-film-lightbox`);
      check(await press(dev, ".film-close"), `${name}: tapped the x`);
      await until("!document.querySelector('dialog[open]')", `${name}: the x to close the film`);
    }

    // 6b) the proof in 20 steps: one flowing column, every card within the screen, a tap on a step opens
    //     its chapter and the pill says where it went
    await open("view=summary");
    await until("document.querySelectorAll('[data-testid=summary-step]').length > 0", `${name}: the summary`);
    await sleep(500);
    await fits(name, dev, "the summary");
    const cards = await evaluate(`(() => { const all = [...document.querySelectorAll('[data-testid=summary-step]')].map((el) => __vm.box(el));
      return { n: all.length, inside: all.filter((b) => b && b.x >= -1 && b.right <= innerWidth + 1).length,
               open: (() => { const b = __vm.box('[data-testid=summary-step-open]'); return b ? Math.round(b.h) : 0; })() }; })()`);
    check(cards.n === chapters.length && cards.inside === cards.n, `${name}: the summary shows ${cards.n} steps, all inside the screen`);
    if (dev.touch) check(cards.open >= 40, `${name}: a step's open target is ${cards.open} px tall`);
    // book v3 and the remark crosswalk: the new blocks stay inside the screen, and their targets are tappable
    const v3 = await evaluate(`(() => {
      const inside = (sel) => [...document.querySelectorAll(sel)].map((el) => __vm.box(el)).filter((b) => b && b.w > 0)
        .every((b) => b.x >= -1 && b.right <= innerWidth + 1);
      const deep = __vm.box('[data-testid=step-deep-dive]');
      return { keys: document.querySelectorAll('[data-testid=step-key]').length, panel: !!document.querySelector('[data-testid=remark-panel]'),
               inside: inside('[data-testid=step-intuition]') && inside('[data-testid=remark-row]') && inside('[data-testid=summary-horizon]')
                 && inside('[data-testid=summary-arc]'),
               deep: deep ? Math.round(deep.h) : 0 }; })()`);
    if (v3.keys || v3.panel) {
      check(v3.inside, `${name}: the overview, the intuitions, the milestones and the horizon stay inside the screen`);
      if (dev.touch && v3.deep) check(v3.deep >= 36, `${name}: Deep dive is ${v3.deep} px tall`);
    }
    await shot(`${label}-${name}-summary`);
    const target = chapters[Math.min(2, chapters.length - 1)];
    await evaluate(`__vm.scrollTo('[data-testid=summary-step][data-step="${target.chapter}"]', 'center')`);
    await sleep(250);
    check(await press(dev, `[data-testid=summary-step][data-step="${target.chapter}"] [data-testid=summary-step-open]`), `${name}: tapped step ${target.chapter}`);
    await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(target.slug)}`, `${name}: the step to open its chapter`);
    await until("(() => { const b = __vm.box('[data-testid=jump-hint]'); return !!b && b.y >= 0 && b.bottom <= innerHeight; })() || (() => { const b = __vm.box('.side'); return !!b && b.y < innerHeight; })()",
      `${name}: the pill (or the guide) after a step`);
    check(true, `${name}: a step of the summary opened chapter ${target.chapter}`);

    // 7) the findings card opens in the flow, with its chart inside it
    await open("freeze=12.5");
    await ready();
    check(await press(dev, "[data-testid=findings-toggle]"), `${name}: opened What we found`);
    await until("!!__vm.box('.strip-card')", `${name}: the findings card`);
    const card = await evaluate(`({ card: __vm.box('.strip-card'), chart: __vm.box('.spectrum canvas'), hits: __vm.collisions(${JSON.stringify(CONTROLS)}), host: __vm.box('.strip-host') })`);
    check(!!card.card && card.card.y >= card.host.bottom - 1 && card.chart.w <= card.card.w + 1 && card.hits.length === 0,
      `${name}: the findings card opens below the view with its chart inside (${card.chart ? Math.round(card.chart.w) : 0} of ${card.card ? Math.round(card.card.w) : 0} px)${card.hits.length ? `; overlaps ${card.hits.join("; ")}` : ""}`);
    await evaluate("__vm.scrollTo('.strip-card', 'start')");
    await shot(`${label}-${name}-findings`);
    await fits(name, dev, "the findings card open");

    // 8) the tour on a running clock: Play brings the view on screen, runs, and stops
    await open("");
    await ready();
    check(await press(dev, "[data-testid=tour-play]"), `${name}: started the visual tour`);
    await until("window.__eddieStrip.tour().playing && window.__eddieStrip.tour().t > 0.3", `${name}: the tour's clock to run`);
    await sleep(700);
    const seen = await evaluate("(() => { const h = __vm.box('.strip-host'); return h.y > -2 && h.bottom <= innerHeight + 2; })()");
    check(seen, `${name}: starting the tour brought the whole view on screen`);
    check(await press(dev, "[data-testid=tour-play]"), `${name}: stopped the tour`);
    await until("window.__eddieStrip.tour().t === null", `${name}: the tour to stop`);

    // 9) turning the phone: the same page re-lays itself out and the 3D view follows
    if (dev.touch && dev.height > dev.width) {
      await open("freeze=12.5");
      await ready();
      await emulate(dev, true);
      await sleep(900);
      const turned = await evaluate(`(() => { const c = document.querySelector('.strip-host canvas'); const ratio = window.__eddieStrip.state().pixelRatio;
        return { layout: document.documentElement.dataset.layout, sw: document.documentElement.scrollWidth, iw: innerWidth, cw: c.clientWidth, bw: c.width, ratio }; })()`);
      check(turned.layout === "compact" && turned.iw === dev.height && turned.sw <= dev.height + 1 && Math.abs(turned.cw - turned.iw) <= 1 && Math.abs(turned.bw - turned.cw * turned.ratio) <= 2,
        `${name}: turned sideways, the page stays compact and the 3D view redraws at ${turned.cw} px (buffer ${turned.bw} at ratio ${turned.ratio})`);
      await shot(`${label}-${name}-turned`);
      await emulate(dev);
    }

    // 10) a theorem in the guide opens its declaration with the head on screen
    await open(`freeze=12.5&chapter=${last}`);
    await ready();
    await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(last)}`, `${name}: the Main chapter`);
    if (await evaluate("!!document.querySelector('.guide .theorem-name')")) {
      check(await press(dev, ".guide .theorem-name"), `${name}: tapped a theorem in the guide`);
      await until("/Declaration/.test(document.querySelector('.side-tabs [role=tab][aria-selected=true]')?.textContent ?? '') && !!__vm.box('.insp-head')", `${name}: the declaration`);
      await sleep(400);
      const head = await evaluate("({ head: __vm.box('.insp-head'), side: __vm.box('.side') })");
      check(!!head.head && head.head.y >= 0 && head.head.y <= 140 && Math.abs(head.side.y) <= 2, `${name}: the declaration opens with its head at the top (${head.head ? Math.round(head.head.y) : "?"} px)`);
      await shot(`${label}-${name}-declaration`);
      await fits(name, dev, "a declaration open");
    } else note(`${name}: the Main chapter lists no theorem to tap`);

    // 11) on the narrowest screen, every chapter guide and a declaration from each chapter fit it
    if (name === sweepOn) {
      const tooWide = [];
      const decls = [];
      for (const c of [{ slug: null, chapter: "contents" }, ...chapters]) {
        await open(`view=wheel${c.slug ? `&chapter=${c.slug}` : ""}`);
        await until(c.slug ? `document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(c.slug)}` : "!!document.querySelector('[data-testid=atlas-contents]')", `${name}: chapter ${c.chapter}`);
        await sleep(250);
        const w = await evaluate(`({ iw: innerWidth, sw: document.documentElement.scrollWidth, off: __vm.offenders(${W}, 2) })`);
        if (w.iw !== W || w.sw > W + 1 || w.off.length) tooWide.push(`chapter ${c.chapter} (${w.off.join(", ") || `page ${w.sw} px`})`);
        if (c.slug) {
          const d = await (await fetch(`${base}/api/chapters/${c.slug}`)).json();
          const ids = [...(d.final_theorems ?? []), ...(d.bottlenecks ?? [])].map((t) => t.id).slice(0, 1).concat((d.witnesses ?? []).map((x) => x.decl_id).slice(0, 1));
          decls.push(...ids.filter((id) => id != null));
        }
      }
      check(tooWide.length === 0, `${name}: all ${chapters.length} chapter guides and the contents fit the screen${tooWide.length ? `; too wide: ${tooWide.join("; ")}` : ""}`);
      const wideDecls = [];
      for (const id of [...new Set(decls)]) {
        await open(`view=wheel&decl=${id}`);
        await until("!!document.querySelector('.insp-head')", `${name}: declaration ${id}`);
        await sleep(250);
        const w = await evaluate(`({ iw: innerWidth, sw: document.documentElement.scrollWidth, off: __vm.offenders(${W}, 2) })`);
        if (w.iw !== W || w.sw > W + 1 || w.off.length) wideDecls.push(`${id} (${w.off.join(", ") || `page ${w.sw} px`})`);
      }
      check(wideDecls.length === 0, `${name}: ${new Set(decls).size} declarations (the chapters' theorems and witnesses) fit the screen${wideDecls.length ? `; too wide: ${wideDecls.join("; ")}` : ""}`);
    }
  }

  // laptops keep the desktop layout; their overlays are measured for the follow-up, never failed here
  for (const [w, h] of LAPTOPS) {
    await emulate({ width: w, height: h, dpr: 1, touch: false });
    for (const [mode, hash] of [["zeta", "freeze=12.5"], ["wave", "freeze=12.5&mode=wave"]]) {
      await open(hash);
      if (!(await ready())) continue;
      await sleep(300);
      const hits = await evaluate(`__vm.collisions(${JSON.stringify(OVERLAYS)})`);
      const layout = await evaluate("document.documentElement.dataset.layout ?? 'none'");
      note(`laptop ${w}x${h} ${mode}: layout ${layout}; ${hits.length ? `overlapping: ${hits.join("; ")}` : "no overlaps"}`);
      if (mode === "wave") await shot(`${label}-laptop-${w}x${h}-wave`);
    }
  }

  // frozen desktop frames for a pixel diff between two builds (with reduced motion, so the gate pin's
  // CSS ring, which a frozen clock does not stop, is still too)
  if (args["desktop-frames"]) {
    await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
    // #cinema at five points of the 40 s tour, and its drawer on the last chapter (where the guide must read as before)
    const frames = [["strip", "freeze=12.5"], ["wave", "freeze=12.5&mode=wave"], ["wheel", "view=wheel"], ["chapter", `freeze=12.5&chapter=${last}`], ["cinema", "cinema&freeze=12.5&tour=20.8"],
      ["cinema-t4", "cinema&freeze=12.5&tour=4"], ["cinema-t12", "cinema&freeze=12.5&tour=12.5"], ["cinema-t30", "cinema&freeze=12.5&tour=30"], ["cinema-t39", "cinema&freeze=12.5&tour=39.5"],
      ["cinema-drawer", `cinema&freeze=12.5&chapter=${last}`]];
    for (const [w, h] of [[1920, 1080], [1440, 900], [1280, 800]]) {
      await emulate({ width: w, height: h, dpr: 1, touch: false });
      for (const [what, hash] of frames) {
        await open(hash);
        if (what === "wheel") {
          await until("!!document.querySelector('.view:not(.view-off) .legend')", "the wheel");
          await sleep(1200);
        } else {
          await ready();
          if (what === "chapter" || what === "cinema-drawer") await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(last)}`, "the chapter");
          await sleep(500);
        }
        await shot(`${label}-desk-${w}x${h}-${what}`);
      }
    }
    await send("Emulation.setEmulatedMedia", { features: [] });
    note("desktop frames written");
  }

  if (!shotsOnly) check(errors.length === 0, `no console errors${errors.length ? `: ${errors.slice(0, 5).join(" | ")}` : ""}`);
  else if (errors.length) note(`console errors: ${errors.slice(0, 5).join(" | ")}`);
  ws.close();
}

main()
  .catch((e) => {
    failures.push(`FAIL ${e.message}`);
    console.log(`FAIL ${e.message}`);
  })
  .finally(() => {
    browser.kill();
    console.log(`${failures.length ? "FAILED" : "PASSED"}: ${notes.length} checks ok, ${failures.length} failed; screenshots in ${out}`);
    process.exit(failures.length ? 1 : 0);
  });
