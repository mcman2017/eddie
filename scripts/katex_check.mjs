// Render formulas with the UI's own KaTeX and report the ones it cannot render.
//
//   echo '[["\\zeta(s)", false], ["\\frac{1}{2", true]]' | node scripts/katex_check.mjs
//   -> [[1, "KaTeX parse error: ..."]]
//
// The options match web/src/MathProse.tsx (trust off, Unicode allowed), except that errors are
// thrown instead of drawn in red: a formula that fails here would show as an error on the page.
import { createRequire } from "node:module";

const require = createRequire(new URL("../web/package.json", import.meta.url));
const katex = require("katex");

let input = "";
for await (const chunk of process.stdin) input += chunk;
const items = JSON.parse(input || "[]");
const errors = [];
items.forEach(([tex, display], i) => {
  try {
    katex.renderToString(tex, { displayMode: Boolean(display), throwOnError: true, strict: "ignore", trust: false, output: "html" });
  } catch (err) {
    errors.push([i, String(err && err.message ? err.message : err).slice(0, 300)]);
  }
});
process.stdout.write(JSON.stringify(errors));
