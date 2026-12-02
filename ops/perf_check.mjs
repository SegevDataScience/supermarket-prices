// Site speed check (P1-P4) on a throttled mobile profile, no dependencies (Node 22+, Chrome or Edge).
//
//   node ops/perf_check.mjs SITE_DIR [--out result.json] [--baseline ops/perf_baseline.json] [--only p1]
//
// Serves SITE_DIR like GitHub Pages (gzip, ETag, Cache-Control: max-age=600) on a local port, opens the page in a
// fresh headless browser profile with "Fast 4G" (60 ms RTT, 9 Mbps down, 1.5 Mbps up) and a 4x CPU slowdown, then:
//   P1  Jerusalem / Jaffa St, 4-item list, fresh visit: time from clicking search to results (picker time excluded),
//       bytes downloaded
//   P2  repeat visit (same profile): bytes downloaded vs the fresh visit (SITE_DIR2 = an updated site, optional)
//   P3  147-item list: time to the picker, results after the picker, a radius change
//   P4  Tel Aviv / Dizengoff, 20 km: time to results and JS heap
// With --baseline: exit 1 if P1 time or the site data size is more than 20% worse than the baseline (the CI check).
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import zlib from "node:zlib";
import crypto from "node:crypto";
import os from "node:os";

const args = process.argv.slice(2);
const opt = (k, d) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };
const SITE = path.resolve(args[0] || "site"), SITE2 = opt("--site2"), OUT = opt("--out"), BASE = opt("--baseline");
const ONLY = opt("--only", "all");
const BROWSER = process.env.CHROME || [
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe", "/usr/bin/google-chrome", "/usr/bin/chromium-browser",
  "/usr/bin/chromium"].find((p) => fs.existsSync(p));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const LIST4 = "חלב 3%\nלחם אחיד\nעגבניות\nבמבה";
const LIST147 = fs.existsSync(path.join(path.dirname(new URL(import.meta.url).pathname.replace(/^\/(\w:)/, "$1")), "perf_list147.txt"))
  ? fs.readFileSync(path.join(path.dirname(new URL(import.meta.url).pathname.replace(/^\/(\w:)/, "$1")), "perf_list147.txt"), "utf8") : null;

