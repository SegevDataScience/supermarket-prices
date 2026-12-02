// SEC10: the page treats every chain / Kaggle / map value as untrusted text. This check proves it in a real browser:
// it serves a built site and rewrites the page's own data files as it serves them, so every
// store name + address, brand, chain name and the names of the searched products carry attack strings, runs a real
// search, opens every result row and every map pin - and fails if any injected markup ran or became an element.
//
//   node ops/xss_check.mjs <site dir>        (CHROME=/path/to/chrome or msedge; default: google-chrome)
//
// Works with both page versions (data/*.json today, d/ packed files on site-v2). Prints counts only - never data.
import { spawn } from "node:child_process";
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const SITE = path.resolve(process.argv[2] || "site");
const CHROME = process.env.CHROME || "google-chrome";
const P = `"'><img src=x onerror="window.__xss=(window.__xss||0)+1"><svg onload="window.__xss=(window.__xss||0)+1">`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const fail = (m) => { console.error("XSS CHECK FAILED: " + m); cleanup(); process.exit(1); };

// --- what to poison, per data file
const poisonName = (n) => (typeof n === "string" && /חלב|לחם/.test(n) ? `${n} ${P}` : n);
function rewrite(url, data) {
  const u = url.split("?")[0];
  if (/\/data\/stores\.json$/.test(u)) data.stores.forEach((s) => { s.name = P + s.name; s.addr = P + (s.addr || ""); });
  else if (/\/data\/products\.json$/.test(u)) data.forEach((r) => { r[1] = poisonName(r[1]); r[4] = P; });
  else if (/\/(data\/health\.json|d\/health\.[^/]*\.json)$/.test(u)) { Object.values(data.chains || {}).forEach((c) => { c.name = P + (c.name || ""); }); data.notice = [...(Array.isArray(data.notice) ? data.notice : []), P]; }
  else if (/\/d\/t\/[^/]+\.json$/.test(u)) (Array.isArray(data) ? data : []).forEach((s) => { if (Array.isArray(s)) { s[1] = P + s[1]; s[3] = P + (s[3] || ""); } });
  else if (/\/d\/n\/[^/]+\.json$/.test(u)) Object.values(data.p || {}).forEach((r) => { r[1] = poisonName(r[1]); r[4] = P; });
  else if (/\/d\/bc\/[^/]+\.json$/.test(u)) { if (Array.isArray(data)) data.forEach((k, i) => { data[i] = P + k; }); }
  else if (/\/d\/ns\/[^/]+\.json$/.test(u)) (Array.isArray(data) ? data : []).forEach((r) => { if (Array.isArray(r)) { r[1] = poisonName(r[1]); r[4] = P; } });
  else return null;
  rewritten++;
  return data;
}
let rewritten = 0;
// --- a tiny static server (no query strings, no directory listing); data files are poisoned as they are served
const TYPES = { ".html": "text/html; charset=utf-8", ".json": "application/json", ".js": "text/javascript", ".css": "text/css" };
const server = http.createServer((req, res) => {
  const rel = decodeURIComponent(req.url.split("?")[0]).replace(/^\/+/, "") || "index.html";
  const f = path.join(SITE, rel);
  if (!f.startsWith(SITE) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { res.writeHead(404); return res.end(); }
  if (f.endsWith(".json")) {
    let out = null;
    try { out = rewrite("/" + rel.split(path.sep).join("/"), JSON.parse(fs.readFileSync(f, "utf8"))); } catch {}
    if (out) { res.writeHead(200, { "Content-Type": "application/json" }); return res.end(JSON.stringify(out)); }
  }
  res.writeHead(200, { "Content-Type": TYPES[path.extname(f)] || "application/octet-stream" });
  fs.createReadStream(f).pipe(res);
});
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const base = `http://127.0.0.1:${server.address().port}/`;

// --- the browser
const prof = fs.mkdtempSync(path.join(os.tmpdir(), "xss-"));
const port = 9300 + Math.floor(Math.random() * 500);
const br = spawn(CHROME, ["--headless=new", "--no-sandbox", `--remote-debugging-port=${port}`, `--user-data-dir=${prof}`,
  "--no-first-run", "about:blank"], { stdio: "ignore" });
function cleanup() { try { br.kill(); } catch {} server.close(); setTimeout(() => { try { fs.rmSync(prof, { recursive: true, force: true }); } catch {} }, 1500); }
let wsUrl;
for (let i = 0; i < 60 && !wsUrl; i++) {
  try { wsUrl = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find((t) => t.type === "page")?.webSocketDebuggerUrl; } catch {}
  if (!wsUrl) await sleep(500);
}
if (!wsUrl) fail("browser did not start");
const ws = new WebSocket(wsUrl);
await new Promise((r) => ws.addEventListener("open", r));
let id = 1; const pend = new Map(); const dialogs = []; const cspBlocked = []; const jsErrors = [];
const send = (method, params = {}) => new Promise((r) => {
  const i = id++;
  const t = setTimeout(() => { if (pend.has(i)) { pend.delete(i); if (process.env.XSS_DEBUG) console.error("timeout:", method); r({}); } }, 15000);
  pend.set(i, (m) => { clearTimeout(t); r(m); });
  ws.send(JSON.stringify({ id: i, method, params }));
});
const js = async (e) => (await send("Runtime.evaluate", { expression: e, returnByValue: true, awaitPromise: true })).result?.result?.value;

ws.addEventListener("message", async (ev) => {
  const m = JSON.parse(ev.data);
  if (m.id && pend.has(m.id)) { pend.get(m.id)(m); pend.delete(m.id); return; }
  if (m.method === "Log.entryAdded" && /Content.Security.Policy/i.test(m.params.entry.text || "")) cspBlocked.push((m.params.entry.text || "").slice(0, 160));
  if (m.method === "Runtime.consoleAPICalled" && m.params.type === "error" && /Content.Security.Policy/i.test(JSON.stringify(m.params.args))) cspBlocked.push("console");
  if (m.method === "Runtime.exceptionThrown") jsErrors.push((m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text || "").slice(0, 160));
  if (m.method === "Page.javascriptDialogOpening") { dialogs.push(1); send("Page.handleJavaScriptDialog", { accept: true }); }
});
await send("Runtime.enable"); await send("Page.enable"); await send("Log.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", { cacheDisabled: true });
await send("Emulation.setDeviceMetricsOverride", { width: 1000, height: 1400, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: base + "?qa=1" });
for (let i = 0; i < 60; i++) { await sleep(500); if (await js(`!!document.getElementById("city") && document.readyState === "complete"`)) break; }
await sleep(2500);
await js(`(() => { const c = document.getElementById("city"); c.value = "תל אביב - יפו"; c.dispatchEvent(new Event("input")); c.dispatchEvent(new Event("change")); return true; })()`);
await sleep(2000);
await js(`(() => { const r = document.getElementById("rad"); if (r) { r.value = [...r.options].some((o) => o.value === "5") ? "5" : r.value; r.dispatchEvent(new Event("change")); } return true; })()`);
await js(`document.getElementById("q").value = "חלב\\nלחם"; document.getElementById("go").click(); true`);
for (let i = 0; i < 120; i++) {
  await sleep(500);
  if (await js(`(() => { const d = document.querySelector("dialog[open]"); if (d) { (document.getElementById("pk-all") || document.getElementById("pk-ok"))?.click(); } return !!document.querySelector("#out .cards, #out .prod, #out table"); })()`)) break;
}
await sleep(1500);
// open every lazy part: result rows (details), the store lists, map pins (popups), the data-health table
await js(`(() => { document.querySelectorAll("details").forEach((d) => { d.open = true; d.dispatchEvent(new Event("toggle")); }); return true; })()`);
await sleep(1500);
await js(`(() => { document.querySelectorAll(".leaflet-marker-icon").forEach((m) => m.dispatchEvent(new MouseEvent("click", { bubbles: true }))); return true; })()`);
await sleep(1500);
const r = await js(`(() => ({
  ran: window.__xss || 0,
  elements: document.querySelectorAll('img[src="x"], svg[onload], [onerror], [onload]').length,
  shownAsText: (document.body.innerText.match(/onerror=/g) || []).length,
  results: document.querySelectorAll("#out .prod, #out .card, #out li").length,
  map_tiles: document.querySelectorAll(".leaflet-tile").length,
}))()`);
console.log(JSON.stringify({ data_files_poisoned: rewritten, script_ran: r?.ran, injected_elements: r?.elements, dialogs: dialogs.length,
  attack_strings_shown_as_text: r?.shownAsText, result_rows: r?.results, map_tiles: r?.map_tiles, csp_blocked: cspBlocked.length,
  js_errors: jsErrors.length }));
if (cspBlocked.length) console.error("CSP blocked:", JSON.stringify(cspBlocked.slice(0, 5)));
if (jsErrors.length) console.error("JS errors:", JSON.stringify(jsErrors.slice(0, 5)));
if (!r) fail("page did not answer");
if (rewritten < 2) fail(`only ${rewritten} data files were poisoned - the check did not reach the data`);
if (r.ran || r.elements || dialogs.length) fail("injected markup ran or became an element");
if (cspBlocked.length) fail("the Content-Security-Policy blocked something the page needs (or an injection attempt reached the browser)");
if (jsErrors.length) fail("the page threw JavaScript errors");
if (!r.shownAsText) fail("no attack string reached the page - the search did not render poisoned data");
console.log("XSS check: OK - every poisoned value was shown as plain text");
cleanup();
setTimeout(() => process.exit(0), 1800);
