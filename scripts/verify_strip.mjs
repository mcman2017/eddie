#!/usr/bin/env node
// Drives headless Chrome over the DevTools protocol to check the 3D critical strip end to end:
// WebGL comes up on a light sky, every mode and camera preset renders, a beacon click opens its
// chapter, the visual tour and its five shots land on their frames (and the tour and its voice start
// with the click), the findings card opens on top, Eddie in the top bar goes home, the panel starts as a
// rail and opens as a sidebar whose border drags, a chapter shows what was verified before what was
// rejected, the capture layout puts the drawer away, and nothing logs an error. Loopback only; needs Node 22+ (built-in
// WebSocket and fetch) and a running app (make api after npm --prefix web run build, or make dev).
//
//   node scripts/verify_strip.mjs [--base http://127.0.0.1:8765] [--out data/verify] [--port 9333]
//   ... --proof-shots slug,slug [--shot-label after] [--shot-height 5200] [--shots-only 1]
//       tall screenshots of those chapters' guide (proof and Lean audit views when a proof is served), so a
//       whole chapter reads in one image; --shots-only skips the checks (a "before" server without proofs)
//
// Screenshots land in --out (git-ignored under data/). Frame times measured here come from
// software GL and say nothing about the recording machine.

import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const args = Object.fromEntries(process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]]] : acc), []));
const base = args.base ?? "http://127.0.0.1:8765";
const out = resolve(args.out ?? "data/verify");
const port = Number(args.port ?? 9333);
const chrome = args.chrome ?? "google-chrome";
if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(base)) throw new Error("--base must be a loopback address");
mkdirSync(out, { recursive: true });

const browser = spawn(chrome, [
  "--headless=new", `--user-data-dir=${out}/chrome-profile`, `--remote-debugging-port=${port}`, "--remote-debugging-address=127.0.0.1",
  "--window-size=1920,1080", "--force-device-scale-factor=1", "--hide-scrollbars", "--force-color-profile=srgb", "--disable-lcd-text",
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

async function connect() {
  for (let i = 0; i < 60; i++) {
    try {
      const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: "PUT" })).json();
      return target.webSocketDebuggerUrl;
    } catch {
      await sleep(250);
    }
  }
  throw new Error("Chrome did not open its debugging port");
}

