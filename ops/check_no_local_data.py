"""Is any price / history data stored on this machine? (acceptance L1 / L2)

    python ops/check_no_local_data.py            -> lists what it finds (path, size); exit 1 if any
    python ops/check_no_local_data.py --json     -> the same as JSON
    python ops/check_no_local_data.py --tokens   -> also scan for stored tokens (SEC12): the project folder (incl.
        .git/config), the usual credential files, environment variables and the Supermarket* scheduled tasks.
        Prints where + which pattern, never the value. The relay uses Windows Credential Manager (git credential
        fill, in memory) - a token anywhere on disk or in the environment is a finding.

Looks in: the price cache (~/.cache/il-supermarkets or IL_SUPERMARKETS_CACHE), the project's work folder
(.il-supermarket-work: price files, audits, health, controlled prices, geocode caches) and the built site data
(site/data, site/d, site/data.build, site/data.old), plus the temp folder for leftover run folders. Never reports
code, config, or the owner's saved lists (lists.json) and searches (history.json) - those are kept on purpose.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEEP = {"lists.json", "history.json", "config.json", "regions.json", "config.example.json"}
WORK_DATA = (".tsv", ".tsv.gz", ".date", ".src", ".audit", ".parquet", ".xml", ".gz")


def size(p):
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def find():
    found = []
    cache = Path(os.environ.get("IL_SUPERMARKETS_CACHE", Path.home() / ".cache" / "il-supermarkets"))
    if cache.exists() and any(cache.iterdir()):
        found.append(cache)
    work = ROOT / ".il-supermarket-work"
    if work.exists():
        for f in work.iterdir():
            if f.is_file() and f.name not in KEEP and (f.name.endswith(WORK_DATA) or f.name in (
                    "health-last.json", "controlled_prices.json", "carrefour_ids.json", "geocode_ui.json",
                    "geocode_approx.json", "regions-places.json", "regions-streets.json", "osm_shops.json")):
                found.append(f)
    for d in ("data", "d", "data.build", "data.old", "d.build"):
        if (ROOT / "site" / d).exists():
            found.append(ROOT / "site" / d)
    for pat in ("supermarket-run.*", "relay-*", "backfill-*", "perf-*"):
        found += [p for p in Path(tempfile.gettempdir()).glob(pat) if p.is_dir()]
    return [(str(p), size(p)) for p in found]


TOKEN_PATTERNS = {
    "GitHub token": re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"),
    "Google API key": re.compile(r"(?<![A-Za-z0-9+/])AIza[0-9A-Za-z_\-]{35}(?![A-Za-z0-9_\-])"),
    "AWS key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "Kaggle key": re.compile(r'"key"\s*:\s*"[0-9a-f]{32}"'),
    "token in a URL": re.compile(r"https://[^/\s:@]+:[^/\s@]{12,}@github\.com"),
}
SKIP_DIRS = {"objects", "node_modules", "__pycache__", "data", "d", "data.build", "data.old", "lib", "vendor", ".venv", "venv"}
CRED_FILES = [".git-credentials", ".netrc", "_netrc", ".config/gh/hosts.yml", ".kaggle/kaggle.json",
              "AppData/Roaming/GitHub CLI/hosts.yml"]


def persistent_env():
    """{name: value} of the environment that survives a reboot (Windows: user + machine registry), else os.environ -
    the scanning process's own session variables are not stored anywhere."""
    if os.name != "nt":
        return dict(os.environ)
    import winreg
    env = {}
    for hive, path in ((winreg.HKEY_CURRENT_USER, "Environment"),
                       (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(hive, path) as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    n, v, _ = winreg.EnumValue(key, i)
                    env[n] = str(v)
        except OSError:
            pass
    return env


def _scan_text(text, where, out):
    for name, pat in TOKEN_PATTERNS.items():
        if pat.search(text):
            out.append({"where": where, "pattern": name})


def tokens():
    """[{where, pattern}] - stored tokens on this machine (never the value)."""
    out = []
    for dirpath, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            path = Path(dirpath) / f
            try:
                if path.stat().st_size > 2_000_000:
                    continue
                _scan_text(path.read_text(encoding="utf-8", errors="ignore"), str(path), out)
            except OSError:
                pass
    for rel in CRED_FILES:
        f = Path.home() / rel
        if f.exists():
            out.append({"where": str(f), "pattern": "credential file present"})
    docker = Path.home() / ".docker" / "config.json"
    try:
        if any(a.get("auth") for a in (json.loads(docker.read_text(encoding="utf-8")).get("auths") or {}).values()):
            out.append({"where": str(docker), "pattern": "registry password stored in the file"})
    except (OSError, ValueError, AttributeError):
        pass
    for k, v in persistent_env().items():
        if re.search(r"(?i)token|secret|password|api_?key", k) and v.strip():
            out.append({"where": f"environment variable {k}", "pattern": "secret-like name with a value"})
        _scan_text(v, f"environment variable {k}", out)
    if os.name == "nt":
        for task in ("SupermarketRelay", "SupermarketFamilyPage"):
            r = subprocess.run(["schtasks", "/query", "/tn", task, "/xml"], capture_output=True, text=True, errors="replace")
            if r.returncode == 0:
                _scan_text(r.stdout, f"scheduled task {task}", out)
                if re.search(r"(?i)(token|password|secret)=", r.stdout):
                    out.append({"where": f"scheduled task {task}", "pattern": "secret-like argument"})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--tokens", action="store_true", help="also scan for stored tokens (never prints a value)")
    a = ap.parse_args(argv)
    items = find()
    toks = tokens() if a.tokens else []
    if a.json:
        print(json.dumps({"found": [{"path": p, "bytes": b} for p, b in items], "total_bytes": sum(b for _, b in items),
                          **({"tokens": toks} if a.tokens else {})}))
    else:
        for p, b in items:
            print(f"{b / 1e6:10.1f} MB  {p}")
        print(f"{'NO price data on this machine' if not items else f'{len(items)} locations, {sum(b for _, b in items) / 1e6:.1f} MB'}")
        if a.tokens:
            for t in toks:
                print(f"TOKEN?  {t['pattern']}: {t['where']}")
            print("NO stored tokens found (files, credential files, environment, scheduled tasks)" if not toks else f"{len(toks)} token findings")
    return 1 if items or toks else 0


if __name__ == "__main__":
    sys.exit(main())
