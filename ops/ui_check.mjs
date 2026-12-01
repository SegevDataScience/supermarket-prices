// Accessibility + app-shell check of the family page, in a real browser (CI only - never on the owner's PC).
//
//   node ops/ui_check.mjs <site dir> --axe <axe.min.js> [--shots <dir>] [--out ui.json]     (CHROME=/path/to/chrome)
//
// Drives the page through its main states - home, the "did you mean" picker, results, results with "where the savings
// come from" open - on a phone (375 px) and a desktop (1280 px), in light and dark mode, and for each state:
//   - axe-core (WCAG 2.0/2.1/2.2 A + AA rules): violations by impact
//   - tap targets: every visible control at least 44 x 44 px (inline links in running text excepted)
//   - keyboard: every focusable control shows a visible focus indicator; the picker keeps focus inside, Esc closes it
//     and focus returns; reflow: no horizontal scroll at 320 px wide (= 200% zoom of a 640 px window)
// Screenshots (PNG) go to --shots. Prints counts only - no data. Exit 1 if a serious/critical axe violation or a
// failed check remains.
import { spawn } from "node:child_process";
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const args = process.argv.slice(2);
const opt = (k, d) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };
const SITE = path.resolve(args[0] || "site");
const AXE = fs.readFileSync(opt("--axe"), "utf8");
const SHOTS = opt("--shots", null), OUT = opt("--out", "ui.json");
const CHROME = process.env.CHROME || "google-chrome";
// a generic list (no one's real list): staples + a few words with several different products (opens the picker)
const LIST = ["חלב 3%", "לחם", "ביצים", "קוטג'", "שמן זית", "קפה טורקי", "טונה", "גבינה צהובה", "אורז", "במבה"].join("\n");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });

const TYPES = { ".html": "text/html; charset=utf-8", ".json": "application/json", ".js": "text/javascript", ".css": "text/css",
  ".webmanifest": "application/manifest+json", ".png": "image/png", ".svg": "image/svg+xml" };
const server = http.createServer((req, res) => {
  const rel = decodeURIComponent(req.url.split("?")[0]).replace(/^\/+/, "") || "index.html";
  const f = path.join(SITE, rel);
  if (!f.startsWith(SITE) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { res.writeHead(404); return res.end(); }
  res.writeHead(200, { "Content-Type": TYPES[path.extname(f)] || "application/octet-stream" });
  fs.createReadStream(f).pipe(res);
});
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const base = `http://127.0.0.1:${server.address().port}/`;

const prof = fs.mkdtempSync(path.join(os.tmpdir(), "ui-"));
const port = 9800 + Math.floor(Math.random() * 150);
const br = spawn(CHROME, ["--headless=new", "--no-sandbox", `--remote-debugging-port=${port}`, `--user-data-dir=${prof}`,
  "--no-first-run", "--lang=he", "about:blank"], { stdio: "ignore" });
let done = false;
function cleanup() { if (done) return; done = true; try { br.kill(); } catch {} server.close(); setTimeout(() => { try { fs.rmSync(prof, { recursive: true, force: true }); } catch {} }, 1500); }
let wsUrl;
for (let i = 0; i < 60 && !wsUrl; i++) {
  try { wsUrl = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find((t) => t.type === "page")?.webSocketDebuggerUrl; } catch {}
  if (!wsUrl) await sleep(500);
}
if (!wsUrl) { console.error("browser did not start"); cleanup(); process.exit(1); }
const ws = new WebSocket(wsUrl);
await new Promise((r) => ws.addEventListener("open", r));
let id = 1; const pend = new Map(); const jsErrors = [];
const send = (method, params = {}) => new Promise((r) => {
  const i = id++;
  const t = setTimeout(() => { if (pend.has(i)) { pend.delete(i); r({}); } }, 30000);
  pend.set(i, (m) => { clearTimeout(t); r(m); });
  ws.send(JSON.stringify({ id: i, method, params }));
});
ws.addEventListener("message", (ev) => {
  const m = JSON.parse(ev.data);
  if (m.id && pend.has(m.id)) { pend.get(m.id)(m); pend.delete(m.id); return; }
  if (m.method === "Runtime.exceptionThrown") jsErrors.push((m.params.exceptionDetails.exception?.description || "").slice(0, 160));
});
const js = async (e) => (await send("Runtime.evaluate", { expression: e, returnByValue: true, awaitPromise: true })).result?.result?.value;
const key = async (k, code, kc) => {
  await send("Input.dispatchKeyEvent", { type: "keyDown", key: k, code, windowsVirtualKeyCode: kc });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: k, code, windowsVirtualKeyCode: kc });
};
await send("Runtime.enable"); await send("Page.enable"); await send("Network.enable");
await send("Network.setCacheDisabled", { cacheDisabled: true });

