"""Daily family page: run the app's own search pipeline for the configured lists (no Claude: only
products already decided on the PC are compared) and write a static page + Excel files to site/.

    python family/daily_page.py                 # uses family/config.json (local, not committed)

The address is used for the search only; it never appears on the page.
"""
import html
import re
import json
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["SUPERMARKET_OFFLINE"] = "1"
os.environ.setdefault("IL_SUPERMARKET_PLUGIN_DIR", str(ROOT / "vendor" / "il-supermarket-compare"))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
sys.path.insert(0, str(ROOT))
import app  # noqa: E402  the same pipeline as the local app
sys.path.insert(0, str(ROOT / "family"))
import display_name  # noqa: E402  readable product names (display only)

SITE = ROOT / "site"
DATA = ROOT / "family" / "data"  # product decisions made on the PC (search patterns, reference products)


QUIET = bool(os.environ.get("GITHUB_ACTIONS"))  # a public CI log: no basket names, totals or other personal output


def data_stamp():
    """"עודכן" on the page: when the price data was built (health.json "generated"), in Israel time - not when this
    page was rendered, and never the runner's UTC clock. Falls back to now (Israel time)."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Asia/Jerusalem")
    except Exception:  # noqa: BLE001 - no time-zone data: Israel standard time
        from datetime import timedelta, timezone
        tz = timezone(timedelta(hours=2))
    try:
        g = datetime.fromisoformat(json.loads((SITE / "data" / "health.json").read_text(encoding="utf-8"))["generated"])
        g = g if g.tzinfo else g.astimezone()   # an older health.json without the offset: the machine's own clock
    except (OSError, ValueError, KeyError, TypeError):
        g = datetime.now().astimezone()
    return g.astimezone(tz).strftime("%d.%m.%Y %H:%M")


def load_config():
    return json.loads((ROOT / "family" / "config.json").read_text(encoding="utf-8"))


def seed_decisions():
    """Copy the PC's product decisions into the app's work folder (the cloud run starts empty)."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return  # on the PC the app's own decisions are the newest
    app.WORK_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("queries_cache.json", "ref_products.json"):
        src = DATA / name
        if src.exists():
            (app.WORK_DIR / name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")


def plan_items(items):
    out = []
    for it in items:
        if "unit" in it:  # list-builder rows: same cleaning as the app
            out += app.clean_items([it])
        else:  # free-text style: name + quantity string exactly as searched on the PC
            out.append({"name": str(it["name"]).strip(), "quantity": (str(it.get("quantity") or "").strip() or None)})
    return out


def run_list(entry):
    plan = {"address": entry["address"], "items": plan_items(entry["items"]), "speed": "fast",
            "location": {"mode": "radius", "radius_km": float(entry.get("radius_km", 4)), "auto_expand": True}}
    job_id = str(uuid.uuid4())
    app.JOBS[job_id] = {"id": job_id, "status": "running", "created_at": app.time.time(), "plan": plan,
                        "last_activity_at": app.time.time()}
    env = os.environ.copy()
    extra = app.refresh_extra_store_lists(job_id, env)
    result, _ = app.fast_search(job_id, plan, env, extra)
    result = app.tidy_result(result)
    job = {"id": job_id, "plan": plan, "result": result, "price_freshness": app.price_freshness(result),
           "computed_at": datetime.now().isoformat(timespec="minutes")}
    return job


def money(v):
    return f"₪{v:,.2f}" if isinstance(v, (int, float)) else "—"


def km(v):
    return f'{v:.1f} ק"מ' if isinstance(v, (int, float)) else "משלוח"


PAGE_CSS = r'''
:root{--fs-xs:.8125rem;--fs-s:.875rem;--fs-m:1rem;--fs-l:1.125rem;--fs-xl:1.375rem;--fs-2xl:1.75rem;
  --s1:4px;--s2:8px;--s3:12px;--s4:16px;--s5:24px;--s6:32px;--tap:44px;--bar:72px;
  --bg:#f5f6f2;--card:#ffffff;--card2:#f3f5f1;--line:#dfe4dd;--text:#18201d;--muted:#55605b;
  --accent:#0d7a5c;--accent-ink:#ffffff;--accent-soft:#e3f2ec;--warn:#9a5200;--warn-soft:#fff4e2;--good:#0d7a5c;
  --price:#0b5e47;--focus:#1557b8;--shadow:0 1px 2px rgb(16 24 20/.05),0 6px 20px rgb(16 24 20/.06);--radius:18px}
@media (prefers-color-scheme:dark){:root{--bg:#0e1311;--card:#161d1a;--card2:#1d2622;--line:#2b3631;--text:#ebf1ee;--muted:#a6b3ad;
  --accent:#4cc9a0;--accent-ink:#06261b;--accent-soft:#183329;--warn:#f2b45a;--warn-soft:#2e2414;--good:#5fd6ad;
  --price:#7fe3c0;--focus:#8fbfff;--shadow:0 1px 2px rgb(0 0 0/.3),0 8px 24px rgb(0 0 0/.25)}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.55 system-ui,"Segoe UI",Arial,sans-serif}
main{max-width:760px;margin:0 auto;padding:var(--s4) var(--s4) calc(var(--bar) + var(--s6) + env(safe-area-inset-bottom))}
:focus-visible{outline:3px solid var(--focus);outline-offset:2px;border-radius:8px}
.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.skip{position:absolute;inset-inline-start:12px;top:-80px;min-height:var(--tap);display:inline-flex;align-items:center;background:var(--accent);color:var(--accent-ink);padding:8px 14px;border-radius:10px;z-index:50}
.skip:focus{top:12px}
header{display:flex;align-items:center;gap:14px;margin:4px 0 20px}
.logo{flex:none;width:52px;height:52px;border-radius:16px;display:grid;place-items:center;font-size:28px;background:var(--accent-soft)}
header h1{margin:0;font-size:clamp(1.45rem,4.5vw,1.9rem);font-weight:800;letter-spacing:-.01em;line-height:1.2}
header p{margin:2px 0 0;color:var(--muted);font-size:.92rem}
.notice{background:var(--warn-soft);border:1px solid color-mix(in srgb,var(--warn) 40%,transparent);color:var(--text);
  border-radius:14px;padding:12px 14px;margin:14px 0;font-size:.95rem}
.list{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:22px;margin:18px 0;box-shadow:var(--shadow)}
@media (max-width:560px){.list{padding:16px}}
.list-head{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
.list-head h2{margin:0;font-size:1.2rem;font-weight:700}
.pill{font-size:.8rem;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:3px 11px;background:var(--card2)}
@media (max-width:600px){#datapill{min-height:3.2em;display:inline-flex;align-items:center}}  /* two lines once loaded: room kept, nothing moves */
.step{display:flex;align-items:center;gap:10px;margin:22px 0 10px;font-weight:700;font-size:1.02rem}
.step .num{flex:none;width:28px;height:28px;border-radius:50%;display:grid;place-items:center;font-size:.9rem;background:var(--accent);color:var(--accent-ink)}
.hint{margin:8px 0 10px;color:var(--muted);font-size:.9rem}
.addr{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.addr label{font-size:.88rem;font-weight:600;color:var(--muted);display:grid;gap:6px}
input,select,textarea{font:inherit;font-size:16px;color:var(--text);background:var(--card);border:1.5px solid var(--line);border-radius:12px;width:100%}
input,select{min-height:48px;padding:10px 12px}
textarea{padding:12px 14px;resize:vertical;min-height:150px;line-height:1.6}
input:hover,select:hover,textarea:hover{border-color:color-mix(in srgb,var(--accent) 45%,var(--line))}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 25%,transparent)}
input:disabled{background:var(--card2);color:var(--muted);cursor:not-allowed}
::placeholder{color:var(--muted);opacity:1}
.ac{position:relative}
.ac-list{position:absolute;top:calc(100% + 4px);inset-inline:0;z-index:20;max-height:280px;overflow:auto;background:var(--card);
  border:1.5px solid var(--accent);border-radius:12px;box-shadow:var(--shadow);padding:4px}
.ac-item{display:block;width:100%;text-align:start;font:inherit;font-size:16px;font-weight:500;color:var(--text);background:none;border:0;border-radius:8px;
  min-height:44px;padding:10px 12px;cursor:pointer}
.ac-item:hover,.ac-item[aria-selected=true]{background:var(--accent-soft)}
.ac-none{padding:12px;color:var(--muted);font-size:.95rem}
.actions,.downloads{display:flex;flex-wrap:wrap;gap:10px;margin-top:16px}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:46px;padding:10px 18px;border-radius:12px;font:inherit;font-size:1rem;
  font-weight:600;text-decoration:none;color:var(--text);background:var(--card);border:1.5px solid var(--line);cursor:pointer;transition:background .15s,border-color .15s}
.btn:hover{border-color:var(--accent)}
.btn.primary{background:var(--accent);color:var(--accent-ink);border-color:var(--accent);flex:1 1 220px;font-size:1.05rem;font-weight:700}
.btn.primary:hover{filter:brightness(1.07)}
.btn:disabled{opacity:.65;cursor:progress}
.btn.small{min-height:var(--tap);padding:8px 14px;font-size:var(--fs-s)}
#out{margin-top:8px}
#out:empty{display:none}
.meta{color:var(--muted);font-size:.9rem;margin:18px 0 0}
.hero{margin:14px 0 6px;padding:20px;border-radius:16px;background:var(--accent-soft);border:1.5px solid color-mix(in srgb,var(--accent) 35%,transparent)}
.hero-tag{color:var(--accent);font-weight:700;font-size:.95rem}
.hero-store{font-size:1.4rem;font-weight:800;margin-top:2px;line-height:1.3}
.hero-where{color:var(--muted);font-size:.92rem;margin-top:2px}
.hero-total{font-size:clamp(2.2rem,8vw,2.8rem);font-weight:800;color:var(--price);margin:8px 0 6px;font-variant-numeric:tabular-nums;line-height:1.1}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{font-size:.85rem;border-radius:999px;padding:4px 12px;background:var(--card);border:1px solid var(--line)}
.chip.good{color:var(--good);border-color:color-mix(in srgb,var(--good) 45%,transparent);font-weight:600}
h3{font-size:1.02rem;margin:22px 0 10px;font-weight:700}
.ranking{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.row{display:grid;grid-template-columns:36px 1fr auto;align-items:center;gap:12px;padding:12px 14px;border-radius:14px;background:var(--card2);border:1px solid var(--line)}
.row.best{border:1.5px solid var(--accent);background:var(--accent-soft)}
.rank{font-size:1.2rem;text-align:center;color:var(--muted);font-weight:700;font-variant-numeric:tabular-nums}
.who{min-width:0} .who b{display:block;font-weight:650;overflow-wrap:anywhere}
.who small,.price small{display:block;color:var(--muted);font-size:.84rem}
.price{text-align:end;white-space:nowrap} .price b{font-size:1.1rem;font-variant-numeric:tabular-nums}
.price small.ok{color:var(--good)} .price small.partial{color:var(--warn)}
details.more{margin-top:14px;border-top:1px solid var(--line);padding-top:12px}
details.more summary{cursor:pointer;font-weight:700;list-style:none;min-height:var(--tap);display:flex;align-items:center;gap:8px}
details.more summary::-webkit-details-marker{display:none}
details.more summary::before{content:"";width:8px;height:8px;border-inline-start:2px solid var(--accent);border-bottom:2px solid var(--accent);transform:rotate(45deg);transition:transform .15s;margin-inline-end:4px}
details.more[open] summary::before{transform:rotate(-45deg)}
.products{list-style:none;margin:10px 0 0;padding:0;display:grid;gap:8px}
.prod{padding:12px 14px;border-radius:14px;background:var(--card2);border:1px solid var(--line)}
.pname{font-weight:700} .pline{display:flex;justify-content:space-between;gap:12px;font-size:.92rem;margin-top:4px}
.pline b{font-variant-numeric:tabular-nums;white-space:nowrap}
.pline i{font-style:normal;font-size:.75rem;color:var(--warn);border:1px solid color-mix(in srgb,var(--warn) 45%,transparent);border-radius:6px;padding:0 6px;margin-inline-start:4px}
.pline.cheap b{color:var(--good)}
details.all summary{cursor:pointer;color:var(--accent);font-size:.88rem;font-weight:600;margin-top:6px;min-height:var(--tap);display:flex;align-items:center}
.pcheap{color:var(--muted);font-size:.85rem;margin-top:2px} .muted{color:var(--muted)}
.refsel{display:block;font-size:.85rem;color:var(--muted);margin:6px 0}
.refsel select{min-height:var(--tap);padding:6px 10px;font-size:15px;margin-top:4px}
.notes{color:var(--muted);font-size:.9rem;padding-inline-start:18px}
.fine{color:var(--muted);font-size:.85rem;margin-top:14px}
.tabs{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0 4px}
.tab{text-decoration:none;color:var(--text);background:var(--card);border:1px solid var(--line);border-radius:999px;padding:8px 16px;font-size:.92rem}
.section-title{font-size:1.15rem;margin:28px 4px 0}
footer{color:var(--muted);font-size:.85rem;margin:26px 4px;text-align:center;line-height:1.6}
footer a{color:var(--accent)}
#map{height:300px;border-radius:14px;border:1px solid var(--line);margin:14px 0 4px;z-index:0}
@media (max-width:560px){#map{height:240px}}
.pin{display:grid;place-items:center;width:28px;height:28px;border-radius:50% 50% 50% 0;transform:rotate(-45deg);background:#4b5563;
  border:2px solid #fff;box-shadow:0 1px 4px rgb(0 0 0/.35)}
.pin span{transform:rotate(45deg);color:#fff;font:700 12px/1 system-ui,sans-serif}
.pin.best{background:#0d7a5c;width:34px;height:34px} .pin.approx{opacity:.6;border-style:dashed}
.home-pin{font-size:28px;line-height:1;color:#c2410c;filter:drop-shadow(0 1px 2px rgb(0 0 0/.4))} .home-pin .ic{stroke-width:2.6;fill:#fff}
.leaflet-popup-content{font:14px/1.45 system-ui,sans-serif;direction:rtl;text-align:right}
.tradeoff{background:var(--card);border:1px dashed var(--accent);border-radius:12px;padding:10px 12px;margin-top:10px;font-size:.9rem}
.row{cursor:pointer}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:12px;margin:14px 0 6px}
.card{background:var(--card2);border:1px solid var(--line);border-radius:16px;padding:16px;cursor:pointer}
.card.best{background:var(--accent-soft);border:1.5px solid var(--accent);grid-column:1/-1}
.card-top{min-height:24px} .card-rank{font-size:1.3rem}
.card-name{font-size:1.15rem;font-weight:800;line-height:1.3} .card.best .card-name{font-size:1.4rem}
.card-where{color:var(--muted);font-size:.88rem;margin-top:2px}
.card-total{font-size:1.9rem;font-weight:800;color:var(--price);margin:8px 0 0;font-variant-numeric:tabular-nums;line-height:1.15}
.card.best .card-total{font-size:clamp(2.1rem,7vw,2.6rem)}
.card-sub{color:var(--muted);font-size:.85rem;margin-bottom:8px}
.chip.ok{color:var(--good)} .chip.warnc{color:var(--warn)}
.savings{margin-top:16px} .gaps{list-style:none;margin:0;padding:0;display:grid;gap:6px}
.gaps li{display:grid;grid-template-columns:1fr auto;gap:2px 12px;padding:10px 12px;border-radius:12px;background:var(--card2);border:1px solid var(--line)}
.gaps .g-name{font-weight:650} .gaps .g-gap{font-weight:700;white-space:nowrap} .gaps li.plus .g-gap{color:var(--good)} .gaps li.minus .g-gap{color:var(--warn)}
.gaps small{grid-column:1/-1;color:var(--muted);font-size:.82rem}
.it-tools{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px} .it-tools input{flex:2 1 200px} .it-tools select{flex:1 1 160px}
details.it summary{display:grid;grid-template-columns:1fr auto;gap:2px 10px;cursor:pointer;list-style:none;align-items:baseline}
details.it summary::-webkit-details-marker{display:none}
.it-name{font-weight:650} .it-mine{font-weight:700;font-variant-numeric:tabular-nums} .it-meta{grid-column:1/-1;color:var(--muted);font-size:.8rem}
details.it[open] summary{margin-bottom:6px} .it-body:empty{display:none}
.pk-count{margin:0;color:var(--muted);font-size:.9rem} .pk-auto summary{cursor:pointer;font-weight:600;padding:6px 0;min-height:var(--tap);display:flex;align-items:center}
.pk-auto .pk-item{margin-top:8px} .pk-item legend small{color:var(--warn);font-weight:600}
.cards.pair .card.best{grid-column:auto} .hero-tag.muted{color:var(--muted)}
@media (min-width:640px){.cards.pair{grid-template-columns:1fr 1fr}}
.geo-row{display:flex;gap:10px;align-items:center;flex-wrap:wrap} .geo-row .fine{margin:0}
#geo[aria-pressed=true]{border-color:var(--accent);background:var(--accent-soft)}
fieldset.mode{border:0;padding:0;margin:0;display:flex;gap:8px;flex-wrap:wrap;min-width:0}
fieldset.mode legend{font-size:.88rem;font-weight:600;color:var(--muted);padding:0;margin-bottom:6px}
.addr label.seg{flex:1 1 150px;display:flex;align-items:center;gap:8px;min-height:48px;padding:8px 12px;border:1.5px solid var(--line);border-radius:12px;background:var(--card);cursor:pointer;color:var(--text);font-size:1rem;font-weight:500}
.addr label.seg:has(input:checked){border-color:var(--accent);background:var(--accent-soft);font-weight:700}
.seg input{width:20px;height:20px;min-height:0;margin:0;accent-color:var(--accent)}
.nav{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
a.navb{display:inline-flex;align-items:center;min-height:44px;padding:6px 14px;border-radius:999px;border:1.5px solid var(--accent);color:var(--accent);font-weight:600;text-decoration:none;font-size:.9rem;background:var(--card)}
a.navb:hover{background:var(--accent-soft)}
.leaflet-popup-content .nav{gap:6px;margin-top:6px} .leaflet-popup-content a.navb{min-height:var(--tap);padding:2px 10px;font-size:.82rem;background:#fff;color:#0b6b50;border-color:#0b6b50}
details.all>summary{min-height:44px;display:flex;align-items:center;cursor:pointer}
.addr label.conv{display:flex;flex-direction:row;align-items:center;gap:10px;min-height:44px;color:var(--text);font-weight:500;font-size:.95rem}
.addr label.conv input{width:22px;height:22px;min-height:0;margin:0;accent-color:var(--accent)}
.oddp{color:var(--warn);font-weight:700;font-size:.85em}
.notice.bad{background:color-mix(in srgb,#d93025 14%,var(--card));border-color:color-mix(in srgb,#d93025 55%,transparent)}
.htable{display:grid;gap:4px;font-size:.85rem} .htable>div{display:grid;grid-template-columns:1.2fr 1fr 1fr .8fr 1.2fr;gap:6px;padding:6px 8px;border-radius:8px;background:var(--card2)}
.htable>div.stale{color:var(--warn)} @media (max-width:560px){.htable>div{grid-template-columns:1fr 1fr}}
small.miss,.pmiss{display:block;color:var(--warn);font-size:.82rem} .pmiss{margin-top:4px}
small.code{display:block;color:var(--muted);font-size:.75rem;font-variant-numeric:tabular-nums}
dialog#picker[open]{display:flex;flex-direction:column}
dialog#picker{width:min(640px,calc(100vw - 24px));max-height:calc(100dvh - 24px);border:1px solid var(--line);border-radius:18px;padding:18px;
  background:var(--card);color:var(--text);box-shadow:var(--shadow)}
dialog#picker::backdrop{background:rgb(0 0 0/.45)}
dialog#picker h2{margin:0 0 6px;font-size:1.2rem}
.pk-body{flex:1 1 auto;min-height:0;overflow:auto;display:grid;align-content:start;gap:12px;margin:10px 0}
dialog#picker .actions{margin-top:10px;flex:none}
.pk-item{border:1px solid var(--line);border-radius:14px;padding:8px 12px;margin:0}
.pk-item legend{font-weight:700;padding:0 6px}
.pk-opt{display:flex;gap:10px;align-items:flex-start;padding:10px 4px;min-height:var(--tap);border-bottom:1px solid var(--line);cursor:pointer}
.pk-opt:last-child{border-bottom:0} .pk-opt input{margin:2px 0 0;width:24px;height:24px;flex:none;min-height:0;accent-color:var(--accent);cursor:pointer}
.pk-opt input:focus-visible{outline:3px solid var(--focus);outline-offset:3px} .pk-opt:has(input:checked){background:var(--accent-soft, rgba(13,122,92,.08));border-radius:10px}
.pk-opt b{display:block;font-weight:600} .pk-opt small{display:block;color:var(--muted);font-size:.82rem}
.pk-opt i{font-style:normal;color:var(--warn)} .pk-save{display:flex;gap:8px;align-items:center;font-size:.9rem;min-height:var(--tap)}
.pk-save input{width:18px;height:18px;min-height:0}
details.how ul{margin:10px 0 0;padding-inline-start:20px;color:var(--text);font-size:.92rem;line-height:1.7}
details.how summary{cursor:pointer;font-weight:700;min-height:var(--tap);display:flex;align-items:center;gap:var(--s2)}
a.web{color:var(--accent);font-weight:600;text-decoration:none;white-space:nowrap;margin-inline-start:6px;display:inline-block;padding:2px 0}
a.web:hover{text-decoration:underline}
@media (max-width:560px){.addr{grid-template-columns:1fr 1fr}.addr .wide{grid-column:1/-1}
  .row{grid-template-columns:28px 1fr auto;gap:8px;padding:12px;align-items:start}
  .price{max-width:6.5rem} .price small{white-space:normal;line-height:1.35}}
/* ---- app shell (site-v2 UI) ---- */
.ic{width:1.25em;height:1.25em;flex:none;vertical-align:-.25em;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.topbar{position:sticky;top:0;z-index:30;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(8px);
  border-bottom:1px solid var(--line);padding-top:env(safe-area-inset-top)}
.topbar .bar{max-width:760px;margin:0 auto;display:flex;align-items:center;justify-content:space-between;gap:var(--s3);padding:var(--s2) var(--s4);min-height:56px}
.brand{display:flex;align-items:center;gap:var(--s2);min-width:0;flex:1 1 auto}
.brand .logo{width:36px;height:36px;border-radius:10px;font-size:0;background:var(--accent);color:var(--accent-ink);display:grid;place-items:center}
.brand .logo .ic{width:22px;height:22px}
.brand h1{margin:0;font-size:clamp(.95rem,4.2vw,var(--fs-l));font-weight:800;line-height:1.2;min-width:0;overflow-wrap:anywhere}
.locchip{display:inline-flex;align-items:center;gap:6px;min-height:var(--tap);max-width:52%;min-width:0;flex:0 1 auto;padding:6px 14px;border-radius:999px;
  border:1.5px solid var(--line);background:var(--card);color:var(--text);font:inherit;font-size:var(--fs-s);font-weight:600;cursor:pointer}
.locchip span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.locchip[aria-expanded=true]{border-color:var(--accent);background:var(--accent-soft)}
.intro{color:var(--muted);font-size:var(--fs-s);margin:var(--s2) 4px 0}
.panel{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:var(--s5);margin:var(--s4) 0;box-shadow:var(--shadow)}
@media (max-width:560px){.panel{padding:var(--s4)}}
.panel h2{margin:0 0 var(--s3);font-size:var(--fs-l);font-weight:700;display:flex;align-items:center;gap:var(--s2)}
.panel[hidden]{display:none}
#search textarea{min-height:190px;font-size:var(--fs-l)}
.segmented{border:0;margin:var(--s4) 0 0;padding:4px;display:grid;grid-template-columns:repeat(3,1fr);gap:4px;background:var(--card2);
  border-radius:14px;border:1px solid var(--line);min-width:0}
.segmented legend{font-size:var(--fs-s);font-weight:600;color:var(--muted);padding:0 4px}
.segmented label{display:flex;align-items:center;justify-content:center;gap:6px;min-height:var(--tap);padding:6px 8px;border-radius:10px;
  cursor:pointer;font-size:var(--fs-s);font-weight:600;color:var(--text);text-align:center;line-height:1.25}
.segmented input{position:absolute;opacity:0;width:1px;height:1px;margin:0;min-height:0}
.segmented label:has(input:checked){background:var(--card);color:var(--accent);box-shadow:0 1px 3px rgb(0 0 0/.12);border:1.5px solid var(--accent)}
.segmented label:has(input:focus-visible){outline:3px solid var(--focus);outline-offset:1px}
.actionbar{position:fixed;inset-inline:0;bottom:0;z-index:40;background:color-mix(in srgb,var(--card) 94%,transparent);backdrop-filter:blur(8px);
  border-top:1px solid var(--line);padding:var(--s3) var(--s4) calc(var(--s3) + env(safe-area-inset-bottom))}
.actionbar .in{max-width:760px;margin:0 auto;display:flex;gap:var(--s3)}
.actionbar .btn{min-height:52px;margin:0}
.actionbar .btn.primary{flex:1 1 auto;font-size:var(--fs-l)}
#map .leaflet-bar a,#map.leaflet-touch .leaflet-bar a{width:44px;height:44px;line-height:44px;font-size:22px}  /* beats leaflet.css (loaded later) */
.mapbtn{display:inline-flex;align-items:center;gap:4px;min-height:var(--tap);padding:4px 12px;margin-top:var(--s2);border-radius:999px;font:inherit;
  font-size:var(--fs-s);font-weight:600;color:var(--accent);background:var(--card);border:1.5px solid var(--accent);cursor:pointer}
.row .mapbtn{margin-top:4px}
.card,.row,.panel,details.more{transition:box-shadow .15s,border-color .15s,background .15s}
details.more>*:not(summary){animation:open .18s ease-out}
@keyframes open{from{opacity:0;transform:translateY(-4px)}to{opacity:1;transform:none}}
.offline{background:var(--accent-soft);border:1px solid var(--accent);border-radius:14px;padding:12px 14px;margin:14px 0;font-size:.95rem}
.rank .medal{display:inline-grid;place-items:center;width:30px;height:30px;border-radius:50%;background:var(--accent);color:var(--accent-ink);font-size:var(--fs-s)}
.hero-tag{display:inline-flex;align-items:center;gap:6px}
@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important;scroll-behavior:auto!important}}
'''

ICON_SPRITE = '<svg xmlns="http://www.w3.org/2000/svg" style="display:none" aria-hidden="true"><symbol id="i-cart" viewBox="0 0 24 24"><path d="M3 4h2l2.4 11.2a1 1 0 0 0 1 .8h8.9a1 1 0 0 0 1-.8L20 8H6.2"/><circle cx="9" cy="20" r="1.4"/><circle cx="17" cy="20" r="1.4"/></symbol><symbol id="i-pin" viewBox="0 0 24 24"><path d="M12 21s-7-6.2-7-11.5A7 7 0 0 1 19 9.5C19 14.8 12 21 12 21z"/><circle cx="12" cy="9.5" r="2.5"/></symbol><symbol id="i-list" viewBox="0 0 24 24"><path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1"/><circle cx="4.5" cy="12" r="1"/><circle cx="4.5" cy="18" r="1"/></symbol><symbol id="i-car" viewBox="0 0 24 24"><path d="M5 16V11l2-5h10l2 5v5"/><path d="M3 16h18v3H3z"/><circle cx="7.5" cy="13.5" r=".8"/><circle cx="16.5" cy="13.5" r=".8"/></symbol><symbol id="i-truck" viewBox="0 0 24 24"><path d="M2 6h11v10H2zM13 10h4l4 3v3h-8z"/><circle cx="6" cy="18" r="1.8"/><circle cx="17" cy="18" r="1.8"/></symbol><symbol id="i-scale" viewBox="0 0 24 24"><path d="M12 4v16M7 20h10M4 8h16M6 8l-3 6a3 3 0 0 0 6 0zM18 8l-3 6a3 3 0 0 0 6 0z"/></symbol><symbol id="i-trophy" viewBox="0 0 24 24"><path d="M8 4h8v5a4 4 0 0 1-8 0zM8 6H5a3 3 0 0 0 3 4M16 6h3a3 3 0 0 1-3 4M12 13v4M8 20h8"/></symbol><symbol id="i-coins" viewBox="0 0 24 24"><ellipse cx="9" cy="7" rx="6" ry="3"/><path d="M3 7v5c0 1.7 2.7 3 6 3s6-1.3 6-3V7"/><path d="M9 15v2c0 1.7 2.7 3 6 3s6-1.3 6-3v-5c0-1.6-2.4-2.9-5.5-3"/></symbol><symbol id="i-store" viewBox="0 0 24 24"><path d="M4 9l1.5-5h13L20 9M4 9h16v2a3 3 0 0 1-5.3 2 3 3 0 0 1-5.4 0A3 3 0 0 1 4 11zM5 13v7h14v-7M10 20v-4h4v4"/></symbol><symbol id="i-info" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/></symbol><symbol id="i-map" viewBox="0 0 24 24"><path d="M9 4 3 6v14l6-2 6 2 6-2V4l-6 2zM9 4v14M15 6v14"/></symbol><symbol id="i-download" viewBox="0 0 24 24"><path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></symbol><symbol id="i-search" viewBox="0 0 24 24"><circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/></symbol><symbol id="i-tag" viewBox="0 0 24 24"><path d="M3 12V4h8l9 9-8 8z"/><circle cx="7.5" cy="8" r="1.2"/></symbol><symbol id="i-help" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6v.6M12 17.5v.5"/></symbol><symbol id="i-locate" viewBox="0 0 24 24"><circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2.5"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/></symbol></svg>'  # inline SVG icons (one sprite, no files, CSP-safe)


# product-name normalization: one copy (family/norm.js), also run by the site packer with Node
NORM_JS = (Path(__file__).resolve().parent / "norm.js").read_text(encoding="utf-8").replace("\r\n", "\n").split("// ---- page ----\n", 1)[1]
SEARCH_JS = r'''<script>
(() => {
  // Free search: pick a locality + street (closed lists), a radius and a shopping list. Runs in the
  // browser on the price files in data/ (refreshed from the home PC). No server, no AI.
  const $ = (id) => document.getElementById(id);
  const money = (v) => "₪" + v.toLocaleString("he-IL", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  // every chain / Kaggle / map value is untrusted text: it reaches HTML only through esc() (tested: ops/xss_check.mjs)
  const ic = (n) => `<svg class=ic aria-hidden=true focusable=false><use href="#i-${n}"/></svg>`;
  const esc = (s) => String(s ?? "").replace(/[&<>"'`]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;" }[c]));
  /*NORM_JS*/
  /*DISPLAY_JS*/
  // special versions: chosen only when asked for ("קולה" is the regular one, "קולה זירו" the zero)
  const VARIANT = /מוגז|סודה|זירו|zero|דיאט|diet|לייט|light|ללא סוכר|ללא תוספת סוכר|נטול|מופחת|\bmax\b|מקס(?![א-ת])/i;
  const OTHER = /אדמה|קינדר|הפתעה|שוקולד|בונבון|בון בון|חתול|כלב|לחיות|פנסי ?פיסט|פריסקיז|ויסקס|פדיגרי|בטעמ|ממרח|צ ?יפס|פופקו|פריכ|ספרינג|משקה|מגבונ|לילד|לתינוק|תינוק|במלח|בחומצ|כבוש|חמוצ|שימור|קפוא|מיובש|מוחמצ|שבבי|מטוגנ|במילוי|ממולא|רביעי|שישי|שלישי|מארז|זוג(?![א-ת])/;
  const UNITW = /^(גרמ|גר|ג|ליטר|ל|מל|מ"ל|יח|יחידות|קג|קילו|גרמים)$/;
  const SIZE = /(\d+(?:\.\d+)?)\s*(ק"?ג|קג|קילו|גרמ|גר|ג|ליטר|ל|מ"?ל|מל|יח)(?![א-ת])/;
  const km = (a, b) => { const r = Math.PI / 180, dl = (b[0] - a[0]) * r, dn = (b[1] - a[1]) * r;
    const h = Math.sin(dl / 2) ** 2 + Math.cos(a[0] * r) * Math.cos(b[0] * r) * Math.sin(dn / 2) ** 2; return 12742 * Math.asin(Math.sqrt(h)); };
  const get = async (u) => { const r = await fetch(u, { cache: "no-cache" }); if (!r.ok) throw new Error(u + " " + r.status); return r.json(); };

  // chains' own websites (checked by hand: answers, and is the chain's own domain). Missing = no working site found.
  const SITES = { shufersal: "https://www.shufersal.co.il/", RamiLevi: "https://www.rami-levy.co.il/", carrefour: "https://www.carrefour.co.il/",
    TivTaam: "https://www.tivtaam.co.il/", victory: "https://www.victory.co.il/", yellow: "https://www.yellow.co.il/",
    freshmarket: "https://www.freshmarket.co.il/", supersapir: "https://www.supersapir.co.il/", superyuda: "https://www.yuda.co.il/",
    osherad: "https://osherad.co.il/", hazihinam: "https://shop.hazi-hinam.co.il/", Stop_Market: "https://www.stopmarket.co.il/",
    yohananof: "https://yochananof.co.il/", Keshet: "https://www.keshet-teamim.co.il/" };
  const site = (st) => { const u = SITES[String(st.ref || "").split(":")[0]];
    return u ? ` <a class=web href="${u}" target=_blank rel="noopener noreferrer" aria-label="האתר של ${esc(st.name)} (נפתח בלשונית חדשה)">אתר הרשת ↗</a>` : ""; };
  // ---------- how you shop: drive to a store (distance, drive time, navigation) or delivery (an assumed fee) ----------
  // every constant here is said on the page ("איך ההשוואה עובדת"); distance only filters, it never changes the ranking
  // delivery: one place to change the fee (per chain later) and the chains that deliver (the price files don't say)
  const DELIVERY = {
    fee: 30,       // assumed fee (₪), shown as "משוער"
    perChain: {},  // a chain's own fee when known, e.g. { shufersal: 29.9 }
    // chains with an online shop and home delivery - MAINTAINED BY HAND (the price files don't say). Osher Ad: no.
    chains: ["shufersal", "RamiLevi", "carrefour", "victory", "TivTaam", "hazihinam", "yohananof", "Keshet",
      "mahsaniashuk", "shukhair", "kingstore", "supersapir"],
  };
  const MAX_BRANCHES = 150;   // a big distance in a dense area: only the nearest branches are loaded (light on phones)
  const STALE_DAYS = 3;       // a chain whose newest prices are this much older than the newest chain: not recommended
  const feeOf = (st) => DELIVERY.perChain[String(st.ref || "").split(":")[0]] ?? DELIVERY.fee;
  const ROAD_FACTOR = 1.4, AVG_KMH = 30;   // drive time estimate: straight line × 1.4 at 30 km/h
  const mode = () => (document.querySelector("input[name=mode]:checked") || {}).value || "both";
  const minsHe = (n) => (n === 1 ? "דקה אחת" : `${n} דקות`);
  const driveMin = (k) => Math.max(1, Math.round((k * ROAD_FACTOR / AVG_KMH) * 60));
  const nav = (st) => {
    if (st.kind === "delivery") return "";
    const la = Number(st.la), lo = Number(st.lo);  // coordinates come from data: numbers only into the link
    const ll = !st.approx && st.la != null && Number.isFinite(la) && Number.isFinite(lo) ? `${la},${lo}` : null, q = encodeURIComponent(st.addr || st.name || "");
    const lab = (app) => `aria-label="ניווט אל ${esc(st.name)} ב-${app} (נפתח בלשונית חדשה)"`;
    return `<span class=nav><a class=navb target=_blank rel="noopener noreferrer" ${lab("Waze")} href="https://waze.com/ul?${ll ? `ll=${ll}` : `q=${q}`}&navigate=yes">ניווט ב-Waze</a>`
      + `<a class=navb target=_blank rel="noopener noreferrer" ${lab("Google Maps")} href="https://www.google.com/maps/dir/?api=1&destination=${ll || q}">Google Maps</a></span>`;
  };
  try {
    const v = localStorage.getItem("rad"); if (v && [...$("rad").options].some((o) => o.value === v)) $("rad").value = v;
    const m = localStorage.getItem("shopmode"), r = m && document.querySelector(`input[name=mode][value="${m}"]`); if (r) r.checked = true;
  } catch {}
  let LAST = null, RAD_TOKEN = 0;  // the last results: shown again when the mode or the distance changes (no new search)
  document.querySelectorAll("input[name=mode]").forEach((x) => x.addEventListener("change", () => {
    try { localStorage.setItem("shopmode", mode()); } catch {}
    if (LAST) render(LAST.items, LAST.home);
  }));
  const showConv = () => $("conv").checked;
  try { $("conv").checked = localStorage.getItem("conv") === "1"; } catch {}
  $("conv").addEventListener("change", () => { try { localStorage.setItem("conv", showConv() ? "1" : "0"); } catch {} refreshStores(); });
  $("rad").addEventListener("change", () => { try { localStorage.setItem("rad", $("rad").value); } catch {} refreshStores(); });
  async function refreshStores() {
    if (!LAST || !DATA) return;
    const r = +$("rad").value, token = ++RAD_TOKEN;
    if (r <= DATA.radius && (!showConv() || DATA.conv)) { render(LAST.items, LAST.home); return; }  // already loaded: just filter
    $("out").insertAdjacentHTML("afterbegin", `<div class=notice role=status>טוען חנויות עד ${r} ק"מ…</div>`);
    try {
      await loadStores(LAST.home, r, DATA.town);
      if (token !== RAD_TOKEN) return;
      render(LAST.items.map((it) => ({ ...it, r: solve(it, it.r.ref ?? undefined) })), LAST.home);  // same products, more stores
    } catch (e) { if (token === RAD_TOKEN) showError(e); }
  }
  // the browser's own location: used for this search only, never saved or sent to us
  let GEO = null;
  const geoMsg = (t, on) => { $("geo-status").textContent = t; $("geo").setAttribute("aria-pressed", on ? "true" : "false"); };
  $("geo").addEventListener("click", () => {
    if (!navigator.geolocation) { geoMsg("הדפדפן לא תומך באיתור מיקום - בחרו יישוב ורחוב."); return; }
    geoMsg("מאתר מיקום…");
    navigator.geolocation.getCurrentPosition((pos) => {
      const xy = [pos.coords.latitude, pos.coords.longitude];
      if (!(xy[0] > 29.4 && xy[0] < 33.4 && xy[1] > 34.2 && xy[1] < 35.9)) { GEO = null; geoMsg("המיקום שהתקבל לא בישראל - בחרו יישוב ורחוב."); return; }
      GEO = { xy, acc: Math.round(pos.coords.accuracy || 0) };
      $("city").value = ""; $("street").value = ""; $("street").disabled = true;
      geoMsg(`✔ משתמשים במיקום הנוכחי שלך${GEO.acc ? ` (דיוק כ-${GEO.acc} מ')` : ""}. אפשר במקום זה לבחור יישוב.`, true);
    }, (err) => { GEO = null; geoMsg(err.code === 1 ? "לא ניתנה הרשאה למיקום - בחרו יישוב ורחוב." : "המיקום לא אותר - בחרו יישוב ורחוב."); },
    { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 });
  });
  $("city").addEventListener("input", () => { if (GEO) { GEO = null; geoMsg(""); } });

  // ---------- map (Leaflet + OpenStreetMap tiles, loaded on the first result) ----------
  let leaflet = null, MAP = null;
  function loadLeaflet() {
    if (leaflet) return leaflet;
    leaflet = new Promise((ok, fail) => {
      const css = document.createElement("link"); css.rel = "stylesheet";
      css.href = "lib/leaflet/leaflet.min.css"; document.head.appendChild(css);   // self-hosted (CSP: no third-party scripts)
      const js = document.createElement("script"); js.src = "lib/leaflet/leaflet.min.js";
      js.onload = () => ok(window.L); js.onerror = () => { leaflet = null; fail(new Error("map")); }; document.head.appendChild(js);
    });
    return leaflet;
  }
  async function drawMap(home, ranked, best) {
    const box = $("map"); if (!box) return;
    let L;
    try { L = await loadLeaflet(); } catch { box.remove(); return; }  // no map without the map library: the list still works
    if (MAP) { MAP.remove(); MAP = null; }
    if (!document.body.contains(box)) return;
    MAP = L.map(box, { scrollWheelZoom: false, attributionControl: true });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' }).addTo(MAP);
    const pts = [home.xy];
    L.marker(home.xy, { icon: L.divIcon({ className: "", html: `<div class=home-pin aria-hidden=true>${ic("pin")}</div>`, iconSize: [28, 28], iconAnchor: [14, 26] }),
      title: "הבית", keyboard: false }).addTo(MAP).bindPopup(`<b>הכתובת שלך</b><br>${esc(home.label)}`);
    const markers = new Map();
    ranked.forEach((a, i) => {
      if (a.st.kind === "delivery" || a.st.la == null) return;
      const cls = `pin${a === best ? " best" : ""}${a.st.approx ? " approx" : ""}`;
      const m = L.marker([a.st.la, a.st.lo], { title: a.st.name, riseOnHover: true, zIndexOffset: a === best ? 1000 : -i,
        icon: L.divIcon({ className: "", html: `<div class="${cls}"><span>${i + 1}</span></div>`, iconSize: [28, 28], iconAnchor: [4, 28] }) })
        .addTo(MAP).bindPopup(`<b>${i + 1}. ${esc(a.st.name)}</b><br>${money(a.total)} · ${a.found} מוצרים<br>${a.st.approx ? "≈ " : ""}${a.st.km.toFixed(1)} ק"מ${a.st.approx ? " (מיקום משוער)" : ""} ${mode() === "delivery" ? "" : `${a.st.approx ? "" : ` · ~${driveMin(a.st.km)} דק' נסיעה`}<br>${nav(a.st)}`}`);
      markers.set(a.si, m); pts.push([a.st.la, a.st.lo]);
    });
    MAP.fitBounds(pts, { padding: [28, 28], maxZoom: 15 });
    $("out").querySelectorAll("[data-si]").forEach((row) => row.addEventListener("click", (e) => {
      if (e.target.closest("a") || (row.tagName !== "BUTTON" && e.target.closest("button"))) return;
      const m = markers.get(+row.dataset.si); if (!m) return;
      box.scrollIntoView({ behavior: "smooth", block: "center" }); MAP.setView(m.getLatLng(), Math.max(MAP.getZoom(), 14)); m.openPopup();
    }));
  }
  let STALE = new Set(), HEALTH = null;
  let PLACES = [], STORES = null, PRODUCTS = null, WORDS = null, REFS = new Map(), STREETS = [];
  const fileCache = new Map();
  // ---------- the published data (d/, made by family/site_pack.py) ----------
  // manifest.json (the only file without a content hash) -> region tiles (branches) -> chain base price lists +
  // one small file per branch -> product shards. Hashed files never change, so the browser keeps them for good.
  let MAN = null;
  const getH = async (u, priority = "auto") => { const r = await fetch("d/" + u, { cache: "force-cache", priority }); if (!r.ok) throw new Error("d/" + u + " " + r.status); return r.json(); };
  // background loads: at most 4 at a time, so what the user is waiting for (the street list) is never stuck behind them
  let bgActive = 0; const bgQueue = [];
  const bgNext = () => { while (bgActive < 4 && bgQueue.length) { const [u, ok, fail] = bgQueue.shift(); bgActive++;
    getH(u).then(ok, fail).finally(() => { bgActive--; bgNext(); }); } };
  const getBg = (u) => new Promise((ok, fail) => { bgQueue.push([u, ok, fail]); bgNext(); });
  const tilesDone = new Map(), baseCache = new Map(), shardsDone = new Set(), REFKEY = new Map();
  const tileKeys = (xy, radius) => {  // the tiles a circle touches (+ delivery services)
    const t = MAN.tile, dLa = radius / 111, dLo = radius / (111 * Math.cos(xy[0] * Math.PI / 180)), out = ["dl"];
    for (let a = Math.floor((xy[0] - dLa) / t); a <= Math.floor((xy[0] + dLa) / t); a++)
      for (let b = Math.floor((xy[1] - dLo) / t); b <= Math.floor((xy[1] + dLo) / t); b++) out.push(`${a}_${b}`);
    return out.filter((k) => MAN.tiles[k]);
  };
  const KINDS = ["store", "convenience", "delivery"];
  const CRC = (() => { const t = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; t[n] = c; } return t; })();
  const crc32 = (str) => { const b = new TextEncoder().encode(str); let c = 0xFFFFFFFF; for (let i = 0; i < b.length; i++) c = CRC[(c ^ b[i]) & 255] ^ (c >>> 8); return (c ^ 0xFFFFFFFF) >>> 0; };
  async function ensureTiles(xy, radius) {
    await Promise.all(tileKeys(xy, radius).map((k) => {
      if (!tilesDone.has(k)) tilesDone.set(k, getH(MAN.tiles[k]).then((rows) => rows.forEach((r) => {
        if (REFKEY.has(r[0])) return;
        REFKEY.set(r[0], STORES.length);
        STORES.push({ ref: r[0], name: r[1], kind: KINDS[r[2]], addr: r[3], la: r[4], lo: r[5], approx: !!r[6], date: r[7],
                      ...(r[8] ? { fallback: true } : {}), p: r[9] });
      })));
      return tilesDone.get(k);
    }));
  }
  const base = (chain) => { if (!baseCache.has(chain)) baseCache.set(chain, getH(MAN.bases[chain]).then((a) => {
    const n = a[0], ids = new Int32Array(n), pr = new Int32Array(n); let id = -1;
    for (let j = 0; j < n; j++) { id += a[1 + j]; ids[j] = id; pr[j] = a[1 + n + j]; }
    return { ids, pr };
  })); return baseCache.get(chain); };
  // one branch: the base products it sells (bitmap) at the base price, except where its price differs
  async function branchPrices(st) {
    const [b, f] = await Promise.all([base(st.ref.split(":")[0]), getH(`p/${st.p}.json`)]);
    const bits = atob(f[0]), d = f[1], over = new Map();
    for (let k = 0, j = -1; k < d.length; k += 2) { j += d[k]; over.set(j, d[k + 1]); }
    const ids = [], pr = [];
    for (let j = 0; j < b.ids.length; j++) if (bits.charCodeAt(j >> 3) & (1 << (j & 7))) { ids.push(b.ids[j]); pr.push(over.has(j) ? over.get(j) : b.pr[j]); }
    return { ids: Int32Array.from(ids), pr: Int32Array.from(pr) };
  }
  // products: key files (ids per search key) + name shards (each product's row once); a search loads only what it needs
  let catalog = null;
  const KMAP = new Map(), bucketsDone = new Map();
  const ensureCatalog = () => catalog || (catalog = (async () => {  // the small files every search needs
    PRODUCTS = []; KEYIDX = keyIndex();
    WIDX = { get: (k) => loadedIds(k) };
    const [voc, ctrl, refs] = await Promise.all([getH(MAN.files.vocab), MAN.files.ctrl ? getH(MAN.files.ctrl).catch(() => ({})) : {},
      MAN.files.refs ? getH(MAN.files.refs).catch(() => ({})) : {}]);
    VOCAB = new Set(voc); PREF4 = new Set(voc.filter((w) => w.length >= 4).map((w) => w.slice(0, 4)));
    CTRL = ctrl;
    Object.entries(refs).forEach(([k, v]) => {
      const pk = pct(k), ws = N(prep(k).replace(/\d+(?:\.\d+)?%/g, " ")).split(" ").filter((w) => w.length > 1 && !/^\d+$/.test(w) && !UNITW.test(w));
      REFS.set(ws.join(" ") + "|" + (pk ?? ""), v[0]); REFKEYS.set(v[0], v[1]);
    });
  })());
  const REFKEYS = new Map();
  async function ensureKeys(keys) {  // key files: ids only - {key: [head start, head count, id deltas...]}
    await ensureCatalog();
    const want = [...new Set([...keys].filter((k) => k && k.length >= 2).map((k) => crc32(k) % MAN.buckets))];
    await Promise.all(want.map((b) => {
      if (!bucketsDone.has(b)) bucketsDone.set(b, getH(MAN.keys[b], "high").then((f) => {
        for (const [k, a] of Object.entries(f)) {
          const ids = new Int32Array(a.length - 2); let id = -1;
          for (let j = 2; j < a.length; j++) { id += a[j]; ids[j - 2] = id; }
          KMAP.set(k, { hs: a[0], hn: a[1], ids });
        }
      }));
      return bucketsDone.get(b);
    }));
  }
  // product rows (names stored once): shard s holds ids s*shard_n .. s*shard_n+shard_n-1
  const rowsDone = new Map();
  let LOADGEN = 0;
  async function ensureRows(ids, priority) {
    const n = MAN.shard_n, want = [...new Set([...ids].map((i) => Math.floor(i / n)))].filter((s) => s >= 0 && s < MAN.shards.length);
    await Promise.all(want.map((s) => {
      if (!rowsDone.has(s)) rowsDone.set(s, getH(MAN.shards[s], priority).then((rows) => {
        rows.forEach((row, j) => { PRODUCTS[s * n + j] = row; });
        LOADGEN++;
      }));
      return rowsDone.get(s);
    }));
  }
  // barcodes / codes (d/bc/, same shards as the rows): only to show or save them, never for matching
  const CODES = [], codesDone = new Map();
  let CODEGEN = 0;
  async function ensureCodes(ids) {
    const n = MAN.shard_n, want = [...new Set([...ids].filter((i) => i != null).map((i) => Math.floor(i / n)))].filter((s) => s >= 0 && s < (MAN.codes || []).length);
    await Promise.all(want.map((s) => {
      if (!codesDone.has(s)) codesDone.set(s, getH(MAN.codes[s]).then((ks) => { ks.forEach((k, j) => { CODES[s * n + j] = String(k); }); CODEGEN++; }));
      return codesDone.get(s);
    }));
  }
  // ids of a key whose rows are loaded (the matcher only ever sees loaded products)
  const loadedCache = new Map();
  const loadedIds = (k) => {
    const e = KMAP.get(k); if (!e) return [];
    const c = loadedCache.get(k); if (c && c.gen === LOADGEN) return c.ids;
    const ids = []; for (const pi of e.ids) if (PRODUCTS[pi]) ids.push(pi);
    loadedCache.set(k, { gen: LOADGEN, ids }); return ids;
  };
  // head-first: the products whose name starts with the item's first word (one block of ids) - ranked first by
  // solve() anyway; the rest is loaded only when no head product fits (needFull)
  const headIds = (q) => {  // the whole head block of the first word (the matcher checks the other words itself)
    if (!q || !q.length) return [];
    const e = KMAP.get(q[0].slice(0, 3)); if (!e) return [];
    const out = []; for (let pi = e.hs; pi < e.hs + e.hn; pi++) out.push(pi);
    return out;
  };
  // all candidates of an item, as solve() seeds them: the smallest id list among its words
  const seedIds = (q) => (q || []).map((w) => (KMAP.get(w.slice(0, 3)) || { ids: [] }).ids).sort((a, b) => a.length - b.length)[0] || [];
  const choiceWord = (it) => { try { return (localStorage.getItem(choiceKey(it)) || "").split("\t")[1] || ""; } catch { return ""; } };
  // rows a parsed list needs first: head candidates, known reference products, a saved choice's head block
  function needRows(items) {
    const ids = new Set();
    for (const it of items) {
      [it.q, it.alt].forEach((q) => headIds(q).forEach((pi) => ids.add(pi)));
      const r = REFS.get(it.q.join(" ") + "|" + (it.pct ?? "")); if (r !== undefined) ids.add(r);
      // a saved choice: the product sits in the head block of its own first word (saved with the choice)
      const cw = choiceWord(it), ce = cw && KMAP.get(cw); if (ce) for (let pi = ce.hs; pi < ce.hs + ce.hn; pi++) ids.add(pi);
    }
    return ids;
  }
  // an item whose result came from the head block alone must fall back to all its candidates when no head product
  // fits: nothing found, or the best one is a single-shop product / the wrong version (zero, diet...)
  const needFull = (it) => { const ref = it.r && it.r.ref;
    return ref == null || exclusive(ref) || VARIANT.test(PRODUCTS[ref][1]) !== VARIANT.test(it.text); };
  // the buckets a list needs: every word's first 3 letters, also without 1-2 leading prefix letters (והחלב -> חלב)
  const listKeys = (text) => { const out = new Set();
    toks(N(prep(text))).forEach((t) => { [t, t.slice(1), t.slice(2)].forEach((w) => { if (w.length >= 2) out.add(w.slice(0, 3)); }); });
    return out; };
  // a product's exact words / percentage: computed when the search first looks at it (cached)
  WORDS = new Proxy([], { get: (t, k) => { if (typeof k !== "string" || !/^\d+$/.test(k)) return t[k];
    let v = t[k]; if (v === undefined) { const row = PRODUCTS[k]; v = t[k] = row[6] ? row[6].split(" ") : words(row[1]); } return v; } });
  const PCTS = new Proxy([], { get: (t, k) => { if (typeof k !== "string" || !/^\d+$/.test(k)) return t[k];
    let v = t[k]; if (v === undefined) v = t[k] = pct(PRODUCTS[k][1]); return v; } });
  // load what a search around a point needs, in the background as soon as the place is known
  let prefetching = null;
  let keyTimer = null;
  // while the list is typed: its key files, then the head rows of the lines understood so far
  const prefetchList = () => { clearTimeout(keyTimer); keyTimer = setTimeout(() => { if (!MAN || !$("q").value.trim()) return;
    const text = $("q").value;
    ensureKeys(listKeys(text)).then(() => { NEED_BOTH.clear();
      const items = text.split(/\n|,(?!\d)|(?<!\d),/).map((l) => l.trim()).filter(Boolean).map(parseLine).filter((it) => !it.bad);
      NEED_BOTH.clear(); return ensureRows(needRows(items)); }).catch(() => {}); }, 400); };
  $("q").addEventListener("input", prefetchList);
  function prefetch(xy, radius) {
    prefetchList();
    prefetching = (async () => { await ensureTiles(xy, radius); ensureCatalog();
      const near = STORES.filter((st) => st.kind !== "delivery" && st.la != null && km(xy, [st.la, st.lo]) <= radius)
        .sort((a, b) => km(xy, [a.la, a.lo]) - km(xy, [b.la, b.lo])).slice(0, MAX_BRANCHES);
      await Promise.all(near.map((st) => { const i = REFKEY.get(st.ref); if (!fileCache.has(i)) fileCache.set(i, branchPrices(st)); return fileCache.get(i); }));
      await ensureCatalog(); })().catch(() => {});
    return prefetching;
  }
  let DATA = null;

  // ---------- address: our own type-to-search lists (the browser's <datalist> doesn't work on most phones) ----------
  const L = (s) => N(s).replace(/ /g, "");  // loose: "ניל"י" = "נילי", "תל-אביב" = "תל אביב"
  function autocomplete(input, listEl, items, onPick) {
    let active = -1;
    const opts = () => [...listEl.querySelectorAll(".ac-item")];
    const close = () => { listEl.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); active = -1; };
    const mark = (i) => {
      const o = opts(); if (!o.length) return;
      active = (i + o.length) % o.length;
      o.forEach((x, k) => x.setAttribute("aria-selected", k === active ? "true" : "false"));
      input.setAttribute("aria-activedescendant", o[active].id); o[active].scrollIntoView({ block: "nearest" });
    };
    const show = () => {
      const q = L(input.value);
      const all = items();
      if (!all.length) { close(); return; }
      const hits = q ? all.filter((x) => L(x).includes(q)).sort((a, b) => (L(b).startsWith(q) - L(a).startsWith(q)) || a.length - b.length) : all;
      listEl.innerHTML = hits.slice(0, 40).map((x, k) => `<button type=button tabindex=-1 role=option aria-selected=false id="${listEl.id}-${k}" class=ac-item>${esc(x)}</button>`).join("")
        || `<div class=ac-none role=status>לא נמצא ברשימה - נסו לכתוב אחרת</div>`;
      listEl.hidden = false; input.setAttribute("aria-expanded", "true"); active = -1;
    };
    const pick = (b) => { input.value = b.textContent; close(); onPick(b.textContent); };
    input.addEventListener("input", show);
    input.addEventListener("focus", show);
    listEl.addEventListener("pointerdown", (e) => e.preventDefault());  // keep focus while tapping
    listEl.addEventListener("click", (e) => { const b = e.target.closest(".ac-item"); if (b) { pick(b); input.blur(); } });
    input.addEventListener("blur", () => setTimeout(close, 150));
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { if (listEl.hidden) show(); e.preventDefault(); mark(active + (e.key === "ArrowDown" ? 1 : -1)); }
      else if (e.key === "Escape") close();
      else if (e.key === "Enter") { const o = opts(); const b = o[active] || o[0]; if (b && !listEl.hidden) { e.preventDefault(); pick(b); } }
    });
  }
  async function init() {
    try {
      MAN = await get("d/manifest.json");
      STORES = [];
      PLACES = (await getH(MAN.files.places)).map((r) => ({ n: r[0], c: r[1], la: r[2], lo: r[3], sh: r[4] }));
      autocomplete($("city"), $("city-list"), () => PLACES.map((p) => p.n), () => cityPicked());
      autocomplete($("street"), $("street-list"), () => STREETS, () => {});
      dataAge(MAN.date);
      if (MAN.files.health) getH(MAN.files.health).then((h) => { HEALTH = h; healthTable(); freshness(); }).catch(() => {});
      // the product catalogue is the same for every place: start loading it soon after the page is up
      setTimeout(() => ensureCatalog().catch(() => { catalog = null; }), 1500);
      try { const xy = JSON.parse(localStorage.getItem("lastxy") || "null"); if (Array.isArray(xy) && xy.length === 2) prefetch(xy, +$("rad").value); } catch {}
      $("datapill").textContent = `${MAN.totals.places} יישובים · ${MAN.totals.branches} סניפים · מחירים מעודכנים ל-${MAN.date.split("-").reverse().join(".")}`;
    } catch (e) {
      $("datapill").textContent = "לא נטענו נתוני המחירים";
      $("out").innerHTML = `<div class=notice role=alert>לא הצלחנו לטעון את נתוני המחירים. בדקו את החיבור לאינטרנט ורעננו את העמוד.</div>`;
    }
  }
  // how old the prices are: a banner when the newest prices are over 3 days old (red over 7); a chain much older than
  // the newest one is "stale" - shown, never recommended
  function dataAge(date) {
    const days = Math.floor((Date.now() - new Date(date + "T00:00:00")) / 864e5);
    const newest = MAN.chains;
    const top = Object.values(newest).sort().pop();
    STALE = new Set(Object.keys(newest).filter((c) => (new Date(top) - new Date(newest[c])) / 864e5 > STALE_DAYS));
    if (days > 3) $("databanner").innerHTML = `<div class="notice${days > 7 ? " bad" : ""}" role=alert>${days > 7
      ? `המחירים לא עודכנו מאז ${date.split("-").reverse().join(".")} – ייתכנו פערים.` : `המחירים מעודכנים ל-${date.split("-").reverse().join(".")} (לפני ${days} ימים).`}</div>`;
  }
  // chains whose prices are not from today (each with its last update) and chains left out - lines built with the
  // data (family/integrity.py freshness_notice); shown as plain text, nothing when every chain is fresh
  function freshness() {
    const box = $("freshness"), lines = (HEALTH && Array.isArray(HEALTH.notice)) ? HEALTH.notice : [];
    box.replaceChildren();
    if (!lines.length) return;
    const d = document.createElement("div"); d.className = "notice"; d.setAttribute("role", "status");
    lines.forEach((l, i) => { if (i) d.append(document.createElement("br")); d.append(String(l)); });
    box.append(d);
  }
  function healthTable() {
    const box = $("health-table"); if (!box || !HEALTH || !HEALTH.chains) return;
    const d = (x) => (x ? `${x.slice(6, 8)}.${x.slice(4, 6)}` : "-");
    box.innerHTML = `<p class=fine>מצב הנתונים לפי רשת (עדכון ${esc(String(HEALTH.generated || "").replace("T", " "))}):</p><div class=htable role=table>`
      + Object.entries(HEALTH.chains).filter(([, c]) => c.expected).map(([k, c]) => `<div role=row class="${c.stale ? "stale" : ""}"><span role=cell>${esc(c.name || k)}</span>
        <span role=cell>${c.stores}/${c.expected} סניפים</span><span role=cell>~${(c.avg_items || 0).toLocaleString("he-IL")} מוצרים</span>
        <span role=cell>${d(c.newest)}${c.stale ? " ⚠ ישן" : ""}</span><span role=cell>${c.rejected ? `${c.rejected} קבצים נדחו` : c.fallback ? `${c.fallback} מקובץ קודם` : "תקין"}</span></div>`).join("") + `</div>`;
  }
  const place = () => { const v = L($("city").value); return v ? PLACES.find((p) => L(p.n) === v) : null; };
  async function cityPicked() {
    const p = place();
    $("street").value = ""; STREETS = [];
    $("street").disabled = !p || !p.c; $("street").placeholder = !p ? "בחרו יישוב קודם" : (p.c ? "התחילו להקליד ובחרו" : "אזור - בלי רחוב");
    // the street list first (the user is waiting for it), then the area's prices in the background
    if (p && p.c && p.sh) { try { STREETS = await getH(`streets/${p.c}.${p.sh}.json`); } catch {}
      // typed before the list arrived: show the suggestions now
      if (document.activeElement === $("street") && $("street").value) $("street").dispatchEvent(new Event("input")); }
    if (p) prefetch([p.la, p.lo], +$("rad").value);
  }
  $("city").addEventListener("change", cityPicked);
  async function homePoint(p) {
    const st = $("street").value.trim(), num = $("num").value.trim();
    if (!st) return { xy: [p.la, p.lo], label: p.n };
    try {
      const q = `${st}${num ? " " + num : ""}, ${p.n}`;
      const r = await (await fetch(`https://nominatim.openstreetmap.org/search?format=json&limit=1&countrycodes=il&q=${encodeURIComponent(q)}`)).json();
      if (r && r[0]) { const xy = [+r[0].lat, +r[0].lon]; if (km(xy, [p.la, p.lo]) < 12) return { xy, label: q }; }
    } catch {}
    return { xy: [p.la, p.lo], label: `${p.n} (מרכז היישוב - הרחוב לא אותר במפה)` };
  }

  // ---------- matching (same rules as before) ----------
  // the same word in another form: compared without its Hebrew ending (עגבניה = עגבניות, ביצה = ביצים, גבינה = גבינת),
  // and never a different word that only starts the same (קורנפלקס / קורנפלור, סוכר / סוכריות)
  const END = /(ימ|ות|יה|ה|י|ת)$/;
  // a short word keeps its ה (חלבה is not חלבי / חלב); plural endings still go (ביצים = ביצי)
  const stem1_ = (w) => { const r = w.replace(END, ""); return r.length >= 4 || (r.length === 3 && /(ימ|ות|י)$/.test(w)) ? r : w; };
  const STEMS = new Map(), stem1 = (w) => { let r = STEMS.get(w); if (r === undefined) STEMS.set(w, (r = stem1_(w))); return r; };  // cached: called for the same words again and again
  const stem2 = (w) => { const r = stem1(stem1(w)); return r.length >= 4 ? r : null; };  // a second ending only on a long word
  // a feminine plural is the singular (בננות = בננה, short words included)
  const pluralOf = (a, b) => a.endsWith("ות") && b.endsWith("ה") && a.slice(0, -2) === b.slice(0, -1) && b.length >= 3;
  const wordOk = (q, w) => pluralOf(q, w) || pluralOf(w, q) || (q.length <= 3 ? w === q || w === q + "ימ" || w === q + "ות"
    : Math.abs(w.length - q.length) <= 2 && !bareForm(q, w) && (w === q || stem1(w) === stem1(q) || (stem2(w) !== null && stem2(w) === stem2(q))));
  // a word and the same word + one letter are different words (חלב / חלבה); plurals are not (תפוז / תפוזים)
  function bareForm(a, b) { const [s1, l1] = a.length < b.length ? [a, b] : [b, a]; return l1.length === s1.length + 1 && l1.startsWith(s1) && /[היתה]$/.test(l1); }
  const size = (name) => { const m = N(name).match(SIZE); return m ? m[1] + m[2][0] : null; };
  // pack size in grams / ml (kg and litre x1000), to keep substitutes to a similar size
  const amount = (name) => { const m = String(name).replace(/ם/g, "מ").replace(/ן/g, "נ").match(SIZE); if (!m) return null; const v = parseFloat(m[1]), u = m[2];
    return /^ק/.test(u) || /^(ליטר|ל)$/.test(u) ? v * 1000 : /^(גרמ|גר|ג|מ"?ל|מל)$/.test(u) ? v : null; };
  // ---------- understanding messy text ----------
  let VOCAB = null, PREF4 = null;
  function vocab() {}  // VOCAB / PREF4: the build's list of every word in the product names (ensureCatalog)
  const known = (w) => (w.length <= 3 ? VOCAB.has(w) || VOCAB.has(w + "ימ") || VOCAB.has(w + "ות") : PREF4.has(w.slice(0, 4)));
  const STOP = new Set(["של", "עם", "בלי", "גם", "את", "או", "וגם", "קצת", "הרבה", "כמה", "יחידה", "יחידות", "חבילה", "חבילות", "אריזה", "בקבוק", "בקבוקי", "בקבוקים", "פחית", "פחיות", "קופסה", "קופסת", "קופסאות", "שקית", "שקיות", "חבילת"]);
  // ---------- one spelling for the same thing ----------
  // "5 אחוז" = "5 אחוזים" = "5אחוז" = "5 %" = "5%"; "1,5" = "1.5"; "חצי ליטר" = "0.5 ליטר"; ׳ = '
  // the percentage in each product name ("חלב 3% ..." -> 3), null when none - computed when first needed
  const PCT = new Proxy([], { get: (t, k) => (typeof k === "string" && /^\d+$/.test(k) ? PCTS[k] : t[k]) });
  // ---------- fair matching: barcodes, products of one chain only, the user's choices ----------
  const CH = (pi) => PRODUCTS[pi][3] || 1;  // in how many chains the product is sold (from the build)
  // a product of one chain (private label / internal code) is never the cross-chain reference (fruit and vegetables:
  // every chain has its own internal codes, they are compared by name and weight)
  const generic = (pi) => PRODUCTS[pi][0] === 1 || PRODUCTS[pi][0] === 2;  // chain-internal or produce / deli codes (row[0] = code kind)
  const exclusive = (pi) => !(PRODUCTS[pi][2] === 1 && generic(pi)) && (CH(pi) < 2 || PRODUCTS[pi][0] === 1);
  const codeLabel = (pi) => { const k = CODES[pi] ?? ""; return PRODUCTS[pi][0] === 1 ? "קוד פנימי של הרשת" : !k ? "ברקוד" : "ברקוד " + esc(k.split("~")[0]) + (k.endsWith("~u") ? " (ליחידה / לאריזה)" : ""); };
  // the build flags products whose chain medians differ > 3x and by > 5 NIS: shown, never compared
  const odd = (x) => !!x && PRODUCTS[x.pi].length > 5 && PRODUCTS[x.pi][5] === 1;
  // price-controlled products (official maximum, proportional for other package sizes): a price above it is flagged,
  // never dropped - it may be a reading / matching error or a real overcharge
  let CTRL = {};
  const overMax = (x, st) => { const c = x && CTRL[x.pi]; if (!c) return null;
    const lim = String(st.addr || "").split(",").pop().trim() === "אילת" && c[1] ? c[1] : c[0];
    return x.price > lim + (c[2] ? 0.005 : Math.max(0.10, 0.01 * lim)) ? lim : null; };
  let KEYIDX = null, WIDX = null;
  // barcode -> product: built on first use (only saved choices need it), over the rows loaded by then
  function keyIndex() { const m = new Map(); let gen = -1;
    const sync = () => { if (gen === CODEGEN) return; m.clear(); CODES.forEach((k, pi) => { if (k != null) m.set(k, pi); }); gen = CODEGEN; };
    return { has: (k) => { sync(); return m.has(k); }, get: (k) => { sync(); return m.get(k); } }; }
  const withWord = (w) => WIDX.get(w.slice(0, 3)) || [];
  const NEED_BOTH = new Set();  // "written together / apart" checks that need rows not loaded yet (search() loads, re-parses)
  const hasBoth = (a, b) => { const e = KMAP.get(a.slice(0, 3)); if (e && e.ids.some((pi) => !PRODUCTS[pi])) NEED_BOTH.add(a.slice(0, 3));
    return withWord(a).some((pi) => WORDS[pi].includes(a) && WORDS[pi].includes(b)); };
  const choiceKey = (it) => "choice:" + it.q.join(" ") + "|" + (it.pct ?? "") + "|" + (it.amt ?? "");
  const loadChoice = (it) => { try { const k = (localStorage.getItem(choiceKey(it)) || "").split("	")[0]; return k && KEYIDX.has(k) ? KEYIDX.get(k) : undefined; } catch { return undefined; } };
  const saveChoice = (it, pi) => { ensureCodes([pi]).then(() => { try { if (CODES[pi] != null) localStorage.setItem(choiceKey(it), CODES[pi] + "	" + (WORDS[pi][0] || "").slice(0, 3)); } catch {} }).catch(() => {}); };  // + its head key (first word)

  // "האורז" -> "אורז", "ולחם" -> "לחם", "אורזז" -> "אורז"; null when nothing like it is sold anywhere
  function fixWord(w) {
    if (STOP.has(w)) return "";
    // "וחלב" / "החלב" -> "חלב": the conjunction ו and the article ה come first, even if "וחלב" appears in some name
    // ...but a word sold as it is ("ואקום") keeps its ו unless the rest is itself a word ("אקום" only starts "אקומנומיקה")
    const whole = VOCAB.has(w);
    if (/^[וה]/.test(w) && w.length >= 3) { const r = w.slice(1); if (VOCAB.has(r) || (!whole && r.length >= 4 && known(r))) return r; }
    if (/^(וה|ול|וב|ומ|וש)/.test(w) && w.length >= 4) { const r = w.slice(2); if (VOCAB.has(r) || (!whole && r.length >= 4 && known(r))) return r; }
    if (VOCAB.has(w)) return w;  // the word exactly as sold ("מלח")
    for (let k = 1; k <= 2 && k < w.length - 1; k++) {  // "האורז" -> "אורז" even if some product word starts with "האור"
      if (!/^[והבלמכש]+$/.test(w.slice(0, k))) break;
      const r = w.slice(k);
      if (r.length >= 2 && (VOCAB.has(r) || (r.length >= 3 && known(r)))) return r;
    }
    if (w.length >= 5 && !VOCAB.has(w)) for (let i = 2; i <= w.length - 2; i++) {  // written together: "קוקהקולה" -> "קוקה קולה"
      const a = w.slice(0, i), b = w.slice(i);
      if (VOCAB.has(a) && VOCAB.has(b) && hasBoth(a, b)) return a + " " + b;
    }
    if (known(w)) return w;
    if (w.length >= 4) {
      for (let i = 0; i < w.length; i++) { const r = w.slice(0, i) + w.slice(i + 1); if (known(r)) return r; }   // one extra letter
      for (let i = 0; i < w.length - 1; i++) { const r = w.slice(0, i) + w[i + 1] + w[i] + w.slice(i + 2); if (known(r)) return r; } // swapped letters
    }
    if (w.length >= 5) for (let i = 2; i <= w.length - 2; i++) {  // written together: "קוקהקולה" -> "קוקה קולה"
      const a = w.slice(0, i), b = w.slice(i);
      if (VOCAB.has(a) && VOCAB.has(b)) return a + " " + b;
    }
    return null;
  }

  function parseLine(line) {
    const src = prep(line), pc = pct(src);
    let t = src.replace(/\d+(?:\.\d+)?%/g, " ").replace(/\s+/g, " ").trim(), qty = null, kg = /ק"?ג|קילו/.test(t);
    let m = (!/^\d+(?:\.\d+)?\s*(?:ליטר|ל'|ל|מ"?ל|מל|גרם|גר|ג'|ג)(?![א-ת])/.test(t) && t.match(/^(\d+(?:\.\d+)?)\s+(.+)$/)) || t.match(/^(.+?)\s+(\d+(?:\.\d+)?)\s*(?:ק"?ג|קילו|יח'?|יחידות)?$/);
    if (m) { const a = parseFloat(m[1]); if (!isNaN(a)) { qty = a; t = m[2]; } else { qty = parseFloat(m[2]); t = m[1]; } }
    t = t.replace(/ק"?ג|קילו|יחידות|יח'?/g, " ").trim();
    let raw = N(t).split(" ").filter((w) => w.length > 1 && !/^\d+$/.test(w) && !UNITW.test(w) && !(pc !== null && w === "שומנ"));
    // written apart, sold as one word: "קורן פלקס" -> "קורנפלקס"
    let joined = null;
    for (let i = 0; i < raw.length - 1; i++) {
      const j = raw[i] + raw[i + 1];
      if (!VOCAB.has(j)) continue;
      if (!hasBoth(raw[i], raw[i + 1])) raw.splice(i, 2, j);
      else joined = [...raw.slice(0, i), j, ...raw.slice(i + 2)];  // both readings exist: try this one if needed
    }
    const fixed = raw.map(fixWord);
    const q = fixed.filter((w) => w).flatMap((w) => w.split(" "));  // "" = filler word, null = not understood
    const bad = !q.length || fixed.filter((w) => w === null).length > q.length;
    const alt = joined ? joined.map(fixWord).filter((w) => w) : null;
    return { text: line.trim(), q: bad ? [] : q, qty, kg, bad, amt: amount(src), pct: pc, alt };
  }
  function solve(item, refOverride) {
    const p = PRODUCTS, s = DATA.s;
    const multi = /\d\s*[*xX×]\s*\d/;
    const otherOk = (pi) => (!OTHER.test(WORDS[pi].join(" ")) || item.q.some((q) => OTHER.test(q))) && (!multi.test(p[pi][1]) || multi.test(item.text));
    const where = new Map();
    const wantV = VARIANT.test(item.text), varOk = (pi) => VARIANT.test(p[pi][1]) === wantV;
    const pctOk = (pi) => item.pct === null || item.pct === undefined || PCT[pi] === null || PCT[pi] === item.pct;  // "חלב 3%" is never 1% milk
    const seed = item.q.map(withWord).sort((x, y) => x.length - y.length)[0] || [];
    for (const pi of seed) if (item.q.every((q) => WORDS[pi].some((w) => wordOk(q, w))) && otherOk(pi) && pctOk(pi)) where.set(pi, []);
    const known0 = REFS.get(item.q.join(" ") + "|" + (item.pct ?? ""));
    const known = known0 !== undefined && pctOk(known0) ? known0 : undefined;
    if (known !== undefined && !where.has(known)) where.set(known, []);
    const hitsOf = (pi) => { const f = DATA.byProduct.get(pi) || [], out = []; for (let k = 0; k < f.length; k += 2) out.push([f[k], f[k + 1]]); return out; };
    for (const pi of where.keys()) where.set(pi, hitsOf(pi));
    let pool = [...where.keys()].filter((pi) => where.get(pi).length);
    // "חלב 1%": only products that say 1%; a name without a % is not assumed to be the right one
    if (item.pct != null) pool = pool.filter((pi) => PCT[pi] === item.pct);
    if (!pool.length) {
      if (item.alt && item.alt.length) return solve({ ...item, q: item.alt, alt: null }, refOverride);
      return { cands: [], ref: null, picks: [] };
    }
    const first = item.q[0], maxCov = Math.max(...pool.map((pi) => where.get(pi).length));
    const scored = new Map(), score = (pi) => { let v = scored.get(pi); if (!v) scored.set(pi, (v = score_(pi))); return v; };  // once per product
    const score_ = (pi) => {
      const ws = WORDS[pi], cov = where.get(pi).length, prices = where.get(pi).map((x) => x[1]).sort((a, b) => a - b);
      const weighed = p[pi][2] === 1;
      // the name starts with the word - and it's not a rarity sold in one shop (fruit and vegetables with a shared produce
      // code come in many varieties: exempt; a chain's own by-weight item - "חלבה במשקל" in 2 of 69 shops - is not)
      const head = (ws[0] && wordOk(first, ws[0]) && ((weighed && p[pi][0] !== 1) || cov >= maxCov * 0.3)) ? 1 : 0;
      const extra = ws.filter((w) => w.length > 1 && !/^\d/.test(w) && !UNITW.test(w) && !item.q.some((q) => wordOk(q, w))).length;
      const sameAmt = item.amt && amount(p[pi][1]) === item.amt ? 1 : 0;  // "מים 1.5 ליטר" -> the 1.5 litre bottle
      // order: the right version (not Zero/Diet unless asked), the item itself (produce by weight first), a plain produce
      // name ("עגבניה", not "עגבניות מגי 900 גר"), the size asked for, sold widely, the simplest name, most shops, cheaper
      return [varOk(pi) ? 1 : 0, exclusive(pi) ? 0 : 1, head && weighed && !(item.amt && !item.kg) ? 2 : head, weighed ? -extra : 0, sameAmt,
        cov >= Math.min(maxCov - 1, 0.6 * maxCov) ? 1 : 0, Math.min(CH(pi), 6), -extra, cov, -(prices[Math.floor(prices.length / 2)] || 1e9)];
    };
    const ranked = pool.sort((a, b) => { const A = score(a), B = score(b); for (let k = 0; k < A.length; k++) if (B[k] !== A[k]) return B[k] - A[k]; return 0; });
    if (known !== undefined && ranked.includes(known)) { ranked.splice(ranked.indexOf(known), 1); ranked.unshift(known); }
    const ref = refOverride ?? ranked[0];
    const refSize = size(p[ref][1]), weighted = p[ref][2] === 1, refWords = new Set(WORDS[ref]);
    let units = item.qty ?? 1;
    if (weighted && item.qty && !item.kg) units = +(item.qty * 0.15).toFixed(2);
    // "ביצים L 12", "קולה 6": the number is the pack ("12 ביצי משק"), not 12 packs
    if (item.qty > 1 && !item.kg && !weighted && (WORDS[ref].includes(String(item.qty)) || (/ביצ/.test(item.text) && [6, 10, 12, 18, 20, 24, 30].includes(item.qty)))) units = 1;
    const refAmt = amount(p[ref][1]), rhead = WORDS[ref][0] || "";
    // "קפה 200 גרם" and the product is 100 g: two packs ("חצי ליטר שמנת" with 250 ml: two)
    if (!weighted && item.amt && refAmt && refAmt !== item.amt && item.amt / refAmt >= 0.2 && item.amt / refAmt <= 10)
      units = +(units * Math.max(1, Math.round(item.amt / refAmt))).toFixed(2);
    if (item.mult > 1) units = +(units * item.mult).toFixed(2);  // the same line written twice
    // a substitute is the same kind of product (its first words match: not "פתיתים ... אורז" for rice) and a similar size
    const headOk = (pi) => { const w = WORDS[pi][0] || ""; return wordOk(first, w) || (rhead.length > 2 && w.slice(0, 4) === rhead.slice(0, 4)); };
    const sizeOk = (pi) => { if (!refAmt) return true; const a = amount(p[pi][1]); return !a || (a / refAmt >= 0.6 && a / refAmt <= 1.67); };
    // per store: the reference itself, else the substitute options (from the product index, not a scan of every store)
    const refAt = new Map(hitsOf(ref));
    const optsAt = s.map(() => []);
    for (const [pi, hits] of where) {
      if (pi === ref || (p[pi][2] === 1) !== weighted || !headOk(pi) || !sizeOk(pi) || !(item.pct == null || PCT[pi] === item.pct)
        || !varOk(pi) || !(exclusive(ref) || !exclusive(pi))) continue;
      for (const [si, price] of hits) optsAt[si].push([pi, price]);
    }
    const picks = s.map((_, si) => {
      if (refAt.has(si)) return { pi: ref, price: refAt.get(si), sub: false };
      const opts = optsAt[si];
      if (!opts.length) return null;
      const best = opts.map(([pi, price]) => ({ pi, price, same: refSize && size(p[pi][1]) === refSize ? 1 : 0,
        overlap: WORDS[pi].filter((w) => refWords.has(w)).length })).sort((a, b) => b.same - a.same || b.overlap - a.overlap || a.price - b.price)[0];
      const rh = WORDS[ref][0] || "", h = WORDS[best.pi][0] || "";
      const sameProduce = weighted && rh && h.slice(0, 4) === rh.slice(0, 4) && WORDS[best.pi].length <= WORDS[ref].length + 1;
      return { pi: best.pi, price: best.price, sub: !sameProduce };
    });
    const ex = picks.filter((x) => x && !x.sub).map((x) => x.price).sort((a, b) => a - b), med = ex[Math.floor(ex.length / 2)];
    picks.forEach((x, i) => { if (x) { x.total = +(x.price * units).toFixed(2);
      if (x.sub && med && (x.price > 2 * med || x.price < med / 2.5)) picks[i] = null;
      else if (!x.sub && med && ex.length >= 3 && Math.abs(x.price - med) > 3 && (x.price > 4 * med || x.price < med / 4)) picks[i] = null; } });  // a typo price in one branch
    const cands = ranked.slice(0, 8);
    const median = (pi) => { const v = where.get(pi).map((x) => x[1]).sort((x, y) => x - y); return v[Math.floor(v.length / 2)] || 0; };
    return { cands, ref, picks, units, weighted, known: known !== undefined && ref === known,
      avail: new Map(cands.map((pi) => [pi, where.get(pi).length])), med: new Map(cands.map((pi) => [pi, median(pi)])) };
  }

  // ---------- comparing: "options" - a store you drive to, or a delivery - each kind compared on a shared basket ----------
  const chainOf = (st) => String(st.ref || "").split(":")[0];
  const optTotals = (o, items) => {
    let total = 0, found = 0, subs = 0; const missing = [];
    items.forEach((it) => { const x = it.r.picks[o.si]; if (x) { total += x.total; found++; if (x.sub) subs++; } else missing.push(it.text); });
    return Object.assign(o, { total: +total.toFixed(2), found, subs, missing, fee: o.via === "delivery" ? feeOf(o.st) : 0 });
  };
  // the items every option has (the shared basket), and each option's price on them (+ its delivery fee)
  const onShared = (opts, items) => {
    const shared = items.map((_, ii) => ii).filter((ii) => opts.every((o) => items[ii].r.picks[o.si]) && !opts.some((o) => odd(items[ii].r.picks[o.si])));
    opts.forEach((o) => { o.cmp = +shared.reduce((t, ii) => t + items[ii].r.picks[o.si].total, 0).toFixed(2); o.final = +(o.cmp + o.fee).toFixed(2); });
    return shared;
  };
  // the leading options of one kind: (almost) all the items - up to 5% fewer than the best - the cheapest first on the shared basket
  function leaders(pool, items) {
    const ranked = pool.filter((o) => o.found).sort((a, b) => (a.st.kind === "convenience") - (b.st.kind === "convenience")
      || b.found - a.found || (a.total + a.fee) - (b.total + b.fee));
    const main = ranked.filter((o) => o.st.kind !== "convenience" && !STALE.has(chainOf(o.st)));  // a stale chain is never recommended
    if (!main.length) return { ranked, cards: [], shared: [] };
    const maxFound = main[0].found, tol = Math.floor(items.length * 0.05), ok = (o) => o.found >= maxFound - tol;
    let cards = main.filter(ok).slice(0, 4);
    if (cards.length < 2) cards = cards.concat(main.filter((o) => !cards.includes(o)).slice(0, 2 - cards.length));
    let shared = onShared(cards, items);
    if (!shared.length) { cards = cards.slice(0, 1); shared = onShared(cards, items); }  // nothing in common: the one with the most items
    cards.sort((a, b) => ok(b) - ok(a) || a.final - b.final || b.found - a.found);
    return { ranked, cards, shared };
  }
  // what can be compared now: stores within the chosen distance, the delivery options, branches with no location
  function pools(items) {
    const R = +$("rad").value, all = DATA.stores.map((st, si) => ({ si, st }));
    const store = all.filter((o) => o.st.kind !== "delivery" && !o.st.unknown && o.st.km <= R && (showConv() || o.st.kind !== "convenience"))
      .map((o) => optTotals({ ...o, via: "store" }, items));
    // delivery: a chain's own online store when its price file is published; else the chain's nearest branch (its prices)
    const own = all.filter((o) => o.st.kind === "delivery").map((o) => optTotals({ ...o, via: "delivery", own: true }, items));
    const ownChains = new Set(own.map((o) => chainOf(o.st))), branch = [];
    DELIVERY.chains.filter((c) => !ownChains.has(c)).forEach((c) => {
      const near = store.filter((o) => chainOf(o.st) === c && o.st.kind !== "convenience" && o.found).sort((a, b) => a.st.km - b.st.km)[0];
      if (near) branch.push(optTotals({ si: near.si, st: near.st, via: "delivery" }, items));
    });
    const unknown = all.filter((o) => o.st.unknown).map((o) => optTotals({ ...o, via: "store" }, items)).filter((o) => o.found);
    return { R, store, delivery: [...own, ...branch], unknown };
  }
  const dateHe = (d) => String(d || "").split("-").reverse().join(".");

  function render(items, home) {
    LAST = { items, home };
    const md = mode(), P = pools(items), nItems = items.length, R = P.R;
    const ST = leaders(P.store, items), DL = leaders(P.delivery, items);
    let cards, shared;
    if (md === "store") ({ cards, shared } = ST);
    else if (md === "delivery") ({ cards, shared } = DL);
    else {  // both: the best store against the best delivery, on the items both have
      cards = [ST.cards[0], DL.cards[0]].filter(Boolean);
      shared = onShared(cards, items);
      if (!shared.length && cards.length > 1) { cards = [cards.sort((a, b) => b.found - a.found)[0]]; shared = onShared(cards, items); }
      cards.sort((a, b) => a.final - b.final || b.found - a.found);
    }
    const noStore = !P.store.some((o) => o.found), noDeliv = !P.delivery.some((o) => o.found);
    if (!cards.length) {
      $("out").innerHTML = `<div class=notice>${md === "delivery"
        ? `אין אפשרות משלוח לסל הזה: אין עד ${R} ק"מ סניף של רשת שמוכרת באינטרנט, ושירותי המשלוחים הארציים לא מוכרים את המוצרים. נסו מרחק גדול יותר או "אני נוסע לחנות".`
        : `לא נמצאו המוצרים האלה בחנויות עד ${R} ק"מ. נסו מרחק מקסימלי גדול יותר או מילים אחרות.`}</div>`;
      QA({ md, cards: [] });
      announce("לא נמצאו תוצאות.");
      return;
    }
    const w = cards[0], next = cards[1] || null;
    const vsNext = next ? +(next.final - w.final).toFixed(2) : 0;
    const showShared = cards.some((o) => o.found !== shared.length);
    const medal = [1, 2, 3].map((n) => `<span class=medal>${n}</span>`);
    const where = (o) => {
      const st = o.st;
      if (o.via === "delivery") return o.own ? `${ic("truck")} אתר המשלוחים של הרשת · המחירים מקובץ אתר ההזמנות (יש לוודא שמגיעים לכתובת)`
        : `${ic("truck")} משלוח מהרשת · לפי המחירים בסניף ${esc(st.addr)} (${st.km.toFixed(1)} ק"מ). באתר ההזמנות המחיר עשוי להיות שונה`;
      if (st.unknown) return `${ic("help")} מיקום לא ידוע · ${esc(st.addr)}`;
      return st.approx ? `${ic("pin")} מיקום משוער: ≈ ${st.km.toFixed(1)} ק"מ (לפי מרכז היישוב - הכתובת לא אותרה במפה) · ${esc(st.addr)}`
        : `${ic("pin")} ${st.km.toFixed(1)} ק"מ · ${ic("car")} כ-${driveMin(st.km)} דק' נסיעה משוערת · ${esc(st.addr)}`;
    };
    const kindTag = (o) => (o.via === "delivery" ? `${ic("truck")} משלוח` : `${ic("car")} בחנות`);
    const missLine = (o) => o.missing.length ? `<small class=miss>חסר: ${esc(o.missing.slice(0, 3).join(", "))}${o.missing.length > 3 ? ` ועוד ${o.missing.length - 3}` : ""}</small>` : "";
    const nameOf = (o) => `${o.st.name}${md === "both" || (md === "store" && o.via === "delivery") ? ` (${o.via === "delivery" ? "משלוח" : "בחנות"})` : ""}`;

    // ---------- 1. summary cards ----------
    const card = (o, i) => {
      const vs = o === w ? vsNext : +(o.final - w.final).toFixed(2);
      return `<article class="card${o === w ? " best" : ""}"${o.via === "store" ? ` data-si="${o.si}" title="הצג במפה"` : ""}>
        <div class=card-top>${o === w ? `<span class=hero-tag>${ic("trophy")} מומלץ - הכי זול${md === "both" ? ` · ${kindTag(o)}` : ""}</span>`
          : md === "both" ? `<span class="hero-tag muted">${kindTag(o)}</span>` : `<span class=card-rank aria-label="מקום ${i + 1}">${medal[i] || i + 1}</span>`}</div>
        <div class=card-name>${esc(o.st.name)}</div>
        <div class=card-where>${where(o)}${site(o.st)}</div>
        <div class=card-total>${money(o.final)}</div>
        <div class=card-sub>${o.fee ? `${money(o.cmp)} מוצרים + ${money(o.fee)} דמי משלוח (משוער) · ` : ""}${showShared ? `על הסל המשותף (${shared.length} מוצרים) · סה"כ מלא ${money(o.total)}${o.fee ? " + משלוח" : ""}` : `סה"כ לסל`}</div>
        <div class=chips><span class="chip ${o.found === nItems ? "ok" : "warnc"}">${o.found === nItems ? "✔" : "⚠"} ${o.found} מתוך ${nItems} מוצרים</span>
          ${o.subs ? `<span class=chip>↺ ${o.subs} תחליפים</span>` : ""}
          ${o === w && next ? (vs >= 0.005 ? `<span class="chip good">זול ב-${money(vs)} מהאפשרות הבאה: ${esc(nameOf(next))}</span>` : `<span class=chip>אותו מחיר כמו ${esc(nameOf(next))}</span>`) : ""}
          ${o !== w && vs >= 0.005 ? `<span class=chip>יקר ב-${money(vs)} מהמומלץ</span>` : ""}</div>
        ${o.via === "store" ? nav(o.st) : ""}${missLine(o)}${o.via === "store" && md !== "delivery" ? `<button type=button class=mapbtn data-si="${o.si}">${ic("map")} הצג במפה</button>` : ""}</article>`;
    };

    // ---------- one plain trade-off line ----------
    let trade = "";
    if (md === "store") {
      const nearest = cards.reduce((m, o) => (!m || o.st.km < m.st.km ? o : m), null);
      if (nearest && nearest !== w && !nearest.st.approx && !w.st.approx && nearest.final - w.final >= 0.005 && driveMin(w.st.km) > driveMin(nearest.st.km))
        trade = `${ic("scale")} <b>${esc(w.st.name)}</b> זולה ב-${money(nearest.final - w.final)} מ-${esc(nearest.st.name)}, אבל רחוקה ב-${minsHe(driveMin(w.st.km) - driveMin(nearest.st.km))} נסיעה יותר (${w.st.km.toFixed(1)} לעומת ${nearest.st.km.toFixed(1)} ק"מ, הערכה). ההחלטה שלכם.`;
    } else if (md === "both" && next) {
      const s = cards.find((o) => o.via === "store"), d = cards.find((o) => o.via === "delivery");
      const diff = +(d.final - s.final).toFixed(2), mins = driveMin(s.st.km);
      if (s.st.approx) trade = `${ic("scale")} ${diff >= 0.005 ? `משלוח יקר ב-${money(diff)}` : diff <= -0.005 ? `משלוח זול ב-${money(-diff)}` : "אותו מחיר"}. זמן הנסיעה אל ${esc(s.st.name)} לא ידוע (מיקום משוער).`;
      else trade = diff >= 0.005 ? `${ic("scale")} משלוח יקר ב-${money(diff)}, אבל חוסך נסיעה של ${mins === 1 ? "כדקה" : `כ-${mins} דקות`} לכל כיוון אל ${esc(s.st.name)}. ההחלטה שלכם.`
        : diff <= -0.005 ? `${ic("scale")} משלוח זול ב-${money(-diff)} וגם חוסך נסיעה של ${mins === 1 ? "כדקה" : `כ-${mins} דקות`} לכל כיוון.`
        : `${ic("scale")} אותו מחיר - והמשלוח חוסך נסיעה של ${mins === 1 ? "כדקה" : `כ-${mins} דקות`} לכל כיוון.`;
    }
    const notes = [];
    if (md !== "delivery" && noStore) notes.push(`אין חנויות עם המוצרים האלה עד ${R} ק"מ - אפשר להגדיל את המרחק המקסימלי.`);
    if (md === "both" && noDeliv) notes.push(`לא נמצאה אפשרות משלוח לסל הזה (אין עד ${R} ק"מ סניף של רשת שמוכרת באינטרנט).`);
    const oddItems = items.filter((it) => cards.some((o) => odd(it.r.picks[o.si])));
    const staleHere = [...new Set([...P.store, ...P.delivery].filter((o) => o.found && STALE.has(chainOf(o.st))).map((o) => o.st.name.split(" ")[0]))];
    if (staleHere.length) notes.push(`לא עודכנו לאחרונה ולכן לא נכללות בהמלצה (מופיעות בדירוג): ${esc(staleHere.join(", "))}.`);
    const cd = [...new Set(cards.map((o) => o.st.date))].sort();
    if (cd.length > 1 && (new Date(cd[cd.length - 1]) - new Date(cd[0])) / 864e5 > 2)
      notes.push(`המחירים מתאריכים שונים: ${cards.map((o) => `${esc(o.st.name)} ${dateHe(o.st.date)}`).join(" · ")}.`);
    if (DATA.capped) notes.push(`מוצגים ${DATA.capped.shown} הסניפים הקרובים מתוך ${DATA.capped.total} עד ${R} ק"מ.`);
    if (md !== "store" && cards.some((o) => o.via === "delivery" && !o.own)) notes.push("במשלוח מוצגים מחירי הסניף הקרוב של הרשת - באתר ההזמנות המחיר עשוי להיות שונה.");

    // ---------- 2. where the savings come from: the recommended option against the next one, item by item ----------
    const gaps = next ? shared.map((ii) => { const a = items[ii].r.picks[w.si].total, b = items[ii].r.picks[next.si].total;
      return { ii, it: items[ii], gap: +(b - a).toFixed(2), mine: a, other: b }; }).filter((g) => Math.abs(g.gap) >= 0.005)
      .sort((a, b) => Math.abs(b.gap) - Math.abs(a.gap)) : [];
    const topGaps = gaps.slice(0, Math.min(10, Math.max(5, gaps.filter((g) => Math.abs(g.gap) >= 1).length)));
    const itemsGap = next ? +(next.cmp - w.cmp).toFixed(2) : 0, feeGap = next ? +(next.fee - w.fee).toFixed(2) : 0;
    const topSum = +topGaps.reduce((t, g) => t + g.gap, 0).toFixed(2);
    const savings = topGaps.length ? `<details class="more savings" id=savings><summary>${ic("coins")} מאיפה החיסכון (${topGaps.length} מוצרים)</summary>
      <p class=fine style="margin-top:-6px">המוצרים שעושים את ההבדל בין ${esc(nameOf(w))} לבין ${esc(nameOf(next))}, על ${shared.length} המוצרים שיש בשתיהן${gaps.length > topGaps.length ? ` · ${topGaps.length} המשמעותיים מתוך ${gaps.length}` : ""}:</p>
      <ol class=gaps>${topGaps.map((g) => `<li class="${g.gap > 0 ? "plus" : "minus"}"><span class=g-name>${esc(g.it.text)}</span>
        <span class=g-gap>${g.gap > 0 ? `זול יותר ב-${money(g.gap)}` : `יקר יותר ב-${money(-g.gap)}`}</span>
        <small>כאן ${money(g.mine)} · ב-${esc(next.st.name)} ${money(g.other)}</small></li>`).join("")}</ol>
      <p class=fine>${topGaps.length < gaps.length ? `המוצרים האלה אחראים ל-${money(topSum)} מתוך הפרש של ${money(itemsGap)} במחירי המוצרים` : `סה"כ הפרש במחירי המוצרים: ${money(itemsGap)}`}${feeGap ? `, ועוד ${money(Math.abs(feeGap))} דמי משלוח ${feeGap > 0 ? `ב-${esc(nameOf(next))}` : `ב-${esc(nameOf(w))}`} = הפרש של ${money(vsNext)}` : ""}.</p></details>` : "";

    // ---------- 3. rankings (collapsed) ----------
    const rowOf = (o, i) => `<li class="row${o === w ? " best" : ""}"${o.via === "store" ? ` data-si="${o.si}" title="הצג במפה"` : ""}><span class=rank aria-label="מקום ${i + 1}">${o.st.unknown ? ic("help") : medal[i] || i + 1}</span>
      <span class=who><b>${esc(o.st.name)}${o.st.kind === "convenience" ? " <small class=muted>(חנות נוחות)</small>" : ""}</b><small>${where(o)}${site(o.st)}</small>${missLine(o)}${o.via === "store" && o.st.la != null ? `<button type=button class=mapbtn data-si="${o.si}">${ic("map")} במפה</button>` : ""}</span>
      <span class=price><b>${money(o.total + o.fee)}</b><small class="${o.found === nItems ? "ok" : "partial"}">${o.found} מתוך ${nItems} מוצרים${o.subs ? ` · ${o.subs} תחליפים` : ""}${o.fee ? ` · כולל ${money(o.fee)} משלוח (משוער)` : ""}</small></span></li>`;
    const nChains = new Set(P.store.map((o) => chainOf(o.st))).size;
    const storeList = md !== "delivery" ? `<details class=more><summary>${ic("store")} דירוג כל החנויות (${ST.ranked.length})</summary>
        <p class=fine>${P.store.length} סניפים מ-${nChains} רשתות עד ${R} ק"מ. מדורג לפי מספר המוצרים שנמצאו ואז לפי הסכום המלא - המרחק לא משנה את הדירוג. לחיצה על חנות מראה אותה במפה.</p>
        <ol class=ranking>${ST.ranked.map(rowOf).join("")}</ol></details>` : "";
    const delivList = md !== "store" && DL.ranked.length ? `<details class=more><summary>${ic("truck")} אפשרויות משלוח (${DL.ranked.length})</summary>
        <p class=fine>רשתות שמוכרות באינטרנט, עם ${money(DELIVERY.fee)} דמי משלוח משוערים. מדורג לפי מספר המוצרים ואז לפי הסכום כולל משלוח.</p>
        <ol class=ranking>${DL.ranked.map(rowOf).join("")}</ol></details>` : "";
    const unknownList = P.unknown.length ? `<details class=more><summary>${ic("help")} מיקום לא ידוע (${P.unknown.length})</summary>
        <p class=fine>סניפים ביישוב שבחרתם שהכתובת שלהם לא אותרה במפה. הם לא נכללים בסינון לפי מרחק ובדירוג - רק לידיעה.</p>
        <ol class=ranking>${P.unknown.map(rowOf).join("")}</ol></details>` : "";

    // ---------- 4. every item: a summary line; the per-store detail is built when opened ----------
    const optList = md === "store" ? ST.ranked : md === "delivery" ? DL.ranked : [...ST.ranked, ...DL.ranked];
    const seenSi = new Set(), lineOpts = optList.filter((o) => (seenSi.has(o.si) ? false : seenSi.add(o.si)));
    const nAll = lineOpts.length;
    const gapOf = new Map(gaps.map((g) => [g.ii, g.gap]));
    const itemInfo = items.map((it, ii) => {
      const mine = it.r.picks[w.si];
      const have = lineOpts.map((o) => (it.r.picks[o.si] ? { ...it.r.picks[o.si], o } : null)).filter(Boolean);
      const low = have.length ? have.reduce((m, x) => (x.total < m.total ? x : m), have[0]) : null;
      return { ii, it, mine, low, n: have.length, gap: gapOf.get(ii) || 0 };
    });
    const itemRow = (f) => `<li class=prod data-i="${f.ii}" data-name="${esc(N(f.it.text))}"><details class=it><summary>
      <span class=it-name>${esc(f.it.text)}${f.it.r.weighted ? ` <small class=muted>(${f.it.r.units} ק"ג)</small>` : f.it.r.units !== 1 && f.it.r.units ? ` <small class=muted>(${f.it.r.units} יח')</small>` : ""}${f.it.auto ? ` <small class=muted>· נבחר אוטומטית</small>` : ""}</span>
      <span class=it-mine>${f.mine ? money(f.mine.total) : `<i class=miss>חסר</i>`}</span>
      <small class=it-meta>${f.mine && odd(f.mine) ? `<span class=oddp>⚠ מחיר חריג – כדאי לוודא</span> · לא נכלל בהשוואה · ` : ""}${f.it.r.ref == null || !f.n ? "לא נמצא בחנויות במרחק שנבחר" : `${f.low ? `הכי זול ${money(f.low.total)} (${esc(f.low.o.st.name)})` : ""} · ב-${f.n} מתוך ${nAll} ${md === "delivery" ? "אפשרויות" : "חנויות"}`}</small></summary><div class=it-body></div></details></li>`;
    const itemBody = (it, ii) => {
      if (it.r.ref === null || it.r.ref === undefined) return `<div class=pcheap>לא נמצא בחנויות במרחק שנבחר</div>`;
      const opts = it.r.cands.map((pi) => `<option value="${pi}"${pi === it.r.ref ? " selected" : ""}>${esc(dn(PRODUCTS[pi][1]))}</option>`).join("");
      const lines = lineOpts.map((o) => (it.r.picks[o.si] ? { ...it.r.picks[o.si], o } : null)).filter(Boolean).sort((a, b) => a.total - b.total)
        .map((x, j) => `<div class="pline${j === 0 ? " cheap" : ""}"><span>${esc(x.o.st.name)}${x.o.via === "delivery" && x.o.own ? " (משלוח)" : ""} · ${esc(dn(PRODUCTS[x.pi][1]))}${x.sub ? " <i>תחליף</i>" : ""}${odd(x) ? ` <span class=oddp>⚠ מחיר חריג – כדאי לוודא</span>` : ""}${overMax(x, x.o.st) ? ` <span class=oddp>⚠ מעל המחיר המפוקח (${money(overMax(x, x.o.st))})</span>` : ""}<small class=code>${codeLabel(x.pi)}</small></span><b>${money(x.total)}</b></div>`);
      const miss = cards.filter((o) => !it.r.picks[o.si]).map((o) => o.st.name);
      return `<label class=refsel>מוצר להשוואה: <select data-i="${ii}">${opts}</select></label>
        <small class=code>${codeLabel(it.r.ref)} · נמכר ב-${CH(it.r.ref)} ${CH(it.r.ref) === 1 ? "רשת" : "רשתות"}</small>${lines.slice(0, 4).join("")}
        ${miss.length ? `<div class=pmiss>חסר ב: ${esc(miss.slice(0, 5).join(", "))}${miss.length > 5 ? ` ועוד ${miss.length - 5}` : ""}</div>` : ""}
        ${lines.length > 4 ? `<details class=all><summary>${lines.length === 5 ? "עוד חנות אחת" : `עוד ${lines.length - 4} חנויות`}</summary>${lines.slice(4).join("")}</details>` : ""}`;
    };
    const autoN = items.filter((it) => it.auto).length;
    const dates = [...new Set(lineOpts.map((o) => o.st.date))].sort();
    const modeName = { both: "גם וגם", store: "נסיעה לחנות", delivery: "משלוח" }[md];

    $("out").innerHTML = `
      ${notes.map((t) => `<div class=notice>${t}</div>`).join("")}
      <p class=meta>${ic("pin")} ${esc(home.label)} · ${P.store.length} סניפים מ-${nChains} רשתות עד ${R} ק"מ · ${nItems} מוצרים · ${modeName} · ${dates.length > 1 ? `מחירים מ-${esc(dateHe(dates[0]))} עד ${esc(dateHe(dates[dates.length - 1]))}` : `מחירים מעודכנים ל-${esc(dateHe(dates[0]))}`}</p>
      <section class="cards${md === "both" ? " pair" : ""}" aria-label="${md === "both" ? "החנות הכי טובה מול המשלוח הכי טוב" : "סיכום האפשרויות המובילות"}">${cards.map(card).join("")}</section>
      <p class=fine style="margin:4px 0 0">${ic("tag")} מחירי מדף בלבד - בלי מבצעים ומחירי מועדון.</p>
      ${trade ? `<div class=tradeoff>${trade}</div>` : ""}
      ${md === "both" && next && next.si === w.si ? `<p class=fine>אותו סניף – ההבדל הוא דמי המשלוח.</p>` : ""}
      ${oddItems.length ? `<p class=fine>⚠ ${oddItems.length === 1 ? "מוצר אחד" : `${oddItems.length} מוצרים`} עם מחיר חריג (פער של יותר מפי 3 בין הרשתות) לא ${oddItems.length === 1 ? "נכלל" : "נכללו"} בהשוואה: ${esc(oddItems.slice(0, 5).map((it) => it.text).join(", "))}${oddItems.length > 5 ? " ועוד" : ""}. כדאי לוודא את המחיר בחנות.</p>` : ""}
      ${showShared ? `<p class=fine>${cards.length > 1 ? `לאפשרויות כאן חסרים מוצרים שונים, ולכן הן מושוות על ${shared.length} המוצרים שיש בכולן (הסל המשותף).` : `ההשוואה על ${shared.length} המוצרים שנמצאו.`} הסכום המלא מופיע מתחת לכל מחיר.</p>` : ""}
      ${savings}
      ${md !== "delivery" && P.store.length ? `<div id=map role=region aria-label="מפת החנויות: הבית והחנויות לפי המקום בדירוג"></div>` : ""}
      ${storeList}${delivList}${unknownList}
      <details class=more id=allitems><summary>${ic("list")} הצג את כל המוצרים (${nItems})</summary>
        ${autoN ? `<p class=fine>${autoN} מוצרים נבחרו אוטומטית (האפשרויות היו כמעט זהות במחיר ובגודל) - אפשר לשנות בפירוט של כל מוצר.</p>` : ""}
        <div class=it-tools><label class=sr-only for=it-search>חיפוש מוצר</label><input id=it-search type=search placeholder="חיפוש מוצר ברשימה">
          <label class=sr-only for=it-sort>מיון</label><select id=it-sort><option value=list>לפי הסדר ברשימה</option><option value=gap>לפי ההשפעה על החיסכון</option>
          <option value=name>לפי שם</option><option value=price>לפי המחיר באפשרות המומלצת</option><option value=missing>חסרים קודם</option></select></div>
        <p class=fine style="margin:6px 0">המחיר בכל שורה: ב-${esc(nameOf(w))}. פתחו שורה כדי לראות את המחיר בכל חנות ולהחליף מוצר.</p>
        <ul class=products id=itlist>${itemInfo.map(itemRow).join("")}</ul></details>
      <div class=downloads><button type=button class="btn small" id=xls>${ic("download")} הורדה לאקסל</button></div>
`;
    const sheet = () => csvText(optList, cards, items, home, md);
    $("xls").addEventListener("click", () => ensureCodes(items.flatMap((it) => Object.values(it.r.picks || {}).filter(Boolean).map((x) => x.pi)))
      .then(() => download(sheet()), () => download(sheet())));
    const mapStores = ST.ranked.filter((o) => o.via === "store");
    if (md !== "delivery" && P.store.length) drawMap(home, mapStores, w.via === "store" ? w : ST.cards[0]);
    QA({ md, R, shared: shared.length, showShared, vsNext, itemsGap, feeGap, gaps: gaps.map((g) => g.gap),
      cards: cards.map((o) => ({ name: o.st.name, via: o.via, own: !!o.own, si: o.si, cmp: o.cmp, total: o.total, fee: o.fee, final: o.final, found: o.found, km: o.st.km })),
      wItems: items.map((it) => (it.r.picks[w.si] ? it.r.picks[w.si].total : null)),
      sharedIdx: shared, storeKm: P.store.map((o) => o.st.km), nStore: P.store.length, nDeliv: P.delivery.length,
      deliveryChains: P.delivery.map((o) => chainOf(o.st)), deliveryFees: P.delivery.map((o) => o.fee), storeFees: P.store.map((o) => o.fee),
      refsOk: items.every((it) => it.r.weighted || it.r.picks.every((x) => !x || x.sub || x.pi === it.r.ref)), csv: sheet });
    announce(`נמצאו תוצאות: המומלץ ${nameOf(w)}, ${money(w.final)}, ${w.found} מתוך ${nItems} מוצרים.`);
    saveLast();
    // the per-store detail of an item: built on first open (a 100-item list stays light)
    const list = $("itlist");
    list.addEventListener("toggle", (e) => {
      const d = e.target; if (!d.classList || !d.classList.contains("it") || !d.open) return;
      const body = d.querySelector(".it-body"); if (body.dataset.done) return;
      const ii = +d.closest(".prod").dataset.i; body.dataset.done = "1";
      const fill = () => { body.innerHTML = itemBody(items[ii], ii); };
      fill(); if (CODES[items[ii].r.ref] == null) ensureCodes([items[ii].r.ref]).then(fill, () => {});
      const sel = body.querySelector("select[data-i]");
      if (sel) sel.addEventListener("change", () => {
        saveChoice(items[ii], +sel.value);
        render(items.map((it, i) => (i === ii ? { ...it, auto: false, r: solve(it, +sel.value) } : it)), home);
        const again = $("itlist").querySelector(`.prod[data-i="${ii}"] details`); if (again) { $("allitems").open = true; again.open = true; again.scrollIntoView({ block: "center" }); }
      });
    }, true);
    const order = { list: (f) => f.ii, gap: (f) => -Math.abs(f.gap), name: (f) => f.it.text, price: (f) => (f.mine ? -f.mine.total : 1), missing: (f) => (f.mine ? 1 : 0) };
    $("it-sort").addEventListener("change", () => {
      const key = order[$("it-sort").value];
      const sorted = [...itemInfo].sort((a, b) => { const x = key(a), y = key(b); return typeof x === "string" ? x.localeCompare(y, "he") : x - y || a.ii - b.ii; });
      sorted.forEach((f) => list.appendChild(list.querySelector(`.prod[data-i="${f.ii}"]`)));
    });
    $("it-search").addEventListener("input", () => {
      const q = N($("it-search").value);
      list.querySelectorAll(".prod").forEach((li) => { li.hidden = !!q && !li.dataset.name.includes(q); });
    });
  }
  // automated checks only (?qa in the address): the numbers behind the screen, nothing else
  if (/[?&]qa\b/.test(location.search) && performance.setResourceTimingBufferSize) performance.setResourceTimingBufferSize(5000);
  const QA = (o) => { if (/[?&]qa\b/.test(location.search)) window.__qa = o; };

  // Excel: a CSV file (UTF-8 with BOM, so Excel shows Hebrew) - the options and every product line
  function csvText(opts, cards, items, home, md) {
    const S = DATA.stores, q = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const out = [["השוואת מחירים", home.label, new Date().toLocaleDateString("he-IL"), { both: "גם וגם", store: "נסיעה לחנות", delivery: "משלוח" }[md]], [],
      ["מקום", "סוג", "חנות", "כתובת", "מרחק בקו אוויר (ק\"מ)", "זמן נסיעה משוער (דק')", "מוצרים שנמצאו", "מתוך", "תחליפים", "סה\"כ מלא (₪)",
       "דמי משלוח משוערים (₪)", "סה\"כ מלא כולל משלוח (₪)", "על הסל המשותף (₪)", "להשוואה כולל משלוח (₪)", "תאריך המחירים"]];
    const rank = [...cards, ...opts.filter((o) => !cards.includes(o))];
    rank.forEach((o, i) => { const far = o.via === "store" && o.st.km != null, inCard = cards.includes(o);
      out.push([i + 1, o.via === "delivery" ? "משלוח" : "בחנות", o.st.name, o.st.kind === "delivery" ? "" : o.st.addr, far ? o.st.km.toFixed(1) : "", far ? driveMin(o.st.km) : "",
        o.found, items.length, o.subs, o.total.toFixed(2), o.fee.toFixed(2), (o.total + o.fee).toFixed(2), inCard ? o.cmp.toFixed(2) : "", inCard ? o.final.toFixed(2) : "", o.st.date]); });
    out.push([], ["מוצר מבוקש", "חנות", "המוצר בחנות", "ברקוד / קוד", "כמות", "מחיר ליחידה (₪)", "סה\"כ (₪)", "תחליף?", "תאריך המחיר"]);
    const seen = new Set(), sis = rank.map((o) => o.si).filter((si) => (seen.has(si) ? false : seen.add(si)));
    items.forEach((it) => sis.forEach((si) => { const st = S[si], x = it.r.picks[si];
      out.push(x ? [it.text, st.name, dn(PRODUCTS[x.pi][1]), CODES[x.pi] ?? "", it.r.units, x.price.toFixed(2), x.total.toFixed(2), x.sub ? "כן" : "", st.date]
                 : [it.text, st.name, "חסר בחנות", "", "", "", "", "", st.date]); }));
    return out.map((r) => r.map(q).join(",")).join("\r\n");
  }
  function download(text) {
    const blob = new Blob(["﻿" + text], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "השוואת-מחירים.csv";
    document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }

  function askPicker(real, auto) {
    return new Promise((done) => {
      const dlg = $("picker"), many = real.length + auto.length > 15;
      const sz = (pi) => { const v = amount(PRODUCTS[pi][1]); return v ? (v >= 1000 ? `${v / 1000} ${/ליטר|ל'|מ"?ל|מל/.test(PRODUCTS[pi][1]) ? "ליטר" : 'ק"ג'}` : `${v} גרם/מ"ל`) : ""; };
      const group = (it, li) => `<fieldset class=pk-item><legend>${esc(it.text)}${it.spread > 0.15 ? ` <small>· הפרש מחיר עד ${Math.round(it.spread * 100)}%</small>` : ""}</legend>
        ${it.r.cands.slice(0, many ? 4 : 6).map((pi, j) => `<label class=pk-opt><input type=radio name=pk${li} value=${pi}${j === 0 ? " checked" : ""} data-default="${j === 0 ? 1 : 0}">
          <span><b>${esc(dn(PRODUCTS[pi][1]))}</b><small>${[PRODUCTS[pi][4], sz(pi)].filter(Boolean).map(esc).join(" · ")}${PRODUCTS[pi][4] || sz(pi) ? " · " : ""}${it.r.med.get(pi) ? `בערך ${money(it.r.med.get(pi))} · ` : ""}נמכר ב-${CH(pi)} ${CH(pi) === 1 ? "רשת" : "רשתות"} · ב-${it.r.avail.get(pi) || 0} סניפים באזור${exclusive(pi) ? " · <i>מוצר של רשת אחת</i>" : ""}</small></span></label>`).join("")}</fieldset>`;
      const all = [...real, ...auto];
      dlg.querySelector(".pk-count").textContent = `${real.length} ${real.length === 1 ? "שורה" : "שורות"} לבחירה${auto.length ? ` · ${auto.length} נבחרו אוטומטית` : ""}`;
      dlg.querySelector(".pk-body").innerHTML = real.map((it, li) => group(it, li)).join("")
        + (auto.length ? `<details class=pk-auto><summary>נבחרו אוטומטית (${auto.length}) - האפשרויות כמעט זהות במחיר ובגודל. לבדיקה</summary>${auto.map((it, j) => group(it, real.length + j)).join("")}</details>` : "");
      const opener = document.activeElement && document.activeElement !== document.body ? document.activeElement : $("go");
      const finish = (ok, defaults) => {
        if (dlg.open) dlg.close();
        // focus back where it was (the button is enabled again by then), or to the results
        setTimeout(() => { const t = ok ? $("out") : opener; if (t && t.focus) t.focus({ preventScroll: !ok }); }, 60);
        if (!ok) return done(null);
        const m = new Map(), keep = $("pk-save").checked;
        all.forEach((it, li) => {
          const inp = dlg.querySelector(defaults ? `input[name=pk${li}][data-default="1"]` : `input[name=pk${li}]:checked`);
          const v = +inp.value; m.set(it, v); if (keep && real.includes(it)) saveChoice(it, v);
        });
        done(m);
      };
      $("pk-ok").onclick = () => finish(true, false);
      $("pk-all").onclick = () => finish(true, true);
      $("pk-cancel").onclick = () => finish(false);
      dlg.oncancel = (e) => { e.preventDefault(); finish(false); };
      dlg.onkeydown = (e) => {  // a real modal: Tab / Shift+Tab stay inside the dialog
        if (e.key !== "Tab") return;
        const f = [...dlg.querySelectorAll("button,input,select,textarea,summary,a[href],[tabindex='0']")].filter((x) => !x.disabled && x.offsetParent !== null);
        if (!f.length) return;
        const i = f.indexOf(document.activeElement), n = e.shiftKey ? (i <= 0 ? f.length - 1 : i - 1) : (i === f.length - 1 || i < 0 ? 0 : i + 1);
        e.preventDefault(); f[n].focus();
      };
      dlg.showModal();
      const first = dlg.querySelector("input:checked"); if (first) first.focus();
    });
  }

  // every branch in the price data within the distance (all chains, no cap), the delivery services, and branches with no
  // location in the chosen locality (listed apart). Kept loaded: a smaller distance later is only a filter.
  async function loadStores(home, radius, town) {
    await ensureTiles(home.xy, radius);
    const conv = showConv();
    let chosen = STORES.map((st) => ({ ...st, i: REFKEY.get(st.ref), km: st.kind === "delivery" ? 0 : st.la == null ? null : km(home.xy, [st.la, st.lo]) }))
      .filter((st) => !/ליקוט|\bBE\d*\b/i.test(st.name))  // picking centres, beauty branches: not shops
      .filter((st) => conv || st.kind !== "convenience")
      .filter((st) => st.kind === "delivery" || (st.km != null ? st.km <= radius : !!town && L(st.addr || "").includes(town)))
      .map((st) => (st.km == null ? { ...st, unknown: true } : st))
      .sort((a, b) => (a.kind === "delivery") - (b.kind === "delivery") || (a.km ?? 1e9) - (b.km ?? 1e9));
    // the nearest MAX_BRANCHES branches (located ones); delivery services and unknown-location branches always
    const located = chosen.filter((st) => st.kind !== "delivery" && !st.unknown);
    const capped = located.length > MAX_BRANCHES ? { shown: MAX_BRANCHES, total: located.length } : null;
    if (capped) { const keep = new Set(located.slice(0, MAX_BRANCHES)); chosen = chosen.filter((st) => st.kind === "delivery" || st.unknown || keep.has(st)); }
    const toLoad = chosen.filter((st) => !fileCache.has(st.i)).length;
    if (toLoad > 40) $("out").innerHTML = `<div class=notice role=status>טוען מחירים מ-${toLoad} סניפים…${toLoad > 200 ? " (מרחק גדול באזור צפוף - זה עלול לקחת כמה שניות)" : ""}</div>`;
    const rows = await Promise.all(chosen.map((st) => { if (!fileCache.has(st.i)) fileCache.set(st.i, branchPrices(st)); return fileCache.get(st.i); }));
    await ensureCatalog();
    // product -> [store, price, store, price...]: looked up when the search asks for a product (binary search in each
    // branch's sorted list), cached - no up-front pass over every price of every branch
    const memo = new Map();
    const byProduct = { get: (pi) => { let a = memo.get(pi); if (a) return a; a = [];
      for (let si = 0; si < rows.length; si++) { const ids = rows[si].ids; let lo = 0, hi = ids.length - 1;
        while (lo <= hi) { const m = (lo + hi) >> 1, v = ids[m]; if (v === pi) { a.push(si, rows[si].pr[m] / 100); break; } if (v < pi) lo = m + 1; else hi = m - 1; } }
      memo.set(pi, a); return a; } };
    DATA = { stores: chosen, s: rows, byProduct, radius, town, conv, capped };
  }
  // a failure the user can act on, in Hebrew
  function showError(e) {
    const net = e instanceof TypeError || /data\/|Failed to fetch|NetworkError|\b(404|500|502|503)\b/.test(String(e && e.message));
    $("out").innerHTML = `<div class=notice role=alert>${net ? "לא הצלחנו לטעון את נתוני המחירים. בדקו את החיבור לאינטרנט ונסו שוב."
      : `משהו השתבש (${esc(String(e && e.message || e))}). נסו שוב, ואם זה חוזר - כתבו לנו מה חיפשתם.`}</div>`;
  }

  async function search() {
    if (!MAN) { $("out").innerHTML = `<div class=notice role=alert>נתוני המחירים עדיין לא נטענו. רעננו את העמוד ונסו שוב.</div>`; return; }
    const p = GEO ? null : place();
    if (!p && !GEO) { $("out").innerHTML = `<div class=notice>בחרו יישוב מהרשימה (או "השתמשו במיקום הנוכחי שלי").</div>`; $("city").focus(); return; }
    if (p && $("street").value.trim() && !STREETS.some((x) => L(x) === L($("street").value))) { $("out").innerHTML = `<div class=notice>בחרו רחוב מהרשימה (או השאירו ריק).</div>`; return; }
    const lines = $("q").value.split(/\n|,(?!\d)|(?<!\d),/).map((l) => l.trim()).filter(Boolean);
    if (!lines.length) { $("out").innerHTML = `<div class=notice>כתבו לפחות מוצר אחד.</div>`; return; }
    const radius = +$("rad").value;
    $("out").innerHTML = `<div class=notice role=status>${catalog ? "מחפש…" : "טוען את קטלוג המוצרים (רק בפעם הראשונה)…"}</div>`;
    const t0 = performance.now(), PH = {}, ph = (k) => { PH[k] = Math.round(performance.now() - t0); if (/[?&]qa\b/.test(location.search)) window.__ph = PH; };
    const home = { ...(GEO ? { xy: GEO.xy, label: "המיקום הנוכחי שלך" } : await homePoint(p)), radius };
    ph("home");
    // a long list ends up reading nearly every product shard: start them now, alongside the key files
    if (lines.length > 40) ensureCatalog().then(() => ensureRows(MAN.shards.map((_, s) => s * MAN.shard_n), "low")).catch(() => {});  // low: the key files first
    await Promise.all([loadStores(home, radius, p ? L(p.n) : null).then(() => ph("stores")), ensureKeys(listKeys(lines.join(" "))).then(() => ph("keys"))]);
    vocab(); ph("vocab");
    NEED_BOTH.clear();
    let parsed = lines.map(parseLine);
    if (NEED_BOTH.size) { await ensureRows([...NEED_BOTH].flatMap((k) => [...KMAP.get(k).ids])); NEED_BOTH.clear(); parsed = lines.map(parseLine); }
    const wrong = parsed.filter((it) => it.bad);
    // the same line twice: one line, twice the amount
    const seenLine = new Map(), good = [];
    parsed.filter((it) => !it.bad).forEach((it) => {
      const k = [it.q.join(" "), it.pct, it.amt, it.qty, it.kg].join("|"), m = seenLine.get(k);
      if (m) m.mult = (m.mult || 1) + 1; else { seenLine.set(k, it); good.push(it); }
    });
    ph("parse");
    const dups = good.filter((it) => it.mult > 1);
    dups.forEach((it) => { it.text = `${it.text} (×${it.mult})`; });
    const latin = wrong.some((it) => /[a-z]/i.test(it.text));
    const english = good.filter((it) => /[a-z]/i.test(it.text) && !/[א-ת]/.test(it.text));
    const wrongBox = (wrong.length ? `<div class=notice>המלל שגוי: ${wrong.map((it) => `"${esc(it.text)}"`).join(", ")} - לא זוהה מוצר כזה. בדקו את הכתיב${latin ? " (וכתבו את שם המוצר בעברית)" : ""} ונסו שוב.</div>` : "")
      + (dups.length ? `<div class=notice>שורות כפולות אוחדו: ${dups.map((it) => esc(it.text)).join(", ")}.</div>` : "")
      + (english.length ? `<div class=notice>שורות באנגלית: ${english.map((it) => `"${esc(it.text)}"`).join(", ")} - שמות המוצרים בקבצי הרשתות כתובים בעברית, ולכן ייתכן שנמצא מוצר אחר. מומלץ לכתוב בעברית.</div>` : "");
    if (!good.length) { $("out").innerHTML = wrongBox; return; }
    // the buckets of the parsed words, of earlier choices and of known reference products
    const more = new Set();
    good.forEach((it) => { [...it.q, ...(it.alt || [])].forEach((w) => { if (w.length >= 2) more.add(w.slice(0, 3)); });
      try { const c = (localStorage.getItem(choiceKey(it)) || "").split("	")[1]; if (c) more.add(c); } catch {}
      const r = REFS.get(it.q.join(" ") + "|" + (it.pct ?? "")); if (r !== undefined && REFKEYS.has(r)) more.add(REFKEYS.get(r)); });
    await ensureKeys(more); ph("keys2");
    await ensureRows(needRows(good)); ph("rows");  // head-first: the products whose name starts with each item's first word
    try { localStorage.setItem("lastxy", JSON.stringify(home.xy)); } catch {}
    // saved choices are stored by barcode: the code file of each one's head block (only when a choice exists)
    const chosenIds = good.flatMap((it) => { const cw = choiceWord(it), ce = cw && KMAP.get(cw); return ce ? [ce.hs, ce.hs + ce.hn - 1] : []; });
    if (chosenIds.length) { await ensureCodes(chosenIds); }
    const solveIt = (it) => { const c = loadChoice(it); return { ...it, r: solve(it, c), chosen: c !== undefined }; };
    let solved = good.map(solveIt); ph("solve");
    const full = solved.filter((it) => !it.chosen && needFull(it));  // no head product fits: all its candidates
    if (full.length) {
      await ensureRows(full.flatMap((it) => [...seedIds(it.q), ...seedIds(it.alt)]));
      solved = solved.map((it) => (full.includes(it) ? solveIt(it) : it));
      ph("full:" + full.length);
    }
    // several different products for a line (and no earlier choice): ask, don't guess
    const ask = solved.filter((it) => !it.chosen && !it.r.known && it.r.ref != null && !it.r.weighted && it.r.cands.length > 1);
    // rows whose options really differ (price spread > 15% or different sizes) are asked, the biggest difference first;
    // near-identical ones are taken with the suggestion and listed (collapsed) for review
    ask.forEach((it) => {
      const c = it.r.cands.slice(0, 6), m = c.map((pi) => it.r.med.get(pi)).filter((v) => v > 0);
      const sizes = new Set(c.map((pi) => amount(PRODUCTS[pi][1])).filter(Boolean));
      it.spread = m.length > 1 ? (Math.max(...m) - Math.min(...m)) / Math.min(...m) : 0;
      it.meaningful = it.spread > 0.15 || sizes.size > 1;
    });
    const real = ask.filter((it) => it.meaningful).sort((x, y) => y.spread - x.spread), auto = ask.filter((it) => !it.meaningful);
    let picked = new Map(auto.map((it) => [it, it.r.ref]));
    ph("ask:" + real.length + "/" + auto.length);
    if (/[?&]qa\b/.test(location.search)) {  // speed check: the files this search loaded, by kind
      const T0 = performance.timeOrigin + t0, res = {};
      performance.getEntriesByType("resource").filter((e) => performance.timeOrigin + e.startTime >= T0 - 5 && /\/d\//.test(e.name)).forEach((e) => {
        const k = (e.name.match(/\/d\/([a-z]+)\//) || [, "top"])[1], r = res[k] || (res[k] = { n: 0, kb: 0, cached: 0, wait: 0, end: 0 });
        r.n++; r.kb += e.transferSize / 1024; if (!e.transferSize) r.cached++; r.wait += Math.max(0, e.requestStart - e.startTime);
        r.end = Math.max(r.end, Math.round(e.responseEnd - t0)); });
      Object.values(res).forEach((r) => { r.kb = Math.round(r.kb); r.wait = Math.round(r.wait); });
      PH.res = res; window.__ph = PH;
    }
    if (real.length) {
      picked = await askPicker(real, auto);
      if (!picked) { $("out").innerHTML = `<div class=notice>הבחירה בוטלה. אפשר לשנות את הרשימה וללחוץ שוב על "השווה".</div>`; return; }
    }
    solved = solved.map((it) => {
      if (!picked.has(it)) return it;
      const v = picked.get(it), isAuto = auto.includes(it) && v === it.r.ref;
      return { ...it, auto: isAuto, r: v === it.r.ref ? it.r : solve(it, v) };
    });
    render(solved, home);
    if (wrongBox) $("out").insertAdjacentHTML("afterbegin", wrongBox);
  }

  const goLabel = $("go").innerHTML;
  $("go").addEventListener("click", async () => {
    $("go").disabled = true; $("go").textContent = "מחפש…"; $("out").setAttribute("aria-busy", "true");
    try { await search(); } catch (e) { showError(e); }
    $("go").disabled = false; $("go").innerHTML = goLabel; $("out").removeAttribute("aria-busy");
    if (LAST && $("out").querySelector(".cards")) { whereOpen(false); $("results").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" }); }
  });
  $("clear").addEventListener("click", () => { $("q").value = ""; $("out").innerHTML = ""; LAST = null; try { localStorage.removeItem("lastsearch"); } catch {} $("q").focus(); });
  // ---------- app shell: the location chip in the top bar opens / closes the location panel ----------
  function announce(t) { const a = $("announce"); a.textContent = ""; setTimeout(() => { a.textContent = t; }, 50); }
  function locLabel() {
    const p = place(), r = $("rad").value;
    $("loc-label").textContent = GEO ? `המיקום שלי · ${r} ק"מ` : p ? `${p.n} · ${r} ק"מ` : "בחרו מיקום";
  }
  function whereOpen(open) {
    $("where").hidden = !open; $("loc-btn").setAttribute("aria-expanded", open ? "true" : "false");
  }
  $("loc-btn").addEventListener("click", () => {
    const open = $("where").hidden; whereOpen(open);
    if (open) { $("where").scrollIntoView({ block: "nearest" }); ($("city").disabled ? $("geo") : $("city")).focus(); }
  });
  ["change", "input"].forEach((ev) => { $("city").addEventListener(ev, locLabel); $("rad").addEventListener(ev, locLabel); });
  $("geo").addEventListener("click", () => setTimeout(locLabel, 0));
  // ---------- offline: the last search is kept on this phone only, and runs again on the saved data ----------
  function saveLast() {
    if (GEO) return;  // the browser's location is never saved
    try { localStorage.setItem("lastsearch", JSON.stringify({ q: $("q").value, city: $("city").value, street: $("street").value,
      num: $("num").value, at: new Date().toISOString().slice(0, 10), data: MAN && MAN.date })); } catch {}
    try {  // the data files this search used: the service worker keeps them for offline use
      const sw = navigator.serviceWorker && navigator.serviceWorker.controller;
      if (sw) sw.postMessage({ keep: performance.getEntriesByType("resource").map((e) => e.name).filter((u) => u.includes("/d/")) });
    } catch {}
  }
  function offlineBanner(last) {
    const box = $("offline"); box.replaceChildren();
    if (navigator.onLine) return;
    const d = document.createElement("div"); d.className = "offline"; d.setAttribute("role", "status");
    const dh = (x) => String(x || "").split("-").reverse().join(".");
    d.textContent = last ? `אין חיבור לאינטרנט – מוצגות התוצאות האחרונות שנשמרו בטלפון (חיפוש מ-${dh(last.at)}, מחירים מ-${dh(last.data)}).`
      : "אין חיבור לאינטרנט – אפשר להשוות רק על נתונים שכבר נשמרו בטלפון.";
    box.append(d);
  }
  async function restoreOffline() {
    let last = null;
    try { last = JSON.parse(localStorage.getItem("lastsearch") || "null"); } catch {}
    offlineBanner(last);
    if (navigator.onLine || !last || !last.q) return;
    $("q").value = last.q; $("city").value = last.city || ""; $("num").value = last.num || "";
    await cityPicked(); $("street").value = last.street || ""; locLabel();
    $("go").click();
  }
  window.addEventListener("online", () => offlineBanner(null));
  window.addEventListener("offline", () => { let last = null; try { last = JSON.parse(localStorage.getItem("lastsearch") || "null"); } catch {} offlineBanner(last); });
  // installable app + fast repeat visits: the service worker (sw.js) keeps the app and the hashed data files
  if ("serviceWorker" in navigator && location.protocol !== "file:")
    window.addEventListener("load", () => setTimeout(() => navigator.serviceWorker.register("sw.js").catch(() => {}), 4000));
  init().then(() => { locLabel(); if (!navigator.onLine) restoreOffline(); });
})();
</script>
'''


def app_js():
    """The page's script (SEARCH_JS without its tags), served as site/app.js - CSP: no inline scripts."""
    js = SEARCH_JS.replace("/*NORM_JS*/", NORM_JS).replace("/*DISPLAY_JS*/", display_name.JS).strip()   # site-v2: the shared normalizer (family/norm.js) inlined
    assert js.startswith("<script>") and js.endswith("</script>")
    return js[len("<script>"):-len("</script>")].strip() + "\n"


def write_assets():
    """site/app.js + site/lib/leaflet/ (self-hosted, byte-identical to the cdnjs release) + the installable-app files:
    manifest.webmanifest, icons/ (generated), sw.js (service worker)."""
    import shutil
    import pwa
    (SITE / "app.js").write_text(app_js(), encoding="utf-8", newline="\n")
    pwa.write(SITE, app_version())
    lib = SITE / "lib" / "leaflet"
    lib.mkdir(parents=True, exist_ok=True)
    for f in (ROOT / "family" / "static" / "leaflet").glob("*"):
        shutil.copyfile(f, lib / f.name)


def app_version():
    import hashlib
    return hashlib.sha256(app_js().encode("utf-8")).hexdigest()[:10]


def render(jobs, titles, stamp):
    e = html.escape
    APP_VERSION = app_version()
    try:  # the Kaggle credit appears only on days the published data contains Kaggle-sourced branches
        import integrity
        credit = integrity.kaggle_credit(json.loads((SITE / "data" / "stores.json").read_text(encoding="utf-8")).get("stores"))
    except (OSError, ValueError, ImportError):
        credit = ""
    try:  # the freshness notice is in the page from the start (the script shows the same lines): nothing moves
        lines = json.loads((SITE / "data" / "health.json").read_text(encoding="utf-8")).get("notice") or []
    except (OSError, ValueError):
        lines = []
    notice = f'<div class=notice role=status>{"<br>".join(e(str(x)) for x in lines)}</div>' if lines else ""
    stores_all = (jobs[0]["result"].get("stores") or []) if jobs else []
    medal = {n: f"<span class=medal>{n}</span>" for n in (1, 2, 3)}
    trophy = '<svg class=ic aria-hidden=true focusable=false><use href="#i-trophy"/></svg>'
    sections, tabs = [], []
    for n, (job, title) in enumerate(zip(jobs, titles), start=1):
        r = job["result"]
        w = r.get("winner") or {}
        dates = sorted({f["date"] for f in job["price_freshness"].values() if f.get("date")})
        date_txt = ", ".join(datetime.strptime(d, "%Y-%m-%d").strftime("%d.%m") for d in dates) or "—"
        stores = [s for s in r.get("stores") or [] if s.get("kind") != "convenience"]
        conv = [s for s in r.get("stores") or [] if s.get("kind") == "convenience"]
        same = [s for s in stores if s["store"] != w.get("store") and s.get("items_found") == w.get("items_found")
                and isinstance(s.get("total_ils"), (int, float))]
        nxt = min(same, key=lambda s: s["total_ils"]) if same else None
        saving = (nxt["total_ils"] - w["total_ils"]) if nxt and isinstance(w.get("total_ils"), (int, float)) else None
        winner_row = next((s for s in stores if s["store"] == w.get("store")), {})

        def store_row(rank, s):
            best = s["store"] == w.get("store")
            where = "🚚 משלוח עד הבית" if s.get("kind") == "delivery" else f'📍 {"≈ " if s.get("approx_location") else ""}{km(s.get("distance_km"))}'
            found = f'{s.get("items_found")}/{s.get("items_total")} מוצרים'
            subs = f' · {s["substitutes"]} תחליפים' if s.get("substitutes") else ""
            full = s.get("items_found") == s.get("items_total")
            return (f'<li class="row{" best" if best else ""}"><span class=rank>{medal.get(rank, rank)}</span>'
                    f'<span class=who><b>{e(s["store"])}</b><small>{where}</small></span>'
                    f'<span class=price><b>{money(s.get("total_ils"))}</b>'
                    f'<small class="{"ok" if full else "partial"}">{found}{subs}</small></span></li>')

        ranking = "".join(store_row(i, s) for i, s in enumerate(stores, start=1))
        conv_rows = "".join(store_row(i, s) for i, s in enumerate(conv, start=1))
        products = []
        for it in r.get("items") or []:
            picks = [p for p in it.get("picks") or [] if isinstance(p.get("line_total_ils"), (int, float))
                     and any(s["store"] == p["store"] for s in stores)]
            best = min(picks, key=lambda p: p["line_total_ils"]) if picks else None
            mine = next((p for p in it.get("picks") or [] if p["store"] == w.get("store")), None)
            here = (f'<span>{e(display_name.clean(mine["product"]))}{" <i>תחליף</i>" if mine.get("substitute") else ""}</span>'
                    f'<b>{money(mine["line_total_ils"])}</b>') if mine and mine.get("product") else '<span class=muted>לא נמצא בחנות הזולה</span><b>—</b>'
            cheap = (f'הכי זול: {e(best["store"])} · {money(best["line_total_ils"])}' if best else "לא נמצא באף חנות")
            products.append(f'<li class=prod><div class=pname>{e(it["requested"])}</div><div class=pline>{here}</div>'
                            f'<div class=pcheap>{cheap}</div></li>')
        notes = "".join(f"<li>{e(a)}</li>" for a in r.get("assumptions") or [])
        where_w = ("משלוח עד הבית · לפני דמי משלוח" if w.get("kind") == "delivery"
                   else f'{e(winner_row.get("address") or "")} · {km(w.get("distance_km"))}')
        tabs.append(f'<a href="#list{n}" class=tab>{e(title)}</a>')
        sections.append(f"""
<section class=list id=list{n}>
  <div class=list-head><h2>{e(title)}</h2><span class=pill>מחירים מ-{e(date_txt)}</span></div>
  <div class=hero>
    <div class=hero-tag>{trophy} הסל הכי זול</div>
    <div class=hero-store>{e(w.get("store") or "—")}</div>
    <div class=hero-where>{where_w}</div>
    <div class=hero-total>{money(w.get("total_ils"))}</div>
    <div class=chips>
      <span class=chip>✔ {w.get("items_found", "")} מתוך {w.get("items_total", "")} מוצרים</span>
      {f'<span class=chip>↺ {w["substitutes"]} תחליפים</span>' if w.get("substitutes") else ""}
      {f'<span class="chip good">חוסך {money(saving)} לעומת {e(nxt["store"])}</span>' if saving and saving > 0 else ""}
    </div>
  </div>
  <h3>דירוג החנויות</h3>
  <ol class=ranking>{ranking}</ol>
  {f'<details class=more><summary>חנויות נוחות (סל חלקי)</summary><ol class=ranking>{conv_rows}</ol></details>' if conv_rows else ""}
  <details class=more><summary>מה קונים בחנות הזולה ({len(products)} מוצרים)</summary><ul class=products>{"".join(products)}</ul></details>
  <details class=more><summary>הערות והסברים</summary><ul class=notes>{notes}</ul></details>
  <div class=downloads><a class=btn href="list{n}-compare.xlsx" download>⬇ השוואת חנויות (אקסל)</a>
    <a class=btn href="list{n}-items.xlsx" download>⬇ כל המוצרים (אקסל)</a></div>
</section>""")
    return f"""<!doctype html><html lang=he dir=rtl><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><meta name=robots content="noindex,nofollow">
<meta name=theme-color content="#0d7a5c" media="(prefers-color-scheme: light)"><meta name=theme-color content="#0e1311" media="(prefers-color-scheme: dark)">
<title>איפה הכי זול לקנות</title><link rel=manifest href="manifest.webmanifest"><link rel=apple-touch-icon href="icons/icon-192.png">
<meta name=color-scheme content="light dark">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https://tile.openstreetmap.org; connect-src 'self' https://nominatim.openstreetmap.org; font-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; upgrade-insecure-requests">
<link rel=icon href="icons/icon.svg" type="image/svg+xml">
<style>{PAGE_CSS}</style></head><body>{ICON_SPRITE}<a class=skip href="#q">דילוג לרשימת הקניות</a>
<header class=topbar><div class=bar>
  <div class=brand><span class=logo aria-hidden=true><svg class=ic aria-hidden=true focusable=false><use href="#i-cart"/></svg></span><h1>איפה הכי זול לקנות?</h1></div>
  <button type=button id=loc-btn class=locchip aria-expanded=true aria-controls=where><svg class=ic aria-hidden=true focusable=false><use href="#i-pin"/></svg><span id=loc-label>בחרו מיקום</span><span class=sr-only> – שינוי מיקום</span></button>
</div></header>
<main id=main>
<p class=intro>עודכן {e(stamp)} · מחירי מדף (בלי מבצעים ומחירי מועדון)</p>
<div id=databanner></div><div id=freshness>{notice}</div><div id=offline></div>
<section id=where class=panel aria-labelledby=where-title>
  <h2 id=where-title><svg class=ic aria-hidden=true focusable=false><use href="#i-pin"/></svg>איפה קונים?</h2>
  <div class=addr>
    <div class="wide geo-row"><button type=button id=geo class="btn small" aria-pressed=false><svg class=ic aria-hidden=true focusable=false><use href="#i-locate"/></svg>השתמשו במיקום הנוכחי שלי</button><span id=geo-status class=fine role=status></span></div>
    <label class="ac wide" for=city>עיר / יישוב / אזור<input id=city role=combobox aria-autocomplete=list aria-expanded=false aria-controls=city-list autocomplete=off autocorrect=off spellcheck=false placeholder="התחילו להקליד ובחרו מהרשימה"><div id=city-list class=ac-list role=listbox aria-label="יישובים" hidden></div></label>
    <label class="ac wide" for=street>רחוב (לא חובה)<input id=street role=combobox aria-autocomplete=list aria-expanded=false aria-controls=street-list autocomplete=off autocorrect=off spellcheck=false disabled placeholder="בחרו יישוב קודם"><div id=street-list class=ac-list role=listbox aria-label="רחובות" hidden></div></label>
    <label for=num>מספר בית<input id=num inputmode=numeric maxlength=5 placeholder="לא חובה"></label>
    <label for=rad>מרחק מקסימלי<select id=rad><option value=2>2 ק"מ</option><option value=5 selected>5 ק"מ</option><option value=10>10 ק"מ</option><option value=20>20 ק"מ</option></select></label>
    <label class="wide conv"><input type=checkbox id=conv> הצג גם חנויות נוחות (חנויות של תחנות דלק וכדומה)</label>
  </div>
</section>
<section id=search class=panel aria-labelledby=search-title>
  <div class=list-head><h2 id=search-title><svg class=ic aria-hidden=true focusable=false><use href="#i-list"/></svg><label for=q>מה קונים?</label></h2><span class=pill id=datapill>טוען נתונים…</span></div>
  <p class=hint id=q-hint>מוצר בכל שורה, אפשר עם כמות: "10 מלפפונים", "חלב 2".</p>
  <textarea id=q rows=7 aria-describedby=q-hint placeholder="חלב 3%&#10;10 מלפפונים&#10;במבה&#10;קפה טורקי"></textarea>
</section>
<section id=results aria-labelledby=res-title>
  <h2 id=res-title class=sr-only>תוצאות ההשוואה</h2>
  <fieldset class=segmented><legend>איך קונים?</legend>
    <label><input type=radio name=mode value=both checked><svg class=ic aria-hidden=true focusable=false><use href="#i-scale"/></svg>גם וגם</label>
    <label><input type=radio name=mode value=store><svg class=ic aria-hidden=true focusable=false><use href="#i-car"/></svg>בחנות</label>
    <label><input type=radio name=mode value=delivery><svg class=ic aria-hidden=true focusable=false><use href="#i-truck"/></svg>משלוח</label></fieldset>
  <div id=out tabindex=-1></div>
</section>
<p id=announce class=sr-only aria-live=polite></p>
  <dialog id=picker aria-labelledby=pk-title>
    <h2 id=pk-title>התכוונת ל...?</h2>
    <p class=hint>לכמה שורות מתאימים כמה מוצרים שונים. בחרו את המוצר שהתכוונתם אליו (מסומן מראש: הנמכר בהכי הרבה רשתות).</p>
    <p class=pk-count></p>
    <div class=pk-body></div>
    <label class=pk-save><input type=checkbox id=pk-save checked> לזכור את הבחירות בטלפון הזה</label>
    <div class=actions><button id=pk-all class="btn primary" type=button>קבל את כל ההצעות</button><button id=pk-ok class=btn type=button>השוו עם הבחירות שלי</button><button id=pk-cancel class=btn type=button>ביטול</button></div>
  </dialog>
</section>
<details class="panel how"><summary><svg class=ic aria-hidden=true focusable=false><use href="#i-info"/></svg>איך ההשוואה עובדת</summary><ul>
  <li><b>סוג המחיר:</b> מחיר מדף, בלי מבצעים ומחירי מועדון. תאריך המחירים מופיע בתוצאות.</li>
  <li><b>התאמה לפי ברקוד:</b> כל מוצר מושווה לפי הברקוד שלו בכל החנויות. מוצר שנמכר רק ברשת אחת (מותג פרטי או קוד פנימי של הרשת) לא משמש בסיס להשוואה, כדי שלא ייתן לרשת אחת יתרון לא הוגן.</li>
  <li><b>תחליף:</b> כשבחנות אין את אותו ברקוד, נלקח מוצר מאותו סוג ובגודל דומה, ומסומן "תחליף". מותג פרטי של רשת לא משמש תחליף. פירות וירקות מושווים לפי שם ומשקל; ירק שנמכר בלי משקל נספר כ-150 גרם ליחידה.</li>
  <li><b>מוצר חסר:</b> מסומן "חסר" ליד החנות. החנויות מדורגות קודם לפי מספר המוצרים שנמצאו, וההשוואה ביניהן נעשית רק על המוצרים שיש בכולן (הסל המשותף); הסכום המלא מוצג בנפרד.</li>
  <li><b>שלוש דרכים לקנות:</b> "🚗 אני נוסע לחנות" - רק חנויות, בלי דמי משלוח, עם מרחק, זמן נסיעה וניווט. "🚚 משלוח" - רק רשתות שמוכרות באינטרנט, עם דמי משלוח, בלי זמן נסיעה. "⚖️ גם וגם" (ברירת המחדל) - החנות הכי זולה מול המשלוח הכי זול, זה לצד זה, על המוצרים שיש בשניהם; המומלץ הוא המחיר הסופי הנמוך יותר (מוצרים + דמי משלוח). לזמן שלכם לא ניתן ערך כספי - מופיעה שורה אחת: בכמה המשלוח יקר או זול, וכמה נסיעה הוא חוסך.</li>
  <li><b>מרחק:</b> המרחק לא משנה את הדירוג - הוא רק מסנן. נכללים כל הסניפים בנתונים (מכל הרשתות, בלי הגבלת מספר) עד המרחק המקסימלי שבחרתם, בקו אוויר מהכתובת או מהמיקום הנוכחי. ההמלצה היא האפשרות הזולה ביותר על הסל המשותף. שינוי המרחק או הדרך לקנות מעדכן את התוצאות בלי חיפוש חדש.</li>
  <li><b>זמן נסיעה:</b> הערכה גסה בלבד: המרחק בקו אוויר × 1.4 (הכבישים לא ישרים), במהירות ממוצעת של 30 קמ"ש. לזמן אמיתי - כפתורי Waze / Google Maps. כשהחנות הזולה רחוקה יותר מחנות אחרת בכרטיסים, מופיעה שורה אחת: בכמה היא זולה ובכמה דקות היא רחוקה יותר. ההחלטה שלכם.</li>
  <li><b>דמי משלוח:</b> ₪30 משוערים לכל רשת (המחיר האמיתי משתנה לפי הרשת, הסל והאזור). רשתות עם משלוח (רשימה שנבדקה ידנית, ייתכן שלא מלאה): שופרסל, רמי לוי, קרפור, ויקטורי, טיב טעם, חצי חינם, יוחננוף, קשת טעמים. בשופרסל ובטיב טעם מוצגים מחירי אתר המשלוחים עצמו; בשאר הרשתות מוצגים מחירי הסניף הקרוב של הרשת (עד המרחק שבחרתם) - באתר ההזמנות המחיר עשוי להיות שונה. יש לוודא באתר הרשת שמגיעים לכתובת.</li>
  <li><b>מיקום החנויות:</b> הכתובת של כל סניף אותרה פעם אחת על המפה. סניף שהרחוב שלו לא אותר מוצב במרכז היישוב ומסומן ≈. סניף בלי מיקום בכלל מופיע בנפרד תחת "מיקום לא ידוע", ולא נכלל בסינון לפי מרחק.</li>
{credit}  <li><b>מוצרים בפיקוח:</b> המחירים המרביים הרשמיים נבדקים כל יום. מחיר בחנות שגבוה מהמחיר המרבי (או מהמחיר היחסי לאריזה אחרת של ביצים, חלב, גבינות, אשל, גיל ושמנת) מסומן "⚠ מעל המחיר המפוקח" - זה יכול להיות טעות בקובץ או מחיר גבוה באמת.</li>
  <li><b>מחיר חריג:</b> מוצר שהמחיר החציוני שלו ברשת אחת גבוה פי 3 ויותר מברשת אחרת (ובפער של יותר מ-₪5) מסומן "⚠ מחיר חריג – כדאי לוודא", ולא נכלל בהשוואה ובחישוב החיסכון. קודי תוצרת כלליים (7290000…) מושווים רק כשגם אופן המכירה זהה (לפי ק"ג או ליחידה).</li>
  <li><b>חנויות נוחות</b> (בתחנות דלק וכדומה) מוסתרות כברירת מחדל - אפשר להציג אותן. באזור צפוף נטענים 150 הסניפים הקרובים.</li>
  <li><b>עדכניות:</b> כשהמחירים בני יותר מ-3 ימים מופיעה הודעה צהובה, ויותר מ-7 ימים - אדומה. רשת שהמחירים שלה ישנים ב-3 ימים ויותר מהרשת העדכנית ביותר לא נכללת בהמלצה. כשהחנויות בהשוואה מתאריכים שונים (פער של יותר מיומיים) זה כתוב בתוצאה.</li>
  <li><b>המיקום שלך:</b> "השתמשו במיקום הנוכחי שלי" משמש רק לחיפוש הזה, בתוך הדפדפן - לא נשמר ולא נשלח אלינו.</li>
  <li><b>בלי אינטרנט:</b> אפשר להתקין את העמוד כאפליקציה. החיפוש האחרון (הרשימה והיישוב) נשמר רק בטלפון שלכם, כדי שאפשר יהיה לראות את התוצאות האחרונות גם בלי חיבור - עם תאריך המחירים. "ניקוי" מוחק אותו.</li>
  <li><b>בחירת מוצר:</b> כשמילה מתאימה לכמה מוצרים שונים נשאל "התכוונת ל...?". הבחירה נשמרת רק בטלפון שלכם, ואפשר לשנות אותה בפירוט לפי מוצר.</li>
  <li><b>פירוט:</b> בכל מוצר רואים איזה מוצר בדיוק נלקח בכל חנות, עם הברקוד שלו.</li>
</ul><div id=health-table></div></details>
{("<h2 class=section-title><svg class=ic aria-hidden=true focusable=false><use href='#i-list'/></svg> הרשימות השמורות</h2>" + (f'<nav class=tabs>{"".join(tabs)}</nav>' if len(tabs) > 1 else "") + "".join(sections)) if sections else ""}
<footer>הסל הכי זול = הסכום הנמוך ביותר לכל המוצרים יחד, מבין החנויות שיש בהן הכי הרבה מהמוצרים (כולל תחליפים).</footer>
</main>
<nav class=actionbar aria-label="פעולות"><div class=in><button id=clear class=btn type=button>ניקוי</button>
  <button id=go class="btn primary" type=button><svg class=ic aria-hidden=true focusable=false><use href="#i-search"/></svg>השווה</button></div></nav>
<script src="app.js?v={APP_VERSION}"></script>
</body></html>"""


def build_prices(jobs):
    """prices.json for the page's free search: every store compared for the lists (near home, all chains)
    with all its products. Real barcodes are shared across chains; chain-internal codes stay per chain."""
    today = datetime.now().strftime("%Y%m%d")
    stores, seen = [], set()
    for job in jobs:
        fresh = job["price_freshness"]
        for st in job["result"].get("stores") or []:
            ref = st.get("store_ref")
            if ref and ref not in seen:
                seen.add(ref)
                stores.append((ref, st, fresh.get(ref, {})))
    products, index, per_store, meta, names = [], {}, [], [], []
    for ref, st, f in stores:
        chain, sid = ref.split(":")
        tsv = app.CACHE_DIR / f"{chain}-{sid}-{today}.tsv"
        if not tsv.exists():
            continue
        rows = []
        for r in app._load_tsv(tsv):
            code = r[0].strip()
            key = code if code.isdigit() and len(code) >= 8 else f"{chain}:{code}"
            if key not in index:
                index[key] = len(products)
                products.append([key, r[1].strip(), 1 if r[5] == "1" else 0])
                names.append([])
            names[index[key]].append(r[1].strip())
            rows.append([index[key], round(r[2], 2)])
        per_store.append(rows)
        meta.append({"name": st["store"], "kind": st.get("kind", "store"), "km": st.get("distance_km") or 0,
                     "approx": bool(st.get("approx_location")), "date": f.get("date")})
    # One display name per product: the chains name the same barcode differently ("במבה 80 גרם אסם" /
    # "חטיף במבה קלאסית"); use the first word most chains agree on, then the most detailed such name.
    from collections import Counter
    for i, ns in enumerate(names):
        heads = Counter(n.split()[0] for n in ns if n.split())
        if heads:
            top = heads.most_common(1)[0][0]
            products[i][1] = max((n for n in ns if n.split() and n.split()[0] == top), key=len)
    # The app's reference products (decided on the PC, same barcode in every store): an item typed on the
    # page that was ever searched in the app gets exactly the same product.
    refs = {}
    raw = app._read_json(app.WORK_DIR / "ref_products.json", {})
    for k, v in raw.items():
        name = k.split("|")[0].strip()
        if isinstance(v, dict) and v.get("code") and v["code"] in index and name not in refs:
            refs[name] = index[v["code"]]
    return {"date": datetime.now().strftime("%Y-%m-%d"), "stores": meta, "p": products, "s": per_store, "refs": refs}


def main():
    # The family page always opens blank: no one's saved lists or searches are on it. The saved lists
    # (family/config.json) are computed only with --with-lists, for the owner's own use.
    cfg = load_config() if "--with-lists" in sys.argv else {"lists": []}
    seed_decisions()
    SITE.mkdir(parents=True, exist_ok=True)
    for old in SITE.glob("list*.xlsx"):
        old.unlink()
    jobs, titles = [], []
    for n, entry in enumerate(cfg["lists"], start=1):
        if not QUIET:  # basket names / totals come from the family's private config: never into a public CI log
            print(f"== {entry.get('title', n)}", flush=True)
        job = run_list(entry)
        jobs.append(job)
        titles.append(entry.get("title") or f"רשימה {n}")
        w = job["result"].get("winner") or {}
        if not QUIET:
            print(f"   winner: {w.get('store')} {w.get('total_ils')} ({w.get('items_found')}/{w.get('items_total')})", flush=True)
        for kind in ("compare", "items"):
            _, data = app.export_job({**job, "plan": {**job["plan"], "address": "ליד הבית"}}, kind)
            (SITE / f"list{n}-{kind}.xlsx").write_bytes(data)
    stamp = data_stamp()
    hp = SITE / "data" / "health.json"
    if hp.exists():  # the notice by today's rules and today's (Israel) date - the data may have been built hours ago
        import integrity
        health = json.loads(hp.read_text(encoding="utf-8"))
        health["notice"] = integrity.freshness_notice(health)
        hp.write_text(json.dumps(health, ensure_ascii=False, indent=1), encoding="utf-8")
    # the published data format (site/d): region tiles, chain base lists, small branch files, product shards
    import site_pack
    if (SITE / "data" / "stores.json").exists():
        site_pack.pack(SITE / "data", SITE / "d")
    write_assets()
    (SITE / "index.html").write_bytes(render(jobs, titles, stamp).encode("utf-8"))  # LF, byte-identical to GitHub
    # Run diagnostics (no address): which chains failed and why, readable at <page>/status.txt
    lines = [f"run {stamp}"]
    for job, title in zip(jobs, titles):
        j = app.JOBS.get(job["id"], {})
        cov = job["result"].get("coverage") or {}
        lines += [f"== {title}", f"stores compared: {len(job['result'].get('stores') or [])}",
                  f"chains: {', '.join(cov.get('chains_checked') or [])}",
                  "failed: " + "; ".join(f"{x.get('chain')}: {x.get('reason')}" for x in cov.get("chains_skipped_or_failed") or []),
                  "extra chains (store lists):", str(j.get("extra_stores_log", ""))[-1500:]]
        log = app.WORK_DIR / f"job-{job['id']}.log"
        if log.exists():
            keep = [ln for ln in log.read_text(encoding="utf-8", errors="replace").splitlines()
                    if re.search(r"^(ok|FAIL)\s|warning|stores within|outside the radius|Traceback|Error", ln)]
            lines += ["log:"] + keep[-80:]
    addr = {e["address"] for e in cfg["lists"]}
    text = "\n".join(lines)
    for a in addr:
        text = text.replace(a, "<address>")
    (SITE / "status.txt").write_text(text, encoding="utf-8")
    if "--publish" in sys.argv:  # the PC run: stamp for the page (pushed to the "pages" branch by the .bat)
        (SITE / "stamp.json").write_text(json.dumps({"date": datetime.now().strftime("%Y-%m-%d"), "stamp": stamp,
                                                     "source": os.environ.get("IL_RUNNER", "pc")}, ensure_ascii=False), encoding="utf-8")
    print(f"page: {SITE / 'index.html'}")


if __name__ == "__main__":
    main()
