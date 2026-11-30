"""Privacy check for anything about to be published (the site folder / the Pages artifact).

    python ops/privacy_check.py site        -> exit 1 and a list of problems if any

Fails on: personal files (saved lists, search history, the family config, the local app's picks/queries), logs,
git folders, and anything that looks like a token or a private key inside a text file.
"""
import re
import sys
from pathlib import Path

FORBIDDEN_NAMES = {"lists.json", "history.json", "config.json", "picks.json", "selected_stores.json", ".env",
                   "credentials.json", "settings.local.json", "geocode_ui.json"}
FORBIDDEN_NAME_RE = re.compile(r"(\.log|\.log\.gz|^queries\d*\.json|^job-.*|\.pem|\.key)$", re.I)
SECRET_RE = re.compile(rb"(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
                       rb"|(?<![A-Za-z0-9+/])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9+/=])|xox[abp]-[0-9A-Za-z-]{20,})")
# (a key embedded in a longer base64 run - the branch files' bitmaps - is a chance match, not a secret)
TEXT = {".json", ".html", ".js", ".txt", ".css", ".csv", ".md", ".xml", ".svg", ""}


def scan(folder):
    folder, bad = Path(folder), []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder).as_posix()
        if p.is_dir():
            if p.name == ".git":
                bad.append(f"{rel}: a git folder")
            continue
        if p.name.lower() in FORBIDDEN_NAMES or FORBIDDEN_NAME_RE.search(p.name):
            bad.append(f"{rel}: personal/log file")
            continue
        if p.suffix.lower() in TEXT and p.stat().st_size < 200_000_000:
            m = SECRET_RE.search(p.read_bytes())
            if m:
                bad.append(f"{rel}: looks like a secret ({m.group(0)[:6].decode(errors='replace')}...)")
    return bad


class PrivacyError(RuntimeError):
    pass


def guard(path):
    """Run before EVERY upload (pipeline stores call it inside put_asset - there is no way around it): a site bundle
    (.tar.gz) gets the full check on its contents; any other file is scanned for secrets. Raises PrivacyError."""
    import tarfile
    import tempfile
    path = Path(path)
    if path.name.endswith((".tar.gz", ".tgz")):
        with tempfile.TemporaryDirectory() as d, tarfile.open(path) as t:
            t.extractall(d, filter="data")
            bad = scan(d) if path.name.startswith("site") else [b for b in scan(d) if "secret" in b]
    else:
        m = SECRET_RE.search(path.read_bytes())
        bad = [f"{path.name}: looks like a secret"] if m else []
    if bad:
        raise PrivacyError("upload refused by the privacy check: " + "; ".join(bad[:10]))


if __name__ == "__main__":
    problems = scan(sys.argv[1] if len(sys.argv) > 1 else "site")
    for b in problems:
        print("FAIL", b)
    print("privacy check:", "FAILED" if problems else "OK")
    sys.exit(1 if problems else 0)