const VIEWS = { mobile: { width: 375, height: 812, deviceScaleFactor: 2, mobile: true }, desktop: { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false } };
async function view(v, height) { await send("Emulation.setDeviceMetricsOverride", { ...VIEWS[v], ...(height ? { height } : {}) }); }
async function shot(name, full) {
  if (!SHOTS) return;
  let h = null;
  if (full) { h = Math.min(4000, Math.ceil(await js("document.documentElement.scrollHeight"))); await send("Emulation.setDeviceMetricsOverride", { ...CUR, height: h }); await sleep(400); }
  const r = await send("Page.captureScreenshot", { format: "png" });
  if (r.result?.data) fs.writeFileSync(path.join(SHOTS, name + ".png"), Buffer.from(r.result.data, "base64"));
  if (full) { await send("Emulation.setDeviceMetricsOverride", CUR); await sleep(200); }
}
let CUR = VIEWS.mobile;

async function axe(context) {
  await js(`window.axe ? true : (() => { ${AXE}; return true; })()`);
  return await js(`axe.run(${context ? JSON.stringify(context) : "document"}, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] },
    resultTypes: ["violations"] }).then((r) => r.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length,
    targets: v.nodes.slice(0, 3).map((n) => n.target.join(" ").slice(0, 120)) })))`) || [{ id: "axe-did-not-run", impact: "critical", nodes: 1, targets: [] }];
}
// visible controls smaller than 44 x 44 (a checkbox / radio counts with its label; inline links in text are exempt)
const TAPS = `(() => { const bad = [];
  const vis = (el) => { const r = el.getBoundingClientRect(), s = getComputedStyle(el); return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && !el.closest("[hidden],.sr-only,.leaflet-control-attribution,.leaflet-pane"); };
  const scope = document.querySelector("dialog[open]") || document;
  for (const el of scope.querySelectorAll("a[href],button,input,select,textarea,summary,[role=button],[tabindex='0']")) {
    if (!vis(el) || el.disabled) continue;
    if (el.matches("a") && el.closest("p,li.fine,small,.fine,.notes,details.how li,.card-where,.who small,footer")) continue;
    let t = el; if (el.matches("input[type=checkbox],input[type=radio]")) t = el.closest("label") || el;
    const r = t.getBoundingClientRect();
    if (r.width < 43.5 || r.height < 43.5) bad.push((el.id ? "#" + el.id : el.tagName.toLowerCase() + (el.className && typeof el.className === "string" ? "." + el.className.split(" ")[0] : "")) + " " + Math.round(r.width) + "x" + Math.round(r.height));
  } return bad; })()`;
const FOCUSVIS = `(() => { const el = document.activeElement; if (!el || el === document.body) return null; const s = getComputedStyle(el);
  const lab = el.matches("input[type=radio],input[type=checkbox]") ? el.closest("label") : null, ls = lab ? getComputedStyle(lab) : null;
  const on = (x) => x && ((x.outlineStyle !== "none" && parseFloat(x.outlineWidth) >= 2) || (x.boxShadow && x.boxShadow !== "none"));
  return on(s) || on(ls) ? "ok" : (el.id ? "#" + el.id : el.tagName.toLowerCase()); })()`;

const WIDE = `(() => { const W = document.documentElement.clientWidth, out = [];
  for (const el of document.querySelectorAll("body *")) { const r = el.getBoundingClientRect();
    if (r.width && (r.left < -1 || r.right > W + 1) && !el.closest(".sr-only,.skip,dialog:not([open]),[hidden]")) {
      const c = el.parentElement && (() => { const p = el.parentElement.getBoundingClientRect(); return p.left < -1 || p.right > W + 1; })();
      if (!c) out.push((el.id ? "#" + el.id : el.tagName.toLowerCase() + (typeof el.className === "string" && el.className ? "." + el.className.split(" ")[0] : "")) + " " + Math.round(r.left) + ".." + Math.round(r.right)); } }
  return out.slice(0, 8); })()`;
const result = { states: {}, axe_serious: 0, axe_total: 0, small_targets: 0, focus_missing: 0, reflow_overflow: 0, picker_trap_ok: 0, js_errors: 0, missing_results: 0 };
const note = (name, data) => { result.states[name] = data; };