async function main() {
  const ws = new WebSocket(await connect());
  await new Promise((r, j) => {
    ws.onopen = r;
    ws.onerror = j;
  });
  let next = 0;
  const waiting = new Map();
  const errors = [];
  ws.onmessage = (m) => {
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
  const ready = () => until("document.documentElement.dataset.strip === 'ready' && window.__eddieStrip.settled()", "the strip to settle");
  const shot = async (name) => {
    const { data } = await send("Page.captureScreenshot", { format: "png" });
    writeFileSync(`${out}/${name}.png`, Buffer.from(data, "base64"));
  };
  const press = async (key, code) => {
    for (const type of ["keyDown", "keyUp"]) await send("Input.dispatchKeyEvent", { type, key, code: key, windowsVirtualKeyCode: code });
  };
  // mean luminance (0..1) of a small square of the page as it is actually drawn
  const luminance = async (x, y, size = 24) => {
    const { data } = await send("Page.captureScreenshot", { format: "png", clip: { x, y, width: size, height: size, scale: 1 } });
    return evaluate(`new Promise((done) => { const img = new Image(); img.onload = () => { const c = document.createElement('canvas'); c.width = img.width; c.height = img.height; const g = c.getContext('2d'); g.drawImage(img, 0, 0); const d = g.getImageData(0, 0, c.width, c.height).data; let s = 0; for (let i = 0; i < d.length; i += 4) s += 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2]; done(s / (d.length / 4) / 255); }; img.src = 'data:image/png;base64,${data}'; })`);
  };
  // a click lands where the element is drawn: one scrolled out of its panel (a long chapter, a tall summary) is
  // brought into view first, and an element already in view is clicked where it is
  const click = async (selector) => {
    const box = await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return null;
      let r = el.getBoundingClientRect(); if (r.top < 0 || r.bottom > innerHeight) { el.scrollIntoView({ block: 'center' }); r = el.getBoundingClientRect(); }
      return [r.left + r.width / 2, r.top + r.height / 2]; })()`);
    if (!box) return false;
    for (const type of ["mouseMoved", "mousePressed", "mouseReleased"]) {
      await send("Input.dispatchMouseEvent", { type, x: box[0], y: box[1], button: type === "mouseMoved" ? "none" : "left", clickCount: type === "mouseMoved" ? 0 : 1 });
    }
    return true;
  };
  // Waits until an element stops moving: a click is sent to where the element was when its box was read, and on a
  // slow link (a port-forward to the cluster) the math fonts and lazy figures above it arrive late and move it.
  // So: every font loaded, then the same place on three reads in a row.
  const still = async (selector, ms = 12000) => {
    await evaluate("Promise.race([document.fonts.ready.then(() => true), new Promise((r) => setTimeout(() => r(false), 8000))])");
    const read = () => evaluate(`(() => { const r = document.querySelector(${JSON.stringify(selector)})?.getBoundingClientRect(); return r ? [Math.round(r.left), Math.round(r.top)] : null; })()`);
    const t0 = Date.now();
    let last = await read();
    let same = 0;
    while (Date.now() - t0 < ms) {
      await sleep(200);
      const now = await read();
      same = last && now && last[0] === now[0] && last[1] === now[1] ? same + 1 : 0;
      if (same >= 2) return true;
      last = now;
    }
    return false;
  };
  // Stamps the next click on Play inside the page: when it landed, the first frame after it, and how many
  // frames ran before the tour's clock first stepped. Software GL here can stall every frame (or the whole
  // page) for a second after a click, so the tour is judged against frames, never against wall time alone.
  const probeTourClick = () => evaluate(`(() => { const m = window.__tourStart = { click: 0, frame: 0, moved: 0, held: 0 };
    document.querySelector('[data-testid=tour-play]').addEventListener('click', () => { m.click = performance.now(); }, { capture: true, once: true });
    const loop = () => {
      if (m.click && !m.frame) m.frame = performance.now();
      if (m.click && window.__eddieStrip.tour().t > 0) { m.moved = performance.now(); return; }
      if (m.click) m.held++;
      requestAnimationFrame(loop);
    };
    requestAnimationFrame(loop); })()`);
  // a short left-button drag across the canvas from (x, y): the camera turns, as under a hand
  const drag = async (x, y) => {
    await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y, button: "none" });
    await send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
    for (let k = 1; k <= 6; k++) await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: x + 25 * k, y: y + 6 * k, button: "left", buttons: 1 });
    await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: x + 150, y: y + 36, button: "left", clickCount: 1 });
  };

  // the panel of the desktop stage: collapsed to a rail or open as a sidebar, where it is and how wide
  const sidebar = () => evaluate(`(() => { const stage = document.querySelector('.stage'), a = document.querySelector('.side'), box = a.getBoundingClientRect();
    const host = document.querySelector('.strip-host'), rail = document.querySelector('[data-testid=side-rail]');
    return { side: stage.dataset.side ?? null, left: Math.round(box.left), width: Math.round(box.width), hidden: a.inert && getComputedStyle(a).visibility === 'hidden',
             host: host ? Math.round(host.getBoundingClientRect().width) : 0, rail: rail ? Math.round(rail.getBoundingClientRect().width) : 0,
             tab: document.querySelector('.side-tabs [role=tab][aria-selected=true]')?.textContent ?? '', hash: location.hash }; })()`);
  // the 3D view's drawing buffer is as wide as the box it is shown in (it follows the panel's border)
  const viewFits = "(() => { const h = document.querySelector('.strip-host'), c = h?.querySelector('canvas'); return !!c && Math.abs(c.width - h.clientWidth) <= 1; })()";
  // drags the border between the view and the panel to x, as a hand would: press on it, move in steps, let go
  const dragBorder = async (x) => {
    const from = await evaluate("(() => { const r = document.querySelector('[data-testid=side-resizer]')?.getBoundingClientRect(); return r ? [r.left + r.width / 2, r.top + r.height / 2] : null; })()");
    if (!from) return false;
    await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: from[0], y: from[1], button: "none" });
    await send("Input.dispatchMouseEvent", { type: "mousePressed", x: from[0], y: from[1], button: "left", clickCount: 1 });
    for (let k = 1; k <= 8; k++) await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: from[0] + ((x - from[0]) * k) / 8, y: from[1] + 3 * k, button: "left", buttons: 1 });
    await send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y: from[1] + 24, button: "left", clickCount: 1 });
    return true;
  };
  // where a step of the 20 steps is drawn, against the panel section that scrolls it
  const stepInView = (step) => evaluate(`(() => { const r = document.querySelector('[data-testid=summary-step][data-step="${step}"]')?.getBoundingClientRect(), s = document.querySelector('.side-steps')?.getBoundingClientRect();
    return !!r && !!s && r.top >= s.top - 2 && r.top < s.bottom; })()`);
  const stepsBack = "(() => { const s = document.querySelector('.side-steps'); return !!s && !s.classList.contains('side-steps-off') && document.querySelector('.stage').dataset.side === 'open'; })()";

  await send("Page.enable");
  await send("Runtime.enable");
  await send("Log.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });

  // tall screenshots of whole chapters (the guide scrolls inside the side panel, so the viewport grows instead)
  const proofShots = async () => {
    const slugs = String(args["proof-shots"] ?? "").split(",").map((x) => x.trim()).filter(Boolean);
    const label = args["shot-label"] ?? "after";
    const height = Number(args["shot-height"] ?? 5200);
    for (const slug of slugs) {
      await send("Emulation.setDeviceMetricsOverride", { width: 1920, height, deviceScaleFactor: 1, mobile: false });
      await open(`freeze=12.5&chapter=${slug}`);
      await ready();
      await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(slug)}`, `the ${slug} guide`);
      const hasProof = await evaluate("!!document.querySelector('[data-testid=proof-view]')");
      if (hasProof) await until("document.querySelectorAll('.guide .math-prose .katex').length > 0", `${slug}'s math to typeset`);
      await sleep(400);
      await shot(`${label}-${slug}${hasProof ? "-proof" : ""}`);
      if (hasProof) {
        await open(`freeze=12.5&chapter=${slug}&guide=human`);
        await ready();
        await until("!!document.querySelector('[data-testid=human-proof]')", `${slug}'s human proof`);
        await sleep(400);
        await shot(`${label}-${slug}-human`);
        await open(`freeze=12.5&chapter=${slug}&guide=audit`);
        await ready();
        await until("!!document.querySelector('[data-testid=lean-source]')", `${slug}'s audit view`);
        await sleep(300);
        await shot(`${label}-${slug}-audit`);
      }
      check(true, `tall screenshots of ${slug} (${hasProof ? "proof and audit views" : "the guide as served"})`);
    }
    await send("Emulation.setDeviceMetricsOverride", { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
  };
  if (args["shots-only"]) {
    await proofShots();
    ws.close();
    return;
  }

  // 1) WebGL and the first frame
  await open("freeze=12.5");
  if (!(await ready())) throw new Error(`the strip never became ready (errors: ${errors.join(" | ") || "none"})`);
  const gl = await evaluate("(() => { const c = document.createElement('canvas').getContext('webgl2'); const e = c && c.getExtension('WEBGL_debug_renderer_info'); return c ? (e ? c.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'webgl2') : null; })()");
  check(!!gl, `WebGL 2 context (${gl})`);
  check((await evaluate("[innerWidth, innerHeight].join('x')")) === "1920x1080", "viewport is 1920x1080");
  const state = await evaluate("window.__eddieStrip.state()");
  check(state.renderer.triangles > 50000 && state.renderer.calls >= 6, `scene drawn: ${state.renderer.triangles} triangles in ${state.renderer.calls} calls`);
  check((await evaluate("document.querySelectorAll('[data-testid=beacon]').length")) === (await evaluate("fetch('/api/chapters').then(r => r.json()).then(j => j.chapters.length)")), "one beacon label per chapter");
  // light theme: the sky of the 3D view (a corner the model never reaches) and the page are paper
  const sky = await luminance(40, 300);
  check(sky > 0.9, `the 3D sky is light (luminance ${sky.toFixed(2)})`);
  check((await evaluate("getComputedStyle(document.documentElement).colorScheme")) === "light", "the page declares a light colour scheme");
  check(await evaluate("!!document.querySelector('[data-testid=strip-legend] .legend-ramp') && document.querySelectorAll('[data-testid=strip-legend] .act-chip').length === 4"), "the legend shows the height ramp and the four acts");
  const gate = await evaluate("fetch('/api/landscape').then(r => r.json()).then(j => j.gate)");
  check(!!gate && (await evaluate("document.querySelector('[data-testid=gate-mark]')?.textContent ?? ''")).includes(`gates ${gate.share.toFixed(1)}%`), `the gate theorem is marked on its chapter (${gate?.full_name}, ${gate?.share.toFixed(1)}%)`);
  check(await click("[data-testid=findings-toggle]"), "opened the findings card");
  const takeaway = await evaluate("fetch('/api/landscape').then(r => r.json()).then(j => j.takeaway)");
  check(!!takeaway && (await evaluate("document.querySelector('[data-testid=takeaway]')?.textContent")) === takeaway, "the findings card leads with the takeaway built from the numbers");
  await sleep(150);
  await shot("21-findings");
  check(await click("[data-testid=findings-toggle]"), "closed the findings card");
  await sleep(100);
  await shot("01-strip-overview");

  // 1b) with the panel open, below about 1900 px wide the findings card opens over the caption (and below
  //     about 1520 over the film card): it must be the box on top. The caption takes no pointer events, so it
  //     is given them for the probe only; elementFromPoint then names whichever box is painted on top.
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  await open("freeze=12.5&panel=guide");
  await ready();
  check(await click("[data-testid=findings-toggle]"), "opened the findings card at 1440x900");
  await sleep(150);
  const onTop = await evaluate(`(() => {
    const c = document.querySelector('.strip-card')?.getBoundingClientRect();
    if (!c) return { caption: 'no card', film: 'no card' };
    const probe = (sel) => {
      const el = document.querySelector(sel);
      if (!el) return 'absent';
      const r = el.getBoundingClientRect();
      const x0 = Math.max(c.left, r.left), x1 = Math.min(c.right, r.right), y0 = Math.max(c.top, r.top), y1 = Math.min(c.bottom, r.bottom);
      if (x1 - x0 < 4 || y1 - y0 < 4) return 'apart';
      const was = el.style.pointerEvents;
      el.style.pointerEvents = 'auto';
      const hit = document.elementFromPoint((x0 + x1) / 2, (y0 + y1) / 2);
      el.style.pointerEvents = was;
      return hit?.closest('.strip-card') ? 'card' : hit?.closest(sel) ? 'the other box' : (hit?.tagName ?? 'nothing').toLowerCase();
    };
    return { caption: probe('.strip-caption'), film: probe('.film-card, .film-pill') };
  })()`);
  check(onTop.caption === "card", `at 1440 px, beside the open panel, the findings card opens over the caption (at their overlap: ${onTop.caption})`);
  check(onTop.film === "card" || onTop.film === "apart" || onTop.film === "absent", `at 1440 px the findings card opens over the film card (${onTop.film})`);
  await shot("21b-findings-1440");
  check(await click("[data-testid=findings-toggle]"), "closed the findings card at 1440x900");
  await send("Emulation.setDeviceMetricsOverride", { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });

  // 1c) the panel is a sidebar. The start page has it collapsed to a rail that names its three sections; a
  //     section opens it on the right, pushing the view; its border drags (left for a wider panel, right for a
  //     narrower one) between two limits; the collapse button puts it away. All on a live page, never frozen:
  //     the 3D view has to follow every width by itself.
  const sum = await evaluate("fetch('/api/summary').then(r => r.json())");
  const W = 1920;
  await open("");
  await ready();
  let sb = await sidebar();
  const railNames = await evaluate("[...document.querySelectorAll('[data-testid=side-rail] .rail-tab')].map((b) => b.textContent)");
  check(sb.side === "closed" && sb.hidden && sb.rail > 0 && sb.host + sb.rail === W && !/panel=/.test(sb.hash),
    `the start page keeps the panel collapsed: the view is ${sb.host} px wide beside a ${sb.rail} px rail`);
  check(railNames.join("|") === "Chapter guide|Declaration|Proof in 20 steps", `the rail names the panel's three sections (${railNames.join(", ")})`);
  check(await evaluate("document.querySelectorAll('.view-tabs [role=tab]').length === 2 && !document.querySelector('[data-testid=view-summary]')"),
    "the stage's tabs are the strip and the wheel: the 20 steps are no longer a button there");
  await shot("28-panel-collapsed");
  check(await click("[data-testid=rail-steps]"), "clicked Proof in 20 steps on the rail");
  await until(`document.querySelectorAll('[data-testid=summary-step]').length === ${sum.steps.length} && ${stepsBack}`, "the panel to open on the 20 steps");
  await until(viewFits, "the 3D view to follow the opened panel");
  sb = await sidebar();
  check(sb.side === "open" && !sb.hidden && sb.left + sb.width === W && sb.width === 600 && sb.host === W - 600 && /Proof in 20 steps/.test(sb.tab) && /panel=steps/.test(sb.hash),
    `it opens on the right, ${sb.width} px wide, and pushes the view to ${sb.host} px; its section is in the URL (${sb.hash})`);
  check((await evaluate("[...document.querySelectorAll('.side-tabs [role=tab]')].map((b) => b.textContent).join('|')")) === "Chapter guide|Declaration|Proof in 20 steps",
    "Proof in 20 steps is a section of the panel, beside Declaration");
  check(await evaluate("document.querySelector('[data-testid=summary-view]').dataset.layout === 'column' && !document.querySelector('[data-testid=step-rail]')"),
    "at that width the 20 steps read as one column");
  await sleep(300);
  await shot("29-panel-steps");
  // where the 20 steps come from: said ahead of the overview, with a link to the remark itself
  if (sum.crosswalk?.source) {
    const src = sum.crosswalk.source;
    const origin = await evaluate(`(() => { const o = document.querySelector('[data-testid=summary-origin]'); if (!o) return null;
      const a = o.querySelector('[data-testid=summary-origin-link]'), head = document.querySelector('[data-testid=summary-arc]');
      const r = o.getBoundingClientRect(), s = document.querySelector('.side').getBoundingClientRect();
      return { text: o.textContent, href: a?.getAttribute('href') ?? '', target: a?.target ?? '', rel: a?.rel ?? '',
               first: !head || !!(o.compareDocumentPosition(head) & Node.DOCUMENT_POSITION_FOLLOWING), inside: r.left >= s.left && r.right <= s.right + 1 }; })()`);
    check(!!origin && origin.href === src.url && origin.target === "_blank" && /noreferrer/.test(origin.rel),
      `the 20 steps say where they come from, with a link to the remark itself (${origin?.href})`);
    check(!!origin && origin.text.includes(src.author) && origin.text.includes(`${src.pages}-page`) && origin.text.includes(`${sum.crosswalk.milestones.length} milestones`) && origin.first && origin.inside,
      `the note names ${src.author}'s ${src.pages}-page remark and its ${sum.crosswalk.milestones.length} milestones, ahead of the overview`);
    check(!!origin && !/claude|anthropic|openai/i.test(origin.text), "the note names no assistant or company");
    check(await click("[data-testid=summary-origin-milestones]"), "clicked 'see the milestones' in the note");
    if (await until("(() => { const p = document.querySelector('[data-testid=remark-panel]')?.getBoundingClientRect(), s = document.querySelector('.side-steps').getBoundingClientRect(); return !!p && p.top >= s.top - 2 && p.top < s.bottom; })()", "the milestones to come into view")) {
      check(true, "'see the milestones' goes to the remark's milestones, each checked against the Lean");
    }
  }
  // the border: left for a wider panel (the 20 steps go from one column to the wide page with its step rail),
  // right for a narrower one, and neither side is squeezed past its limit
  check(await dragBorder(W - 1000), "dragged the border to the left");
  await until("document.querySelector('[data-testid=summary-view]').dataset.layout === 'wide'", "the wide page of the 20 steps");
  await until(viewFits, "the 3D view to follow the border");
  sb = await sidebar();
  check(Math.abs(sb.width - 1000) <= 2 && sb.left + sb.width === W && Math.abs(sb.host - (W - 1000)) <= 2,
    `dragging the border to the left widens the panel (${sb.width} px) and narrows the view (${sb.host} px)`);
  if (sum.mainline?.graph) {
    check((await evaluate("document.querySelectorAll('[data-testid=rail-mainline]').length")) === sum.mainline.graph.chapters_on_line.length,
      "on the wide page the step rail rings every chapter on the main line");
  }
  await evaluate("document.querySelector('.summary-scroll').scrollTo(0, 0)");
  await sleep(300);
  await shot("30-panel-wide");
  check(await dragBorder(W - 20), "dragged the border to the right, past the panel's least width");
  await sleep(250);
  await until(viewFits, "the 3D view to follow the border back");
  sb = await sidebar();
  const least = Number(await evaluate("document.querySelector('[data-testid=side-resizer]').getAttribute('aria-valuemin')"));
  check(sb.width === least && sb.left + sb.width === W && (await evaluate("(() => { const t = document.querySelector('.side-tabs'); return t.scrollWidth <= t.clientWidth; })()")),
    `dragging it to the right narrows the panel, never below ${least} px, where its three tabs still fit`);
  check(await evaluate("(() => { const s = document.querySelector('.summary-scroll'); return document.querySelector('[data-testid=summary-view]').dataset.layout === 'column' && s.scrollWidth <= s.clientWidth; })()"),
    "at its narrowest the 20 steps are one column with nothing cut off");
  check(await dragBorder(40), "dragged the border far to the left");
  await sleep(250);
  sb = await sidebar();
  check(sb.host >= 480 && sb.host <= 482 && sb.left + sb.width === W, `however far the border is dragged, the view keeps ${sb.host} px`);
  await evaluate("document.querySelector('[data-testid=side-resizer]').focus()");
  await press("End", 35);
  const keyEnd = await until(`Math.round(document.querySelector('.side').getBoundingClientRect().width) === ${least}`, "End to take the panel to its least width");
  await press("ArrowLeft", 37);
  const keyLeft = await until(`Math.round(document.querySelector('.side').getBoundingClientRect().width) === ${least + 32}`, "the left arrow to widen the panel one step");
  await press("Enter", 13);
  const keyEnter = await until("Math.round(document.querySelector('.side').getBoundingClientRect().width) === 600", "Enter to give the panel its first width");
  if (keyEnd && keyLeft && keyEnter) check(true, "the border answers the keyboard too: End, the left arrow and Enter");
  // put away and brought back, the panel is as it was left: its section, its width, its place on the page
  await evaluate("document.querySelector('.summary-scroll').scrollTo(0, 2400)");
  await sleep(200);
  const leftAt = await evaluate("document.querySelector('.summary-scroll').scrollTop");
  check(await click("[data-testid=side-collapse]"), "clicked the collapse button");
  await until("document.querySelector('.stage').dataset.side === 'closed'", "the panel to collapse");
  sb = await sidebar();
  check(sb.hidden && sb.host + sb.rail === W && !/panel=/.test(sb.hash) && (await evaluate("document.activeElement?.dataset.testid === 'side-open'")),
    "collapsed, the panel gives its width back to the view and leaves the URL, and the focus is on the button that reopens it");
  check(await click("[data-testid=side-open]"), "clicked the rail's open button");
  await until(stepsBack, "the panel to reopen");
  sb = await sidebar();
  check(/Proof in 20 steps/.test(sb.tab) && sb.width === 600 && leftAt > 0 && (await evaluate("document.querySelector('.summary-scroll').scrollTop")) === leftAt,
    `it reopens on the section, at the width and at the place it was left (${leftAt} px down the 20 steps)`);
  check(await click("[data-testid=side-tab-decl]"), "switched to the Declaration section");
  await until("!!document.querySelector('.side .inspector')", "the inspector");
  check(await click("[data-testid=side-tab-steps]"), "back to the 20 steps");
  await until(stepsBack, "the 20 steps to come back");
  check((await evaluate("document.querySelector('.summary-scroll').scrollTop")) === leftAt, "another section and back: the 20 steps are still where they were left");
  // an older link: #view=summary had the 20 steps on the stage. It opens them in the panel and is rewritten.
  await open("view=summary");
  await until(`document.querySelectorAll('[data-testid=summary-step]').length === ${sum.steps.length} && /panel=steps/.test(location.hash)`, "an older #view=summary link to open the 20 steps");
  sb = await sidebar();
  check(sb.side === "open" && /Proof in 20 steps/.test(sb.tab) && !/view=summary/.test(sb.hash), `an older #view=summary link opens the 20 steps in the panel and becomes ${sb.hash}`);


  // 2) every deterministic state
  const shots = [
    ["02-strip-dive", "freeze=12.5&cam=dive"], ["03-strip-finale", "freeze=12.5&cam=finale"],
    ["04-wave-live", "freeze=12.5&mode=wave"], ["05-wave-dead", "freeze=12.5&mode=wave&pop=dead"],
    ["06-wave-compare", "freeze=12.5&mode=wave&pop=compare"], ["07-wave-3-harmonics", "freeze=12.5&mode=wave&bands=3"],
    ["08-wave-dive", "freeze=12.5&mode=wave&cam=dive"], ["09-wheel", "view=wheel"],
  ];
  for (const [name, hash] of shots) {
    await open(hash);
    if (name === "09-wheel") await until("!!document.querySelector('.view:not(.view-off) .legend')", "the wheel");
    else await ready();
    await sleep(name === "09-wheel" ? 900 : 150);
    await shot(name);
    if (name === "09-wheel") {
      // the ring is the share of a part's chokepoint theorems Ember has read, and the legend says so with the counts
      const root = await evaluate("fetch('/api/map/node/0').then(r => r.json()).then(d => d.node)");
      const ring = await evaluate("document.querySelector('[data-testid=legend-ring]')?.textContent ?? ''");
      const said = /Read so far: ([\d,]+) of ([\d,]+)/.exec(ring);
      check(/chokepoint theorems/.test(ring) && /100 or more declarations depend on/.test(ring), "the wheel's legend says what a ring measures");
      check(!!said && Number(said[1].replaceAll(",", "")) === root.choke_read && Number(said[2].replaceAll(",", "")) === root.choke,
        `the legend's ring count is the API's (${root.choke_read} of ${root.choke} chokepoint theorems read)`);
      // each ring states its share as a number, inside its circle at the top; the arc runs that share from noon
      const shareText = (read, total) => (read >= total ? "100%" : read <= 0 ? "0%" : Math.floor((100 * read) / total) < 1 ? "<1%" : `${Math.floor((100 * read) / total)}%`);
      const wheel = await evaluate("fetch('/api/map/node/0').then(r => r.json())");
      const ringed = wheel.children.filter((c) => c.choke > 0 && c.live > 0);
      await until(`window.__eddieMap.rings().length >= ${ringed.length}`, "the rings' numbers");
      const rings = await evaluate("window.__eddieMap.rings()");
      const drawn = new Map(rings.map((r) => [r.label, r]));
      const wrong = ringed.filter((c) => drawn.get(c.label)?.text !== shareText(c.choke_read, c.choke));
      check(ringed.length > 0 && wrong.length === 0, `each of the ${ringed.length} circles with a ring shows its share as a number (${[...new Set(rings.map((r) => r.text))].join(", ")})`);
      check(rings.every((r) => Math.abs(r.x - r.cx) < 1 && r.y > r.cy - r.r && r.y < r.cy), "each number sits inside its circle, at the top");
      const rule = await evaluate("[[4, 5], [199, 200], [1, 500], [0, 7], [5, 5], [0, 0]].map(([a, b]) => window.__eddieMap.ringText(a, b))");
      check(JSON.stringify(rule) === JSON.stringify(["80%", "99%", "<1%", "0%", "100%", null]), `a ring's number is its share rounded down, and 100% only when all is read (${rule.join(", ")})`);
      const sweeps = await evaluate("[[4, 5], [5, 5], [0, 7], [199, 200], [1, 500]].map(([a, b]) => window.__eddieMap.ringSweep(a, b, 100))");
      check(Math.abs(sweeps[0] - 0.8 * 2 * Math.PI) < 1e-9 && sweeps[1] === 2 * Math.PI && sweeps[2] === 0 && sweeps[3] < 2 * Math.PI && sweeps[4] > 0,
        "a ring's arc runs its share of the circle from noon: 80% is four fifths, only a full share closes it, any share shows");
      // and so on down: a circle you have entered keeps its number under its title, and its parts show their own
      let inside = wheel.children.filter((c) => c.live > 0).sort((a, b) => b.live - a.live)[0];
      for (const [shotName, what] of [["09b-wheel-chapter", "a chapter"], ["09c-wheel-directory", "a directory"]]) {
        if (!inside) break;
        await open(`view=wheel&node=${inside.id}`);
        await until("!!window.__eddieMap && window.__eddieMap.rings().some((r) => r.entered) && window.__eddieMap.rings().some((r) => !r.entered)", `the wheel opened on ${what}`);
        await sleep(600);
        const deep = await evaluate("window.__eddieMap.rings()");
        const kids = (await evaluate(`fetch('/api/map/node/${inside.id}').then(r => r.json())`)).children;
        check(deep.some((r) => r.entered && r.label === inside.label && r.text === shareText(inside.choke_read, inside.choke)),
          `opened on ${what}: the circle you entered keeps its number (${shareText(inside.choke_read, inside.choke)}) under its title`);
        check(deep.filter((r) => !r.entered).length > 0 && deep.every((r) => r.total > 0 && r.text === shareText(r.read, r.total)),
          `opened on ${what}: ${deep.filter((r) => !r.entered).length} of its parts show their own share, and none without a ring shows a number`);
        await shot(shotName);
        inside = kids.filter((c) => c.kind !== "module" && c.live > 0 && c.choke > 0).sort((a, b) => b.live - a.live)[0];
      }
    }
  }
  // 2b) the Inspector's Intuition: a declaration Ember has read shows the reading with its receipt, and a live one
  // with no reading says how far from Main it is (the reach pass read outward from Main, nearest first)
  {
    const node = (id) => evaluate(`fetch('/api/map/node/${id}?limit=400').then((r) => r.json())`);
    const decl = (id) => evaluate(`fetch('/api/decl/${id}').then((r) => r.json())`);
    const unreadIn = (c) => c.live - c.triaged - c.verified;
    // walk down the wheel's tree to a file, each time into the part with the most of what is wanted
    const walk = async (weight) => {
      let cur = await node(0);
      for (let hops = 0; hops < 20 && cur.node.kind !== "module"; hops += 1) {
        const next = cur.children.filter((c) => weight(c) > 0).sort((a, b) => weight(b) - weight(a))[0];
        if (!next) return [];
        cur = await node(next.id);
      }
      return cur.node.kind === "module" ? cur.children : [];
    };
    let read = null;
    for (const c of (await walk((c) => c.triaged)).filter((c) => c.status === "triaged").slice(0, 12)) {
      const d = await decl(c.decl_id);
      if (d.triage?.source === "ember" && d.triage.call_id && d.receipts?.[d.triage.call_id] && !d.intuition) {
        read = d;
        break;
      }
    }
    let unread = null;
    for (const c of (await walk(unreadIn)).filter((c) => c.status === "live").slice(0, 12)) {
      const d = await decl(c.decl_id);
      if (d.metrics.live && d.metrics.depth >= 1 && !d.triage && !d.intuition && !d.planned) {
        unread = d;
        break;
      }
    }
    if (read) {
      await open(`view=wheel&decl=${read.id}`);
      await until("!!document.querySelector('.side [data-testid=insp-reading]')", "the Inspector to show a reading");
      const shown = await evaluate("(() => { const el = document.querySelector('.side [data-testid=insp-reading]'); return { text: el?.textContent ?? '', receipt: el?.querySelector('.receipt')?.textContent ?? '' }; })()");
      const gloss = read.triage.gloss.replaceAll("`", "").split(/\n{2,}/)[0];
      const receipt = read.receipts[read.triage.call_id];
      check(shown.text.startsWith(gloss.slice(0, 60)) && shown.receipt.startsWith("R1.triage") && shown.receipt.includes(`$${receipt.cost_usd.toFixed(4)}`),
        `a declaration Ember has read shows its reading and the receipt of the call that wrote it (${read.full_name}: ${shown.receipt})`);
      await shot("09d-inspector-read");
    } else notes.push("no declaration with an Ember reading was found from the wheel's tree (the Inspector's reading was not checked)");
    if (unread) {
      const steps = unread.metrics.depth;
      const away = `this one is ${steps.toLocaleString("en-US")} ${steps === 1 ? "step" : "steps"} away`;
      await open(`view=wheel&decl=${unread.id}`);
      await until("!!document.querySelector('.side [data-testid=insp-unread]')", "the Inspector to say why there is no reading");
      const said = await evaluate("(() => { const row = [...document.querySelectorAll('.side .facts div')].find((e) => e.querySelector('dt')?.textContent === 'Steps from Main'); return { text: document.querySelector('.side [data-testid=insp-unread]')?.textContent ?? '', steps: row?.querySelector('dd')?.textContent ?? '' }; })()");
      check(said.text.includes("nearest to Main first") && said.text.includes(away) && said.steps === steps.toLocaleString("en-US"),
        `a live declaration with no reading says how far from Main it is (${unread.full_name}: "${said.text}")`);
      await shot("09e-inspector-unread");
      await open(`cinema&view=wheel&decl=${unread.id}`);
      await until("!!document.querySelector('[data-testid=insp-unread]')", "the capture layout's Inspector");
      const recorded = await evaluate("document.querySelector('[data-testid=insp-unread]')?.textContent ?? ''");
      check(recorded === "No plain-language reading yet. It is outside the current Ember budget plan.", `cinema: the Inspector keeps the sentence it was recorded with ("${recorded}")`);
    } else notes.push("no live declaration without a reading was found from the wheel's tree (the Inspector's sentence was not checked)");
  }
  // half-way through the morph: both sets of phase lines are on screen, cross-faded
  await open("freeze=12.5&cam=dive");
  await ready();
  await evaluate("(() => { const el = document.querySelector('[data-testid=blend]'); const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; set.call(el, '50'); el.dispatchEvent(new Event('input', { bubbles: true })); })()");
  await until("Math.abs(window.__eddieStrip.state().morph - 0.5) < 0.02 && window.__eddieStrip.settled()", "the blend slider to reach the middle");
  await sleep(150);
  await shot("12-mid-morph");
  await open("freeze=12.5&mode=wave");
  await ready();
  const wave = await evaluate("window.__eddieStrip.state()");
  check(wave.morph === 1 && wave.zeros > 0, `wave mode shows ${wave.zeros} zero markers`);

  // 3) chapters: deep link, badge, tour buttons
  const chapters = await evaluate("fetch('/api/chapters').then(r => r.json()).then(j => j.chapters.map(c => [c.slug, c.badge]))");
  const last = chapters[chapters.length - 1][0];
  await open(`freeze=12.5&chapter=${last}`);
  await ready();
  await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(last)}`, "the Main chapter guide");
  const lastDetail = await evaluate(`fetch('/api/chapters/${chapters[chapters.length - 1][0]}').then((r) => r.json()).then((c) => ({ source: c.source, proof: c.proof ? { provider: c.proof.provider, refs: Object.keys(c.proof.refs).length } : null, bottlenecks: c.bottlenecks.length }))`);
  const lastSource = lastDetail.source;
  if (lastSource === "seed") {
    check((await evaluate("document.querySelector('[data-testid=stub-badge]')?.textContent")) === chapters[chapters.length - 1][1], "the stub badge is shown verbatim");
  } else if (lastDetail.proof) {
    check(await evaluate("!document.querySelector('[data-testid=stub-badge]') && !!document.querySelector('[data-testid=proof-badge]')"),
      `a decompiled chapter (${lastDetail.proof.provider}) opens on its proof, with its own provenance badge`);
    if (lastDetail.proof.provider !== "ember") {
      check(!/R4 consolidator/.test(await evaluate("document.querySelector('[data-testid=proof-badge]')?.textContent ?? ''")),
        "a local or mock proof is never labelled as Ember's");
    }
  } else {
    check(await evaluate("!document.querySelector('[data-testid=stub-badge]') && !!document.querySelector('[data-testid=source-badge]')"),
      `a chapter written by ${lastSource} carries its source badge, not the stub badge`);
  }
  sb = await sidebar();
  check(sb.side === "open" && /Chapter guide/.test(sb.tab) && /panel=guide/.test(sb.hash), "a link that names a chapter opens the panel on that chapter");
  // a chapter shows what was verified; every render that was rejected is kept as the last thing on the page
  const made = await evaluate(`fetch('/api/chapters/${last}').then((r) => r.json()).then((c) => { const w = c.witnesses.filter((x) => ['plot', 'animation', 'audio'].includes(x.kind));
    return { kept: w.filter((x) => x.status !== 'rejected').length, rejected: w.filter((x) => x.status === 'rejected').length }; })`);
  const laid = await evaluate(`(() => { const g = document.querySelector('[data-testid=chapter-guide]'), top = g.querySelector('[data-testid=guide-witnesses]'), foot = g.querySelector('[data-testid=guide-rejected]');
    return { shown: top.querySelectorAll('.figure, .audio').length, topRejected: top.querySelectorAll('.figure-rejected').length,
             foot: foot ? foot.querySelectorAll('.figure-rejected, .audio').length : 0, footOther: foot ? foot.querySelectorAll('.figure:not(.figure-rejected)').length : 0,
             caught: foot ? foot.querySelectorAll('.defects').length : 0, pairs: g.querySelectorAll('.segmented, .witness-pair').length,
             last: foot ? g.lastElementChild === foot && top.getBoundingClientRect().bottom <= foot.getBoundingClientRect().top : true }; })()`);
  check(laid.shown >= 1 && laid.shown === made.kept && laid.topRejected === 0 && laid.pairs === 0,
    `the Main chapter's figures are the ${laid.shown} that were not rejected, with no rejected render among them`);
  check(laid.foot === made.rejected && laid.footOther === 0 && laid.last && (made.rejected === 0 || laid.caught > 0),
    `its ${made.rejected} rejected renders are the last thing on the page, with what was caught`);
  await shot("10-chapter-main");
  if (await evaluate("!!document.querySelector('[data-testid=witness-before]')")) {
    const shownIn = (sel) => evaluate(`(() => { const s = document.querySelector('.side-body').getBoundingClientRect(); return [...document.querySelectorAll(${JSON.stringify(sel)})].some((w) => { const r = w.getBoundingClientRect(); return r.bottom > s.top + 40 && r.top < s.bottom - 40; }); })()`);
    check(await click("[data-testid=witness-before]"), "clicked a redrawn figure's link to the render it replaced");
    await sleep(300);
    check(await shownIn("[data-testid=guide-rejected] [data-testid=witness]"), "the rejected render comes into view, at the foot of the page");
    await shot("10a-chapter-rejected");
    check(await click("[data-testid=witness-after]"), "clicked the rejected render's link to its verified redraw");
    await sleep(300);
    check(await shownIn("[data-testid=guide-witnesses] [data-testid=witness]"), "the verified figure comes back into view");
  }
  await evaluate("document.querySelector('.side-body').scrollTo(0, 0)");

  // 3b) a decompiled proof chapter: KaTeX math, Lean tags that open declarations, the audit view, the deep link
  if (lastDetail.proof) {
    await until("document.querySelectorAll('.guide .math-prose .katex').length > 0", "the proof's math to typeset (KaTeX loads with the first proof)");
    const math = await evaluate("({ katex: document.querySelectorAll('.guide .math-prose .katex').length, errors: document.querySelectorAll('.guide .katex-error').length, display: document.querySelectorAll('.guide .math-prose .katex-display').length })");
    check(math.katex >= 1 && math.errors === 0, `the proof renders ${math.katex} formulas (${math.display} displayed) and no KaTeX error`);
    const stray = await evaluate("(() => { let n = 0; for (const el of document.querySelectorAll('.guide .math-prose, .guide [data-testid=proof-headline]')) { const c = el.cloneNode(true); c.querySelectorAll('.katex').forEach((k) => k.remove()); n += (c.textContent.match(/\\$/g) ?? []).length; } return n; })()");
    check(stray === 0, `no stray dollar signs outside the formulas${stray ? ` (found ${stray})` : ""}`);
    const chips = await evaluate("document.querySelectorAll('.guide [data-testid=lean-ref]').length");
    check(chips >= 1, `the proof carries ${chips} Lean tags`);
    await shot("10b-chapter-proof");
    if (await evaluate("!!document.querySelector('.guide button[data-testid=lean-ref]')")) {
      check(await click(".guide button[data-testid=lean-ref]"), "clicked a Lean tag in the proof");
      await until("/Declaration/.test(document.querySelector('.side-tabs [role=tab][aria-selected=true]')?.textContent ?? '')", "the tag to open its declaration");
      check(await click(".side-tabs [role=tab]:first-child"), "back to the chapter guide");
      await until("!!document.querySelector('[data-testid=chapter-guide]')", "the guide to come back");
    }
    check(await click("[data-testid=guide-view-audit]"), "switched to the Lean audit view");
    await until("!!document.querySelector('[data-testid=lean-source]')", "the audit view's Lean source list");
    const audit = await evaluate("({ badge: !!document.querySelector('[data-testid=source-badge]'), gates: document.querySelectorAll('.guide .theorem-gate').length, proof: !!document.querySelector('[data-testid=proof-view]'), hash: location.hash })");
    check(audit.badge && !audit.proof && (lastDetail.bottlenecks === 0 || audit.gates > 0) && /guide=audit/.test(audit.hash),
      "the audit view keeps the source badge, the chokepoints and the graph facts, and is in the URL");
    await shot("10c-chapter-audit");
    check(await click("[data-testid=guide-view-proof]"), "back to the proof view");
    await until("!!document.querySelector('[data-testid=proof-view]') && !/guide=audit/.test(location.hash)", "the proof view to come back");
    await open(`freeze=12.5&chapter=${last}&guide=audit`);
    await ready();
    await until("!!document.querySelector('[data-testid=lean-source]') && !document.querySelector('[data-testid=proof-view]')", "the guide=audit deep link");
    check(true, "the guide=audit deep link opens the audit view");
    await open(`freeze=12.5&chapter=${last}`);
    await ready();
  }

  // 4) live interaction: click a beacon, the drawer opens and the camera flies; Next moves on
  await open("");
  await ready();
  const before = (await evaluate("window.__eddieStrip.state()")).camera;
  const pickIndex = Math.min(6, chapters.length - 2);
  check(await click(`[data-testid="beacon"][data-chapter="${pickIndex + 1}"]`), `clicked beacon ${pickIndex + 1}`);
  await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(chapters[pickIndex][0])}`, "the clicked chapter to open");
  check((await sidebar()).side === "open", "a beacon opens the collapsed panel on its chapter");
  await until("window.__eddieStrip.settled()", "the flight to finish");
  const after = (await evaluate("window.__eddieStrip.state()")).camera;
  check(Math.hypot(after[0] - before[0], after[1] - before[1], after[2] - before[2]) > 3, "the camera flew to the beacon");
  check((await evaluate("location.hash")).includes(`chapter=${chapters[pickIndex][0]}`), "the chapter is in the URL");
  check(await click("[data-testid=tour-next]"), "clicked Next");
  await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(chapters[pickIndex + 1][0])}`, "Next to open the following chapter");
  await until("window.__eddieStrip.settled()", "the second flight to finish");
  const third = (await evaluate("window.__eddieStrip.state()")).camera;
  check(Math.hypot(third[0] - after[0], third[1] - after[1], third[2] - after[2]) > 0.5, "Next moved the camera");
  await shot("11-chapter-after-click");

  // 5) the synth and the tour run from their buttons
  check(await click("[data-testid=harmonics-play]"), "clicked Play spectral harmonics");
  await until("/Zero 1 of 12: t = 14\\.1347, sounding at 372 Hz/.test(document.querySelector('.strip-hud')?.textContent ?? '')", "the first zero to sound at its mapped pitch");
  await until("/Zero 2 of 12/.test(document.querySelector('.strip-hud')?.textContent ?? '')", "the second partial to enter");
  check(await click("[data-testid=harmonics-play]"), "stopped the chord");

  // 5a) Eddie in the top bar goes home: the bare page, freshly loaded, so an open proof, the wave and
  //     a camera moved by hand all come back to where a new visit starts (a live page, never frozen)
  await open(`chapter=${last}&mode=wave${lastDetail.proof ? "&guide=human" : ""}`);
  await ready();
  if (lastDetail.proof) await until("!!document.querySelector('[data-testid=human-proof]')", "the human proof, before going home");
  await drag(400, 620);
  await sleep(300);
  const away = await evaluate("window.__eddieStrip.state()");
  check(away.morph === 1 && Math.hypot(...away.camera.map((v, i) => v - before[i])) > 1, "away from the start: a chapter open, the wave on, the camera moved by hand");
  check((await evaluate("document.querySelector('[data-testid=brand-home]')?.getAttribute('href')")) === "/", "Eddie in the top bar links to the bare page");
  check(await click("[data-testid=brand-home]"), "clicked Eddie in the top bar");
  await until("location.hash === '' && !!document.querySelector('[data-testid=atlas-contents]') && document.documentElement.dataset.strip === 'ready' && window.__eddieStrip.settled()", "Eddie to load the start page");
  const home = await evaluate("({ s: window.__eddieStrip.state(), url: location.pathname + location.search + location.hash, tab: document.querySelector('.view-tabs [role=tab][aria-selected=true]')?.textContent ?? '' })");
  const homeOff = Math.hypot(...home.s.camera.map((v, i) => v - before[i]));
  check(home.url === "/" && home.s.morph === 0 && /3D/.test(home.tab) && homeOff < 0.01 && (await sidebar()).side === "closed",
    `Eddie opens the start page: no chapter, the panel collapsed, the zeta strip, the opening camera (${homeOff.toFixed(3)} from a fresh load's)`);
  await shot("11b-home-after-eddie");

  // 5b) the visual tour, frame by frame. A frozen page can be put on any frame of the tour, so
  //     each shot is captured exactly, and each pill must land on its shot's key frame.
  await open("freeze=12.5");
  await ready();
  const tour = await evaluate("window.__eddieStrip.tour()");
  check(tour.duration >= 30 && tour.duration <= 45 && tour.shots.length === 5, `the tour has five shots and lasts ${tour.duration} s`);
  const audit = await evaluate("window.__eddieStrip.tourAudit()");
  check(audit.minSpeed > 0.5 && audit.jerk < 0.2 && audit.minHeight > 3,
    `the camera never stops or jolts mid-tour (slowest ${audit.minSpeed.toFixed(2)} units/s, largest step in velocity ${(100 * audit.jerk).toFixed(1)}%, lowest eye ${audit.minHeight.toFixed(2)})`);
  check((await evaluate("document.querySelectorAll('[data-testid=shot-pill]').length")) === 5, "five shot pills");
  const caption = "document.querySelector('[data-testid=strip-caption]')";
  for (const [i, s] of tour.shots.entries()) {
    await evaluate(`window.__eddieStrip.tourSeek(${s.at})`);
    await until(`${caption}?.dataset.shot === '${s.id}' && window.__eddieStrip.settled()`, `the tour frame of shot ${i + 1}`);
    const seek = await evaluate("window.__eddieStrip.state()");
    await sleep(150);
    await shot(`${13 + i}-tour-${i + 1}-${s.id}`);
    check(await click(`[data-testid=shot-pill][data-shot="${s.id}"]`), `clicked pill ${i + 1}`);
    await until(`${caption}?.dataset.shot === '${s.id}' && window.__eddieStrip.tour().t === null && window.__eddieStrip.settled()`, `pill ${i + 1} to settle`);
    const pill = await evaluate("window.__eddieStrip.state()");
    check(Math.hypot(...seek.camera.map((v, k) => v - pill.camera[k])) < 0.05 && seek.morph === pill.morph && seek.pop === pill.pop && seek.compare === pill.compare,
      `pill ${i + 1} (${s.id}) lands on the tour's key frame`);
  }
  await evaluate("window.__eddieStrip.tourSeek(25.6)");
  await until("window.__eddieStrip.settled() && window.__eddieStrip.state().popLevel === 1", "the tour's dead-code frame");
  await sleep(150);
  await shot("18-tour-dead-code");

  // 5c) the tour on a running clock: it advances, Escape hands the view back, and it ends by
  //     opening the last chapter on the zeta strip.
  await open("");
  await ready();
  // a clock held by the tour itself shows as frames that ran without it
  await probeTourClick();
  check(await click("[data-testid=tour-play]"), "started the visual tour");
  await until("window.__eddieStrip.tour().playing && window.__eddieStrip.tour().t > 0.3", "the tour's clock to start");
  const t0 = [Date.now(), (await evaluate("window.__eddieStrip.tour().t"))];
  const start = await evaluate("window.__tourStart");
  check(start.moved > 0 && start.held <= 1,
    `on a fresh page the tour's clock starts on the first frame after the click (${start.held} frames held, ${((start.moved - start.click) / 1000).toFixed(2)} s; an idle 0-to-0 morph held it for 1.7 s)`);
  await sleep(2500);
  const t1 = [Date.now(), (await evaluate("window.__eddieStrip.tour().t"))];
  const pace = (t1[1] - t0[1]) / ((t1[0] - t0[0]) / 1000);
  check(pace > 0.5 && pace < 1.1, `the tour keeps wall-clock time whatever the frame rate (${pace.toFixed(2)} s per second)`);
  await press("Escape", 27);
  await until(`window.__eddieStrip.tour().t === null && ${caption}?.dataset.cue === ''`, "Escape to stop the tour and drop its caption");
  await evaluate("window.__eddieStrip.tourPlay(38.6)");
  await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(last)} && window.__eddieStrip.tour().t === null`, "the tour to end by opening the last chapter", 30000);
  const ended = await evaluate("window.__eddieStrip.state()");
  check(ended.morph === 0 && (await evaluate("location.hash")).includes("shot=5"), "the tour ends on the zeta strip at the summit");
  await until(viewFits, "the 3D view to follow the panel the tour opened");
  check((await sidebar()).side === "open", "the tour ends by opening the collapsed panel on the last chapter");

  // 5d) the capture layout: top bar, canvas, legend and caption; the drawer comes in with the last chapter
  await open("cinema&freeze=12.5");
  await ready();
  const hidden = "(() => { const r = document.querySelector('.side').getBoundingClientRect(); return r.left >= innerWidth - 1; })()";
  check(await evaluate(hidden), "cinema: the drawer is away");
  check(await evaluate("document.querySelector('.strip-host').getBoundingClientRect().width === innerWidth"), "cinema: the canvas fills the frame");
  check(await evaluate("getComputedStyle(document.querySelector('.strip-console')).display === 'none' && getComputedStyle(document.querySelector('.view-tabs')).display === 'none'"), "cinema: the console and the view tabs are put away");
  check(await evaluate("['.topbar', '[data-testid=strip-legend]', '[data-testid=strip-caption]'].every((s) => { const r = document.querySelector(s)?.getBoundingClientRect(); return r && r.width > 0 && r.height > 0; })"), "cinema: the top bar, the legend and the caption stay");
  await evaluate("window.__eddieStrip.tourSeek(20.8)");
  await until(`${caption}?.dataset.shot === 'morph' && window.__eddieStrip.settled()`, "a tour frame in the capture layout");
  await sleep(150);
  await shot("19-cinema-wave");
  await open("cinema");
  await ready();
  await evaluate("window.__eddieStrip.tourPlay(38.8)");
  await until(`document.querySelector('.app').classList.contains('drawer-open') && document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(last)}`, "cinema: the drawer to open on the last chapter when the tour ends", 30000);
  await sleep(900);
  check(!(await evaluate(hidden)), "cinema: the drawer slid in over the canvas");
  check(await evaluate("document.querySelector('.strip-host').getBoundingClientRect().width === innerWidth"), "cinema: the canvas kept its size");
  await shot("20-cinema-summit");

  // 6) live cross-fades. Every screenshot above is a frozen frame, where state is assigned
  //    directly; on a running clock the surface has to travel to the dead population by itself.
  await open("mode=wave");
  await ready();
  check(await click("[data-testid=pop-dead]"), "clicked Dead code on a running page");
  await until("window.__eddieStrip.state().popLevel === 1 && window.__eddieStrip.settled()", "the surface to reach the dead population");
  check((await evaluate("window.__eddieStrip.state().popLevel")) === 1, "the live cross-fade to the dead wave completes");

  // 8) the voice-over, on a running clock (a frozen page never starts it): one live case per control
  await open("");
  await ready();
  const nar = "window.__eddieNarration?.state()";
  check(await evaluate("!!document.querySelector('[data-testid=tour-sound]')"), "the voice switch sits beside Play Visual Tour");
  const fetchedClips = "performance.getEntriesByType('resource').filter((e) => /\\/audio\\/tour\\/shot_\\d+\\.mp3$/.test(e.name)).length";
  if (await until(`${fetchedClips} === 5`, "the voice-over to be fetched before Play is pressed")) check(true, "the five clips are fetched while the page waits, before Play is pressed");
  await probeTourClick();
  check(await click("[data-testid=tour-play]"), "started the tour with the voice on");
  await until(`${nar}?.playing === 0 && ${nar}?.source === 'file' && window.__tourStart.frame > 0`, "the first shot's clip to play from its file", 30000);
  // when the clip began, on the page's clock: now, less how far into the clip the audio clock is
  const heard = await evaluate(`(() => { const s = window.__eddieNarration.state(), m = window.__tourStart, began = performance.now() - (s.position ?? 0) * 1000;
    return { click: (began - m.click) / 1000, frame: (began - m.frame) / 1000 }; })()`);
  check(heard.frame < 0.3,
    `the voice starts with the click: its clip began ${heard.click.toFixed(2)} s after it, ${heard.frame.toFixed(2)} s from the first frame after it (it used to wait about 1.8 s)`);
  check(await click("[data-testid=tour-sound]"), "muted the voice mid-shot");
  await until(`${nar}?.muted === true && ${nar}?.playing === 0`, "the muted clip to keep running in silence");
  check(await click("[data-testid=tour-sound]"), "turned the voice back on");
  await until(`${nar}?.muted === false && ${nar}?.playing === 0`, "the voice to rejoin the same clip in place");
  await press("Escape", 27);
  await until(`${nar}?.playing === null`, "Escape to stop the narration");
  check(await click('[data-testid=shot-pill][data-shot="morph"]'), "clicked pill 3");
  await until(`${nar}?.playing === 2`, "pill 3 to tell its own shot");
  await drag(900, 620);
  await until(`${nar}?.playing === null`, "a camera drag to stop the narration");
  // a take from a moved camera: the clock first waits for the flight back to the opening frame
  // (and here the morph back from the wave), but the voice starts with the click
  const again = Date.now();
  check(await click("[data-testid=tour-play]"), "played the tour again from the moved camera");
  await until(`${nar}?.playing === 0`, "the first shot's clip on the second take");
  const retake = await evaluate(`({ t: window.__eddieStrip.tour().t, at: ${nar}?.position ?? 0 })`);
  const retakeLag = (Date.now() - again) / 1000 - retake.at;
  check(retake.t === 0,
    `from a moved camera the voice starts with the click (${retakeLag.toFixed(2)} s after it) while the camera is still flying back (tour clock ${retake.t})`);
  await press("Escape", 27);
  await until(`window.__eddieStrip.tour().t === null && ${nar}?.playing === null`, "Escape to stop the second take");
  const manifest = await evaluate("fetch('/audio/tour/narration.json').then((r) => r.json())");
  const cueList = (await evaluate("window.__eddieStrip.tour()")).cues;
  const windows = manifest.shots.map((clip) => {
    const first = cueList.findIndex((c) => c.shot === clip.id);
    const nextShot = cueList.findIndex((c, i) => i > first && c.shot !== clip.id);
    return (nextShot < 0 ? tour.duration : cueList[nextShot].from) - cueList[first].from;
  });
  check(manifest.shots.every((clip, i) => clip.duration_s <= windows[i] - manifest.margin_s),
    `every clip ends inside its shot (${manifest.shots.map((c, i) => `${c.duration_s.toFixed(1)}/${windows[i].toFixed(1)} s`).join(", ")}; voice ${manifest.voice})`);
  await open("cinema");
  await ready();
  check(await evaluate("!document.querySelector('[data-testid=tour-sound]')"), "cinema: no voice switch in the frame");
  check(await click("[data-testid=tour-play]"), "cinema: started the tour");
  await until("window.__eddieStrip.tour().playing && window.__eddieStrip.tour().t > 1.5", "cinema: the tour's clock to run");
  check(await evaluate(`(${nar}?.playing ?? null) === null`), "cinema: the tour plays in silence (capture scripts hear nothing)");
  check((await evaluate(fetchedClips)) === 0, "cinema: no voice-over is fetched");
  await press("Escape", 27);

  // 9) the film card and its lightbox
  const film = await evaluate("fetch('/api/demo-video/meta').then((r) => r.json())");
  await open("");
  await ready();
  if (film.available) {
    await until("!!document.querySelector('[data-testid=film-card], [data-testid=film-pill]')", "the film card");
    if (await evaluate("!!document.querySelector('[data-testid=film-pill] .film-pill-expand')")) await click("[data-testid=film-pill] .film-pill-expand");
    const overlap = await evaluate(`(() => { const c = document.querySelector('[data-testid=film-card]')?.getBoundingClientRect(); if (!c) return 'no card'; return ['.strip-shots', '.strip-legend', '.strip-caption', '.strip-console'].filter((s) => { const r = document.querySelector(s)?.getBoundingClientRect(); return r && r.width > 0 && !(c.right <= r.left || r.right <= c.left || c.bottom <= r.top || r.bottom <= c.top); }).join(', '); })()`);
    check(overlap === "", `the film card collides with nothing${overlap ? ` (it overlaps ${overlap})` : ""}`);
    // the card says "draft" exactly when the API does, and its poster really loads
    const draft = film.cut === "draft";
    const caption = (await evaluate("document.querySelector('[data-testid=film-card] .film-caption')?.textContent ?? ''")).trim();
    check(/draft/i.test(caption) === draft, `the card caption ${draft ? "says draft cut" : `says nothing about a draft (the API's cut is ${film.cut})`}: "${caption}"`);
    if (film.poster_src) {
      const posterImg = "document.querySelector('[data-testid=film-card] .film-open img')";
      await until(`(() => { const i = ${posterImg}; return !!i && i.complete && i.naturalWidth > 0; })()`, "the poster to load");
      const size = await evaluate(`(() => { const i = ${posterImg}; return i && i.naturalWidth ? [i.naturalWidth, i.naturalHeight] : null; })()`);
      check(!!size && size[0] >= 640, `the poster loads (${size ? size.join("x") : "missing"})`);
      // decoding="async": a loaded image can still be a frame or two from the screen
      await evaluate(`(${posterImg}?.decode() ?? Promise.resolve()).then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))), () => false)`);
    }
    await shot("21-film-card");
    check(await click("[data-testid=tour-play]"), "started the tour, then opened the film over it");
    await until(`window.__eddieStrip.tour().playing && ${nar}?.playing === 0`, "the tour and its voice to run");
    check(await click("[data-testid=film-card] .film-open"), "opened the film");
    await until("!!document.querySelector('dialog[open][data-testid=film-modal]') && !!document.querySelector('[data-testid=film-video], [data-testid=film-iframe]')", "the lightbox and its player");
    check(await evaluate(`window.__eddieStrip.tour().t === null && (${nar}?.playing ?? null) === null`), "opening the film stops the tour and the voice");
    const head = (await evaluate("document.querySelector('dialog[open] .film-head')?.textContent ?? ''")).replace("×", "").trim();
    check(/draft/i.test(head) === draft, `the lightbox header ${draft ? "says draft cut" : "says nothing about a draft"}: "${head}"`);
    let seekTo = null;
    if (film.mode === "local") {
      const video = "document.querySelector('[data-testid=film-video]')";
      await until(`(() => { const v = ${video}; return !!v && v.readyState >= 1 && v.duration > 60; })()`, "the film's metadata (served with byte ranges)");
      // it really plays, at the size the API reports, with sound (Chrome still decodes audio under --mute-audio;
      // without that counter, an audio track in a capture of the element will do)
      const played = await until(`(() => { const v = ${video}; return !!v && !v.paused && v.currentTime > 1.5; })()`, "the film to play past 1.5 s", 30000);
      const v = await evaluate(`(() => { const v = ${video}; const audio = v.webkitAudioDecodedByteCount ?? null; let tracks = null; if (audio === null) { try { tracks = v.captureStream().getAudioTracks().length; } catch {} } return { w: v.videoWidth, h: v.videoHeight, t: v.currentTime, d: v.duration, audio, tracks, error: v.error ? v.error.code : null }; })()`);
      if (played) {
        check(v.w === film.width && v.h === film.height && v.error === null, `the film plays at ${v.w}x${v.h} (the API says ${film.width}x${film.height})${v.error ? `, media error ${v.error}` : ""}`);
        check(v.audio > 0 || (v.audio === null && v.tracks > 0), `the film has sound (${v.audio ?? "no counter"} audio bytes decoded, ${v.tracks ?? "no"} audio tracks)`);
      }
      seekTo = Math.max(1, Math.min(102, (film.duration_s ?? v.d) - 5));
    }
    await sleep(400);
    await shot("22-film-lightbox");
    if (seekTo !== null) {
      // a jump near the end needs a byte range from the middle of the file: it proves ranges end to end
      const seek = await evaluate(`new Promise((done) => { const v = document.querySelector('[data-testid=film-video]'); const t0 = performance.now(); const timer = setTimeout(() => done({ ok: false, t: v.currentTime }), 15000); v.addEventListener('seeked', () => { clearTimeout(timer); done({ ok: true, t: v.currentTime, ms: performance.now() - t0 }); }, { once: true }); v.currentTime = ${seekTo}; })`);
      check(seek.ok && Math.abs(seek.t - seekTo) < 1.5, `a seek to ${seekTo.toFixed(0)} s lands (${seek.ok ? `at ${seek.t.toFixed(2)} s, ${Math.round(seek.ms)} ms` : `no seeked event; at ${seek.t.toFixed(2)} s`})`);
      await until("(() => { const v = document.querySelector('[data-testid=film-video]'); return !!v && v.readyState >= 2; })()", "a frame after the seek");
      await sleep(600);
      await shot("23-film-seek");
    }
    await press("Escape", 27);
    await until("!document.querySelector('dialog[open]') && !document.querySelector('[data-testid=film-video], [data-testid=film-iframe]')", "Escape to close the film and stop its sound");
    check(await click("[data-testid=film-card] .film-tuck"), "tucked the card away");
    await until("!!document.querySelector('[data-testid=film-pill]')", "the pill");
    check(await click("[data-testid=film-pill] .film-pill-play"), "the pill opens the film");
    await until("!!document.querySelector('dialog[open]')", "the lightbox from the pill");
    check(await click(".film-close"), "closed it with the x");
    await until("!document.querySelector('dialog[open]')", "the x to close the film");
    check(await click("[data-testid=film-pill] .film-pill-expand"), "brought the card back");
    await open("cinema");
    await ready();
    await sleep(500);
    check(await evaluate("!document.querySelector('[data-testid=film-card], [data-testid=film-pill], [data-testid=film-modal]')"), "cinema: no film card, pill or lightbox in the frame");
  } else {
    await sleep(600);
    check(await evaluate("!document.querySelector('[data-testid=film-card], [data-testid=film-pill]')"), "no film yet: the card stays hidden");
  }

  // 6b) the proof in 20 steps (#panel=steps, a section of the panel): every step, its provenance said plainly,
  //     a step opens its chapter in the guide and the 20 steps are still there to come back to, a chip opens
  //     the human proof, and #cinema never shows any of it
  await open("panel=steps");
  await until(`document.querySelectorAll('[data-testid=summary-step]').length === ${sum.steps.length}`, "the summary's steps");
  check(true, `the summary shows ${sum.steps.length} steps (source ${sum.source})`);
  const badge = await evaluate("document.querySelector('[data-testid=summary-badge]')?.textContent ?? ''");
  check(sum.source === "ember" ? /Ember/.test(badge) : !/\(Ember\)|by Ember/.test(badge),
    `the summary's badge names who wrote it (${sum.source}): ${badge.slice(0, 80)}`);
  if (sum.arc_md) {
    await until("document.querySelectorAll('[data-testid=summary-view] .katex').length > 0 || !/\\$/.test(document.querySelector('[data-testid=summary-arc]')?.textContent ?? '')", "the summary's math");
    const sumMath = await evaluate("({ errors: document.querySelectorAll('[data-testid=summary-view] .katex-error').length })");
    check(sumMath.errors === 0, "the summary typesets without a KaTeX error");
  }
  const pick = sum.steps[Math.min(2, sum.steps.length - 1)];
  await sleep(300);
  await shot("24-summary");
  check(await click(`[data-testid=summary-step][data-step="${pick.step}"] [data-testid=summary-step-open]`), `clicked step ${pick.step}`);
  await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(pick.slug)}`, "the step to open its chapter");
  sb = await sidebar();
  check(sb.hash.includes(`chapter=${pick.slug}`) && /panel=guide/.test(sb.hash) && /Chapter guide/.test(sb.tab),
    "the step's chapter opens in the chapter guide, and both are in the URL");
  check(await click("[data-testid=side-tab-steps]"), "back to the 20 steps from the chapter");
  await until(`${stepsBack} && document.querySelector('[data-testid=summary-step][data-step="${pick.step}"]')?.classList.contains('step-current')`, "the 20 steps to come back");
  await sleep(200);
  check(await stepInView(pick.step), `back from the chapter, the 20 steps are at step ${pick.step}, marked as the open chapter`);
  const withHuman = sum.steps.find((s) => s.has_proof && (s.audit || s.has_example));
  if (withHuman) {
    const chip = withHuman.audit ? "step-audit" : "step-example";
    await evaluate(`document.querySelector('[data-testid=summary-step][data-step="${withHuman.step}"]').scrollIntoView({ block: 'center' })`);
    await sleep(200);
    check(await click(`[data-testid=summary-step][data-step="${withHuman.step}"] [data-testid=${chip}]`), `clicked step ${withHuman.step}'s ${chip}`);
    await until("!!document.querySelector('[data-testid=human-proof]')", "the human proof tab");
    check((await evaluate("location.hash")).includes("guide=human"), "the human proof is in the URL");
    const human = await evaluate("({ rows: document.querySelectorAll('[data-testid=human-row]').length, cites: document.querySelectorAll('[data-testid=human-cite]').length, audit: !!document.querySelector('[data-testid=human-audit]'), errors: document.querySelectorAll('[data-testid=human-proof] .katex-error').length })");
    check(human.rows > 0 && human.audit && human.errors === 0, `the human proof shows ${human.rows} steps beside ${human.cites} Lean statements, and R3's audit`);
    await shot("25-summary-human");
  }
  // 6b') book v3: the overview, each step's intuition and key formula, Deep dive, the remark's milestones
  if (sum.format === "v3") {
    await open("panel=steps");
    await until(`document.querySelectorAll('[data-testid=summary-step]').length === ${sum.steps.length}`, "the summary's steps (v3)");
    check(await evaluate("!!document.querySelector('[data-testid=summary-overview]')"), "v3: 'How the proof works' heads the summary");
    const keyed = sum.steps.filter((s) => s.key_tex).length;
    await until(`document.querySelectorAll('[data-testid=step-key] .katex').length >= ${keyed}`, "every key formula typeset");
    const v3 = await evaluate("({ keys: document.querySelectorAll('[data-testid=step-key]').length, keyErrors: document.querySelectorAll('[data-testid=step-key] .katex-error').length, intuitions: document.querySelectorAll('[data-testid=step-intuition]').length, deep: document.querySelectorAll('[data-testid=step-deep-dive]').length, horizon: !!document.querySelector('[data-testid=summary-horizon]') })");
    check(v3.keys === keyed && v3.keyErrors === 0, `v3: ${v3.keys} key formulas, none with a KaTeX error`);
    check(v3.intuitions === sum.steps.filter((s) => s.intuition_md).length, `v3: ${v3.intuitions} steps say why they matter`);
    check(v3.deep === sum.steps.length, "v3: every step has a Deep dive");
    check(!sum.horizon_md || v3.horizon, "v3: the horizon is on the page");
    const deep = sum.steps.find((s) => s.has_proof) ?? sum.steps[0];
    await evaluate(`document.querySelector('[data-testid=summary-step][data-step="${deep.step}"]').scrollIntoView({ block: 'center' })`);
    await sleep(150);
    await still(`[data-testid=summary-step][data-step="${deep.step}"] [data-testid=step-deep-dive]`);
    check(await click(`[data-testid=summary-step][data-step="${deep.step}"] [data-testid=step-deep-dive]`), `clicked step ${deep.step}'s Deep dive`);
    await until("!!document.querySelector('[data-testid=human-proof]') || !!document.querySelector('[data-testid=chapter-guide]')", "the deep dive to open");
    check((await evaluate("location.hash")).includes("guide=human") && (await evaluate("location.hash")).includes(`chapter=${deep.slug}`),
      "v3: Deep dive opens the chapter's human proof");
    await shot("24b-summary-deep-dive");
  }
  if (sum.crosswalk) {
    await open("panel=steps");
    await until("document.querySelectorAll('[data-testid=remark-row]').length > 0", "the remark's milestones");
    const rows = await evaluate("document.querySelectorAll('[data-testid=remark-row]').length");
    check(rows === sum.crosswalk.milestones.length, `the remark panel lists its ${sum.crosswalk.milestones.length} milestones (${rows})`);
    const panelErrors = await evaluate("document.querySelectorAll('[data-testid=remark-panel] .katex-error').length");
    check(panelErrors === 0, "the milestones' formulas typeset without a KaTeX error");
    const named = sum.crosswalk.milestones.find((m) => m.chapters.length > 0);
    if (named) {
      await evaluate(`document.querySelector('[data-testid=remark-row][data-n="${named.n}"]').scrollIntoView({ block: 'center' })`);
      await sleep(150);
      check(await click(`[data-testid=remark-row][data-n="${named.n}"] [data-testid=remark-chapter]`), `clicked milestone ${named.n}'s first chapter`);
      const slug = sum.steps.find((s) => s.chapter === named.chapters[0])?.slug;
      await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(slug)}`, "the milestone's chapter to open");
      check(true, `milestone ${named.n} opens chapter ${named.chapters[0]}`);
      await shot("24c-summary-remark");
    }
    const noted = sum.steps.find((s) => (s.remark ?? []).length > 0 && s.has_proof);
    const bare = sum.steps.find((s) => (s.remark ?? []).length === 0 && s.has_proof);
    if (noted) {
      await open(`view=summary&chapter=${noted.slug}&guide=human`); // an older link: with guide=… it was read in the guide
      await until("!!document.querySelector('[data-testid=human-proof]')", "the human proof of a chapter with milestones");
      check(await evaluate("document.querySelectorAll('[data-testid=remark-strip-item]').length") === noted.remark.length,
        `the human proof of chapter ${noted.chapter} shows where it sits in the remark`);
    }
    if (bare) {
      await open(`chapter=${bare.slug}&guide=human`);
      await until("!!document.querySelector('[data-testid=human-proof]')", "the human proof of a chapter without milestones");
      check(await evaluate("!document.querySelector('[data-testid=remark-strip]')"), `chapter ${bare.chapter} carries no milestone and shows no empty strip`);
    }
  }
  // 6b-4) book v4: each step in four beats (setup, key trick, why it closes, hands on) and the chapters it hands to
  if (sum.beats) {
    await open("panel=steps");
    await until(`document.querySelectorAll('[data-testid=summary-step]').length === ${sum.steps.length}`, "the summary's steps (v4)");
    const withBeats = sum.steps.filter((s) => s.setup_md && s.trick_md && s.closes_md && s.hands_md).length;
    await until(`document.querySelectorAll('[data-testid=step-beats]').length === ${withBeats}`, "every step's four beats");
    const v4 = await evaluate("({ cards: document.querySelectorAll('[data-testid=step-beats]').length, beats: document.querySelectorAll('[data-testid=step-beats] .step-beat').length, labels: [...new Set([...document.querySelectorAll('[data-testid=step-beats] .step-label')].map((e) => e.textContent))], errors: document.querySelectorAll('[data-testid=step-beats] .katex-error').length, hands: document.querySelectorAll('[data-testid=summary-hands]').length, more: [...document.querySelectorAll('[data-testid=summary-hands-more]')].reduce((n, e) => n + Number(e.dataset.count), 0) })");
    check(withBeats === sum.steps.length && v4.cards === withBeats && v4.beats === 4 * withBeats, `v4: all ${v4.cards} steps are told in four beats`);
    check(v4.labels.join("|") === "Setup|Key trick|Why it closes|Hands on" && v4.errors === 0, "v4: the beats are Setup, Key trick, Why it closes, Hands on, with no KaTeX error");
    const handed = sum.steps.reduce((n, s) => n + (s.hands ?? []).length, 0);
    check(v4.hands + v4.more === handed && v4.hands > 0, `v4: ${v4.hands} 'Hands to' chips shown and ${v4.more} behind a +n chip, one for each chapter a step hands to`);
    const giver = sum.steps.find((s) => (s.hands ?? []).length > 0);
    if (giver) {
      await evaluate(`document.querySelector('[data-testid=summary-step][data-step="${giver.step}"]').scrollIntoView({ block: 'center' })`);
      await still(`[data-testid=summary-step][data-step="${giver.step}"] [data-testid=summary-hands]`);
      // read where the chip leads before clicking it: the flash on the target step is short
      const target = await evaluate(`Number(document.querySelector('[data-testid=summary-step][data-step="${giver.step}"] [data-testid=summary-hands]').textContent)`);
      check(await click(`[data-testid=summary-step][data-step="${giver.step}"] [data-testid=summary-hands]`), `clicked a 'Hands to' chip of step ${giver.step}`);
      await until(`document.querySelector('[data-testid=summary-step][data-step="${target}"]')?.classList.contains('step-flash')`, "the step it hands to to be shown");
      await evaluate(`document.querySelector('[data-testid=summary-step][data-step="${giver.step}"]').scrollIntoView({ block: 'start' })`);
      await sleep(200);
      await shot("24d-summary-beats");
    }
  }
  // 6b-5) the Inspector shows a figure drawn for a summary step, for its own declaration, and says what it was drawn for
  {
    const drawn = sum.steps.find((s) => s.figure?.for_step && sum.refs?.[s.figure.decl_full_name]?.decl_id != null);
    if (drawn) {
      const id = sum.refs[drawn.figure.decl_full_name].decl_id;
      await open(`view=summary&decl=${id}`);
      await until("!!document.querySelector('[data-testid=inspector-step-figure]')", "the Inspector's step figure");
      sb = await sidebar();
      check(sb.side === "open" && /Declaration/.test(sb.tab) && /panel=decl/.test(sb.hash) && !/view=summary/.test(sb.hash),
        `a link that names a declaration opens the panel on it (an older #view=summary&decl link becomes ${sb.hash})`);
      const fig = await evaluate("(() => { const e = document.querySelector('[data-testid=inspector-step-figure]'); const img = e.querySelector('img'); return { text: e.textContent, img: !!img }; })()");
      check(fig.img && fig.text.includes(`Drawn for step ${drawn.step} of the proof in 20 steps`), `the Inspector shows the figure drawn for step ${drawn.step}, for its own declaration, and says so`);
      check(await evaluate("!!document.querySelector('[data-testid=r3-audit]')"), "that declaration opens to R3's audited explanation, not a bare signature");
      await shot("24e-inspector-step-figure");
    }
  }
  const remarkLine = await evaluate("fetch('/api/summary/figures').then(r => r.json()).then(d => (d.remark && d.remark.text) || '')");
  check(!/claude|anthropic|openai/i.test(remarkLine), "the main line's line from the remark names no assistant or company");
  await open("panel=steps");
  await until(`document.querySelectorAll('[data-testid=summary-step]').length === ${sum.steps.length}`, "the summary again");
  const uses = sum.steps.find((s) => s.uses.length > 0);
  if (uses) {
    await evaluate(`document.querySelector('[data-testid=summary-step][data-step="${uses.step}"]').scrollIntoView({ block: 'center' })`);
    await still(`[data-testid=summary-step][data-step="${uses.step}"] [data-testid=summary-uses]`);
    check(await click(`[data-testid=summary-step][data-step="${uses.step}"] [data-testid=summary-uses]`), `clicked a 'Uses' chip of step ${uses.step}`);
    await until(`document.querySelector('[data-testid=summary-step][data-step="${uses.uses[0].chapter}"]')?.classList.contains('step-flash')`, "the used step to be shown");
  }
  // 6c) the main line and the summary's figures: the diagram of exact Lean paths, the √x ceiling and ζ in polar
  // form, each figure moved by a live (unfrozen) control, the step thumbnails and the summary's own R3 verdict
  if (sum.mainline?.graph) {
    await open("panel=steps");
    await until("document.querySelectorAll('[data-testid=mainline-node]').length > 0", "the main line's diagram");
    const nodes = await evaluate("document.querySelectorAll('[data-testid=mainline-node]').length");
    check(nodes === sum.mainline.graph.anchors.length, `the main line draws its ${sum.mainline.graph.anchors.length} anchors (${nodes})`);
    if (sum.mainline.text) {
      if (sum.mainline.text.audit?.verdict) {
        check(await evaluate("!!document.querySelector('[data-testid=mainline-audit]')"), `the main line shows R3's verdict (${sum.mainline.text.audit.verdict})`);
      }
      check(await evaluate("(document.querySelector('[data-testid=mainline-text]')?.textContent ?? '').length > 200"),
        "the main line's text is on the page");
    }
    const figs = await evaluate("fetch('/api/summary/figures').then(r => r.json()).then(d => d.available)");
    if (figs) {
      await until("!!document.querySelector('[data-testid=fig-polar]') && !!document.querySelector('[data-testid=fig-ceiling]')", "the summary's figures");
      await evaluate("document.querySelector('[data-testid=fig-polar]').scrollIntoView({ block: 'center' })");
      const t0 = Number(await evaluate("document.querySelector('[data-testid=fig-polar]').dataset.t"));
      check(await click("[data-testid=polar-play]"), "pressed ▶ on the ζ trace");
      await sleep(1600);
      const t1 = Number(await evaluate("document.querySelector('[data-testid=fig-polar]').dataset.t"));
      check(Number.isFinite(t1) && t1 !== t0, `the ζ trace plays on the real clock (t ${t0} -> ${t1})`);
      await until("Number(document.querySelector('[data-testid=fig-polar]').dataset.zerosPassed) >= 1", "the trace to pass its first zero", 25000);
      check(true, "the ζ trace counts a zero once it passes the centre");
      await evaluate(`(() => { const s = document.querySelector('[data-testid=polar-sigma]'); const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; set.call(s, '2'); s.dispatchEvent(new Event('input', { bubbles: true })); return true; })()`);
      await until("document.querySelector('[data-testid=fig-polar]').dataset.sigma === '0.6' && !!document.querySelector('[data-testid=polar-closest]')", "σ = 0.6 to show its closest approach");
      check(/never 0/.test(await evaluate("document.querySelector('[data-testid=polar-closest]').textContent")), "off the line the trace never reaches 0");
      await shot("26-summary-polar");
      await evaluate("document.querySelector('[data-testid=fig-ceiling]').scrollIntoView({ block: 'center' })");
      await evaluate(`(() => { const s = document.querySelector('[data-testid=ceiling-zeros]'); const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; set.call(s, '4'); s.dispatchEvent(new Event('input', { bubbles: true })); return true; })()`);
      await until("document.querySelector('[data-testid=fig-ceiling]').dataset.zeros === '30'", "the explicit formula to take 30 zeros");
      check(true, "the explicit-formula slider moves the √x figure");
      await shot("27-summary-ceiling");
    }
    const thumbs = await evaluate("document.querySelectorAll('[data-testid=step-figure]').length");
    const withFig = sum.steps.filter((s) => s.figure).length;
    check(thumbs === withFig, `every step with a figure shows its thumbnail (${thumbs} of ${withFig})`);
    if (thumbs) {
      check(await click("[data-testid=step-figure]"), "opened a step's figure");
      await until("!!document.querySelector('[data-testid=step-lightbox]')", "the figure's lightbox");
      await press("Escape", 27);
      await until("!document.querySelector('[data-testid=step-lightbox]')", "Escape to close the lightbox");
    }
    if (sum.review?.verdict) check(await evaluate("!!document.querySelector('[data-testid=summary-review]')"), "the summary shows R3's verdict on itself");
  }
  await open(`panel=steps&chapter=${sum.steps[sum.steps.length - 1].slug}`);
  await until(`document.querySelector('[data-testid=summary-step][data-step="${sum.steps.length}"]')?.classList.contains('step-current')`, "a link to a step of the summary to mark its step");
  await sleep(200);
  check(await stepInView(sum.steps.length), "the step the link names is in view");
  for (const link of ["cinema&view=summary&freeze=12.5", "cinema&panel=steps&freeze=12.5"]) {
    await open(link);
    await ready();
    check(await evaluate("!document.querySelector('[data-testid=summary-view]')"), `cinema: the summary is never on stage (#${link})`);
    check(await evaluate(`location.hash === ${JSON.stringify(`#${link}`)} && !document.querySelector('[data-testid=side-rail], [data-testid=side-resizer], [data-testid=side-collapse], [data-testid=side-tab-steps]')`),
      "cinema: no rail, no border to drag and no third tab, and the capture link is left as it was written");
  }
  await open(`cinema&freeze=12.5&chapter=${last}`);
  await ready();
  await until(`document.querySelector('[data-testid=chapter-guide]')?.dataset.slug === ${JSON.stringify(last)}`, "cinema: the last chapter in the drawer");
  check(await evaluate("!document.querySelector('[data-testid=guide-view-switch], [data-testid=proof-view], [data-testid=human-proof], [data-testid=read-summary]')"),
    "cinema: the drawer reads as before (no proof tabs, no summary link)");
  check(await evaluate("!document.querySelector('[data-testid=guide-remark], [data-testid=remark-strip], [data-testid=remark-panel], [data-testid=remark-badge]')"),
    "cinema: nothing of the remark crosswalk is drawn");

  // 7) frame pacing (software GL here: an upper bound on trouble, not a prediction)
  const frames = await evaluate("new Promise((done) => { const t = []; const step = (now) => { t.push(now); if (t.length < 90) requestAnimationFrame(step); else { const d = t.slice(1).map((v, i) => v - t[i]).sort((a, b) => a - b); done({ median: d[Math.floor(d.length / 2)], p95: d[Math.floor(d.length * 0.95)] }); } }; requestAnimationFrame(step); })");
  console.log(`note frame time on ${gl}: median ${frames.median.toFixed(1)} ms, p95 ${frames.p95.toFixed(1)} ms`);

  if (args["proof-shots"]) await proofShots();
  check(errors.length === 0, `no console errors${errors.length ? `: ${errors.slice(0, 5).join(" | ")}` : ""}`);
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