// ---------- a GitHub-Pages-like static server ----------
const TYPES = { ".html": "text/html; charset=utf-8", ".json": "application/json", ".js": "text/javascript", ".txt": "text/plain; charset=utf-8" };
let root = SITE;
const server = http.createServer((req, res) => {
  const u = decodeURIComponent(new URL(req.url, "http://x").pathname);
  let f = path.join(root, u.endsWith("/") ? u + "index.html" : u);
  if (!f.startsWith(root) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { res.writeHead(404); return res.end(); }
  const body = fs.readFileSync(f), etag = '"' + crypto.createHash("md5").update(body).digest("hex") + '"';
  const h = { "Content-Type": TYPES[path.extname(f)] || "application/octet-stream", "Cache-Control": "max-age=600", ETag: etag };
  if (req.headers["if-none-match"] === etag) { res.writeHead(304, h); return res.end(); }
  if (/gzip/.test(req.headers["accept-encoding"] || "") && /json|html|javascript|text/.test(h["Content-Type"])) {
    res.writeHead(200, { ...h, "Content-Encoding": "gzip" }); return res.end(zlib.gzipSync(body, { level: 6 }));
  }
  res.writeHead(200, h); res.end(body);
});
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const URL0 = `http://127.0.0.1:${server.address().port}/`;

// ---------- the browser (CDP over WebSocket) ----------
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "perf-"));
const port = 9300 + Math.floor(Math.random() * 400);
const br = spawn(BROWSER, ["--headless=new", `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, "--no-first-run",
  "--no-default-browser-check", "--disable-extensions", "--enable-precise-memory-info", "about:blank"], { stdio: "ignore" });
let wsUrl;
for (let i = 0; i < 60 && !wsUrl; i++) { try { wsUrl = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find((t) => t.type === "page")?.webSocketDebuggerUrl; } catch {} if (!wsUrl) await sleep(500); }
const ws = new WebSocket(wsUrl); await new Promise((r) => ws.addEventListener("open", r));
let id = 1, bytes = 0, requests = 0; const pend = new Map(), errs = [];
ws.addEventListener("message", (ev) => {
  const m = JSON.parse(ev.data);
  if (m.id && pend.has(m.id)) { pend.get(m.id)(m); pend.delete(m.id); }
  if (m.method === "Network.loadingFinished") { bytes += m.params.encodedDataLength; requests++; }
  if (m.method === "Runtime.exceptionThrown") errs.push(String(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text).slice(0, 200));
});
const send = (method, params = {}) => new Promise((r) => { const i = id++; pend.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const js = async (e) => (await send("Runtime.evaluate", { expression: e, returnByValue: true, awaitPromise: true })).result?.result?.value;
const waitFor = async (e, ms = 60000, step = 25) => { const t = Date.now(); while (Date.now() - t < ms) { if (await js(e)) return Date.now() - t; await sleep(step); } throw new Error("timeout: " + e); };
await send("Runtime.enable"); await send("Page.enable"); await send("Network.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
await send("Network.emulateNetworkConditions", { offline: false, latency: 60, downloadThroughput: 9e6 / 8, uploadThroughput: 1.5e6 / 8 });
await send("Emulation.setCPUThrottlingRate", { rate: 4 });

async function open() { bytes = 0; requests = 0; await send("Page.navigate", { url: URL0 + "?qa=1" }); await waitFor("document.readyState === 'complete' && !!document.getElementById('datapill') && !/טוען/.test(document.getElementById('datapill').textContent)"); }
async function pick(city, street) {
  await js(`(() => { const c = document.getElementById("city"); c.focus(); c.value = ${JSON.stringify(city)}; c.dispatchEvent(new Event("input")); return 1; })()`);
  await waitFor(`!!document.querySelector("#city-list .ac-item")`);
  await js(`(() => { const b = [...document.querySelectorAll("#city-list .ac-item")].find((x) => x.textContent === ${JSON.stringify(city)}) || document.querySelector("#city-list .ac-item"); b.click(); return 1; })()`);
  if (street) {
    await waitFor(`!document.getElementById("street").disabled`);
    await sleep(300);
    await js(`(() => { const s = document.getElementById("street"); s.focus(); s.value = ${JSON.stringify(street)}; s.dispatchEvent(new Event("input")); return 1; })()`);
    await waitFor(`!!document.querySelector("#street-list .ac-item")`, 20000);
    await js(`document.querySelector("#street-list .ac-item").click(); 1`);
  }
}
// click search -> results; the picker (if shown) is accepted at once and its open time is excluded
async function searchTimed(list, radius) {
  if (radius) await js(`document.getElementById("rad").value = "${radius}"; document.getElementById("rad").dispatchEvent(new Event("change")); 1`);
  await js(`window.__qa = null; window.__ph = null; document.getElementById("q").value = ${JSON.stringify(list)}; 1`);
  const t0 = Date.now(); let pickerAt = null, pickerMs = 0;
  await js(`document.getElementById("go").click(); 1`);
  for (;;) {
    if (Date.now() - t0 > 120000) throw new Error("search timeout");
    if (await js("!!window.__qa")) break;
    if (await js("!!(document.getElementById('picker') && document.getElementById('picker').open)")) {
      pickerAt = Date.now() - t0; const tp = Date.now();
      await js("document.getElementById('pk-all') && document.getElementById('pk-all').click(); document.getElementById('pk-ok') && document.getElementById('pk-ok').click(); 1");
      pickerMs += Date.now() - tp; continue;
    }
    await sleep(10);
  }
  const total = Date.now() - t0;
  const phases = await js("window.__ph ? JSON.stringify(window.__ph) : null");
  return { total, toPicker: pickerAt, afterPicker: pickerAt != null ? total - pickerAt - pickerMs : null, results: total - pickerMs, phases: phases ? JSON.parse(phases) : null };
}
async function profiled(fn) {
  await send("Profiler.enable"); await send("Profiler.setSamplingInterval", { interval: 1000 }); await send("Profiler.start");
  const r = await fn();
  const p = (await send("Profiler.stop")).result?.profile;
  if (p) {
    const self = new Map(), byId = new Map(p.nodes.map((n) => [n.id, n])), dt = p.timeDeltas || [];
    (p.samples || []).forEach((id, i) => { const n = byId.get(id), f = n.callFrame;
      const k = `${f.functionName || "(anon)"}:${f.lineNumber + 1}${/app\.js/.test(f.url) ? "" : " " + (f.url.split("/").pop() || f.functionName)}`;
      self.set(k, (self.get(k) || 0) + (dt[i] || 0) / 1000); });
    r.top = [...self].sort((a, b) => b[1] - a[1]).slice(0, 15).map(([k, ms]) => `${k}=${Math.round(ms)}`);
  }
  return r;
}
const heap = () => js("performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1e6) : null");
function dataSize(dir) {
  let raw = 0, gz = 0;
  const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).forEach((e) => {
    const p = path.join(d, e.name); if (e.isDirectory()) { if (!/^data\.(build|old)$/.test(e.name)) walk(p); return; }
    const b = fs.readFileSync(p); raw += b.length; gz += zlib.gzipSync(b, { level: 6 }).length; });
  walk(path.join(dir, fs.existsSync(path.join(dir, "d")) ? "d" : "data"));
  return { raw_mb: +(raw / 1e6).toFixed(1), gzip_mb: +(gz / 1e6).toFixed(1) };
}

const R = { profile: "Fast 4G (60 ms, 9/1.5 Mbps) + 4x CPU, 390x844 mobile", browser: path.basename(BROWSER), site: dataSize(SITE) };
try {
  // P1: fresh visit; the user picks the place, types the list (~4 s), clicks
  await open(); const kbPage = bytes;
  await pick("ירושלים", "יפו");
  await sleep(4000);
  const p1 = await searchTimed(LIST4, 5);
  R.p1 = { click_to_results_ms: p1.results, page_load_kb: Math.round(kbPage / 1024), total_downloaded_kb: Math.round(bytes / 1024), requests };
  // P1 worst case: click at once after picking the street (no time to load in the background)
  await send("Network.clearBrowserCache"); await open(); await pick("ירושלים", "יפו");
  const p1b = await searchTimed(LIST4, 5);
  R.p1.click_immediately_ms = p1b.results;
  if (ONLY !== "p1") {
    // P2: repeat visit (cache kept); with --site2 the site was updated in between
    if (SITE2) { root = path.resolve(SITE2); R.site2 = dataSize(root); }
    await open(); const b0 = bytes; await pick("ירושלים", "יפו"); await sleep(4000); await searchTimed(LIST4, 5);
    R.p2 = { repeat_visit_kb: Math.round(bytes / 1024), page_load_kb: Math.round(b0 / 1024), fresh_visit_kb: R.p1.total_downloaded_kb };
    root = SITE;
    // P3: 147 items
    if (LIST147) {
      await open(); await pick("ירושלים", "יפו"); await sleep(4000);
      const q0 = requests, b3 = bytes;
      const p3 = await profiled(() => searchTimed(LIST147, 5));
      const p3req = requests - q0, p3kb = Math.round((bytes - b3) / 1024);
      const tr = Date.now(); await js(`window.__qa = null; document.getElementById("rad").value = "2"; document.getElementById("rad").dispatchEvent(new Event("change")); 1`);
      await waitFor("!!window.__qa", 20000, 5); const radius = Date.now() - tr;
      R.p3 = { to_picker_ms: p3.toPicker, results_after_picker_ms: p3.afterPicker, radius_change_ms: radius, total_ms: p3.results, requests: p3req, downloaded_kb: p3kb, phases: p3.phases, top: p3.top };
    }
    // P4: Tel Aviv, 20 km
    await open(); await pick("תל אביב - יפו", "דיזנגוף"); await sleep(4000);
    const p4 = await profiled(() => searchTimed(LIST4, 20));
    await send("HeapProfiler.collectGarbage").catch(() => {});
    R.p4 = { results_ms: p4.results, phases: p4.phases, top: p4.top, requests, heap_mb: await heap(), downloaded_kb: Math.round(bytes / 1024),
             capped: await js("(document.getElementById('out').innerText.match(/מוצגים \\d+ הסניפים הקרובים מתוך \\d+/) || [''])[0]") };
  }
  R.errors = errs;
} catch (e) { console.error("FAILED:", e.message, "page errors:", JSON.stringify(errs), "done so far:", JSON.stringify(R),
    "street box:", await js(`JSON.stringify({ v: document.getElementById("street").value, dis: document.getElementById("street").disabled, city: document.getElementById("city").value, items: document.querySelectorAll("#street-list .ac-item").length })`)); process.exitCode = 2; throw e;
} finally {
  br.kill(); server.close();
  await new Promise((r) => { br.once("exit", r); setTimeout(r, 5000); });  // the profile is locked until the browser exits
  for (let i = 0; i < 5; i++) { try { fs.rmSync(profile, { recursive: true, force: true }); break; } catch { await sleep(1000); } }
}
console.log(JSON.stringify(R, null, 1));
console.error(`top self-time P3 ${JSON.stringify(R.p3?.top)} · P4 ${JSON.stringify(R.p4?.top)}`);
console.error(`phases (ms) P3 ${JSON.stringify(R.p3?.phases)} to-picker ${R.p3?.to_picker_ms} requests ${R.p3?.requests} kb ${R.p3?.downloaded_kb} · P4 ${JSON.stringify(R.p4?.phases)} total ${R.p4?.results_ms} requests ${R.p4?.requests}`);
if (OUT) fs.writeFileSync(OUT, JSON.stringify(R, null, 1));
if (BASE && fs.existsSync(BASE)) {
  const b = JSON.parse(fs.readFileSync(BASE, "utf8")), bad = [];
  if (R.p1.click_to_results_ms > b.p1.click_to_results_ms * 1.2) bad.push(`P1 ${R.p1.click_to_results_ms} ms > baseline ${b.p1.click_to_results_ms} +20%`);
  if (R.site.gzip_mb > b.site.gzip_mb * 1.2) bad.push(`site data ${R.site.gzip_mb} MB gz > baseline ${b.site.gzip_mb} +20%`);
  if (bad.length) { console.error("PERFORMANCE REGRESSION: " + bad.join("; ")); process.exit(1); }
  console.log("performance check: OK vs baseline");
}
process.exit(0);