async function load(scheme) {
  await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: scheme }, { name: "prefers-reduced-motion", value: "reduce" }] });
  await send("Storage.clearDataForOrigin", { origin: base.replace(/\/$/, ""), storageTypes: "local_storage,service_workers,cache_storage" });
  await send("Page.navigate", { url: base + "?qa=1" });
  for (let i = 0; i < 80; i++) { await sleep(500); if (await js(`!!document.getElementById("datapill") && !/טוען/.test(document.getElementById("datapill").textContent)`)) break; }
  await sleep(800);
}
async function setPlace() {
  await js(`(() => { const c = document.getElementById("city"); c.value = "תל אביב - יפו"; c.dispatchEvent(new Event("input")); c.dispatchEvent(new Event("change")); return true; })()`);
  await sleep(1500);
}
async function runUntil(stateJs, ms = 60000) { for (let t = 0; t < ms; t += 400) { await sleep(400); if (await js(stateJs)) return true; } return false; }
const PICKER = `!!document.querySelector("dialog#picker[open]")`, RESULTS = `!!document.querySelector("#out .cards")`;

async function check(name, opts = {}) {
  const a = await axe(opts.context);
  const serious = a.filter((v) => v.impact === "serious" || v.impact === "critical");
  const taps = await js(TAPS) || [];
  note(name, { axe: a, small_targets: taps.slice(0, 12), small_count: taps.length });
  result.axe_serious += serious.length; result.axe_total += a.length; result.small_targets += taps.length;
  console.log(`${name}: axe ${a.length} (serious/critical ${serious.length}) · small targets ${taps.length}${taps.length ? " " + JSON.stringify(taps.slice(0, 6)) : ""}`);
  serious.forEach((v) => console.log(`  axe ${v.impact}: ${v.id} x${v.nodes} ${JSON.stringify(v.targets)}`));
}

for (const scheme of ["light", "dark"]) {
  for (const v of ["mobile", "desktop"]) {
    CUR = VIEWS[v]; await view(v);
    const tag = `${v}-${scheme}`;
    await load(scheme);
    await shot(`1-home-${tag}`, true); await check(`home ${tag}`);
    if (v === "mobile" && scheme === "light") {   // keyboard: Tab through the page, every stop shows focus
      const missing = new Set();
      await js(`document.activeElement && document.activeElement.blur(); window.scrollTo(0, 0); true`);
      for (let i = 0; i < 40; i++) { await key("Tab", "Tab", 9); const r = await js(FOCUSVIS); if (r && r !== "ok") missing.add(r); }
      result.focus_missing = missing.size; note("keyboard focus", { missing: [...missing] });
      console.log(`keyboard: ${missing.size} focus stops without a visible indicator`);
    }
    await setPlace();
    await js(`document.getElementById("q").value = ${JSON.stringify(LIST)}; const g = document.getElementById("go"); g.focus(); g.click(); true`);
    const gotPicker = await runUntil(`${PICKER} || ${RESULTS}`, 120000) && await js(PICKER);
    if (gotPicker) {
      await sleep(500);
      await shot(`2-picker-${tag}`, false); await check(`picker ${tag}`, { context: "dialog#picker" });
      if (v === "mobile" && scheme === "light") {   // the modal keeps focus inside; Esc closes it; focus comes back
        let inside = true;
        for (let i = 0; i < 30; i++) { await key("Tab", "Tab", 9); if (!(await js(`!!document.activeElement && !!document.activeElement.closest("dialog#picker")`))) inside = false; }
        await key("Escape", "Escape", 27); await sleep(600);
        const closed = !(await js(PICKER)), back = await js(`document.activeElement && document.activeElement.id`);
        result.picker_trap_ok = inside && closed && back === "go" ? 1 : 0;
        note("picker keyboard", { focus_stays_inside: inside, esc_closes: closed, focus_returns_to: back });
        console.log(`picker keyboard: inside ${inside}, Esc closes ${closed}, focus back to #${back}`);
        await js(`(() => { const T = window.__dlg = [], t0 = performance.now(), P = HTMLDialogElement.prototype, st = () => (new Error().stack || "").split("\\n").slice(2, 6).map((x) => x.trim().slice(0, 90)).join(" < ");
          for (const m of ["showModal", "close"]) { const o = P[m]; P[m] = function (...a) { T.push([Math.round(performance.now() - t0), m, st()]); return o.apply(this, a); }; }
          const d = document.getElementById("picker"); ["cancel", "close"].forEach((ev) => d.addEventListener(ev, () => T.push([Math.round(performance.now() - t0), "event " + ev, ""])));
          return true; })()`);
        console.log(`before re-search: ${JSON.stringify(await js(`(() => { const g = document.getElementById("go");
          window.__clicks = 0; window.addEventListener("click", (e) => { if (e.target.closest && e.target.closest("#go")) window.__clicks++; }, true);
          return { inert: !!g.closest("[inert]"), open: [...document.querySelectorAll("dialog")].map((d) => d.id + ":" + d.open + ":" + d.matches(":modal")),
                   active: document.activeElement && (document.activeElement.id || document.activeElement.tagName), disabled: g.disabled, text: g.textContent }; })()`))}`);
        await js(`const g = document.getElementById("go"); g.focus(); g.click(); true`);
        await sleep(300); console.log(`click events on #go: ${await js(`window.__clicks`)}`); console.log(`re-search: go after 300 ms "${await js(`document.getElementById("go").textContent`)}"`);
        const t0 = Date.now(), again = await runUntil(`${PICKER} || ${RESULTS}`, 180000); await sleep(400);   // the picker can take ~40 s (P3)
        console.log(`re-search after Esc: picker ${await js(PICKER)}, results ${await js(RESULTS)}, ${again ? "after" : "nothing after"} ${Math.round((Date.now() - t0) / 1000)} s, go disabled ${await js(`document.getElementById("go").disabled`)}`);
        console.log(`dialog calls: ${JSON.stringify(await js(`window.__dlg`))}`);
      }
      await js(`document.getElementById("pk-all").click(); true`);
    } else note(`picker ${tag}`, { shown: false });
    if (!(await runUntil(RESULTS, 120000))) {
      console.log(`  #out: ${await js(`(document.getElementById("out").textContent || "").trim().slice(0, 80)`)} · go "${await js(`document.getElementById("go").textContent`)}"`); result.missing_results++; console.log(`no results ${tag}`); note(`results ${tag}`, { shown: false }); }
    await sleep(1500);
    await js(`window.scrollTo(0, 0); true`);
    await shot(`3-results-${tag}`, true); await check(`results ${tag}`);
    await js(`(() => { const d = document.getElementById("savings"); if (d) { d.open = true; d.scrollIntoView({ block: "start" }); } return !!d; })()`);
    await sleep(600);
    await shot(`4-savings-${tag}`, false); await check(`savings open ${tag}`);
    if (v === "mobile" && scheme === "light") {   // reflow: 320 px wide (200% zoom) - no horizontal scroll
      let over = 0;
      for (const w of [320]) {
        await send("Emulation.setDeviceMetricsOverride", { ...VIEWS.mobile, width: w }); await sleep(600);
        const o = await js(`document.documentElement.scrollWidth - document.documentElement.clientWidth`);
        console.log("overflowing at 320px:", JSON.stringify(await js(WIDE)));
        if (o > 1) over++;
        note(`reflow ${w}px results`, { overflow_px: o });
        await js(`window.scrollTo(0, 0); true`); await load("light");
        const o2 = await js(`document.documentElement.scrollWidth - document.documentElement.clientWidth`);
        console.log("overflowing at 320px (home):", JSON.stringify(await js(WIDE)));
        if (o2 > 1) over++;
        note(`reflow ${w}px home`, { overflow_px: o2 });
        console.log(`reflow ${w}px: results ${o}px, home ${o2}px horizontal overflow`);
      }
      result.reflow_overflow = over;
      await view(v);
    }
  }
}
result.js_errors = jsErrors.length;
if (jsErrors.length) console.error("JS errors:", JSON.stringify(jsErrors.slice(0, 5)));
fs.writeFileSync(OUT, JSON.stringify(result, null, 1));
console.log(JSON.stringify({ axe_serious: result.axe_serious, axe_total: result.axe_total, small_targets: result.small_targets,
  focus_missing: result.focus_missing, reflow_overflow: result.reflow_overflow, picker_trap_ok: result.picker_trap_ok, js_errors: result.js_errors, missing_results: result.missing_results }));
cleanup();
const ok = !result.axe_serious && !result.small_targets && !result.focus_missing && !result.reflow_overflow && result.picker_trap_ok && !result.js_errors && !result.missing_results;
setTimeout(() => process.exit(ok ? 0 : 1), 1800);
