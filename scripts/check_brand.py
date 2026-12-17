#!/usr/bin/env python3
"""Brand check: the product is called Fontana; "FreeAI" may only survive in
identifiers that clients and installs rely on (freeai-*, X-FreeAI-*, FREEAI_*,
window.FreeAI, FreeAIControls, ...).

    python scripts/check_brand.py [PATH ...]      # prose "FreeAI" left? exit 1
    python scripts/check_brand.py --identifiers REV
        # exit 1 if an identifier occurs fewer times now than at REV
"""
from __future__ import annotations

import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_PROSE = re.compile(r"(?<![.\w])(?<!X-)(FreeAI(?!\w|\.\w)|FREEAI(?!\w)|FREE\.AI)")
_EXEMPT_LINE = ("formerly FreeAI", "antes FreeAI")
_EXCLUDED = ("docs/superpowers/", "CHANGELOG.md", "scripts/check_brand.py",
             "backend/tests/test_check_brand.py")

_IDENTIFIERS = [
    r"freeai-[a-z0-9-]+", r"X-FreeAI-[A-Za-z-]+", r"FREEAI_[A-Z_]+",
    r"freeai_[a-z_]+", r"window\.FreeAI", r"FreeAIControls", r'"freeai"',
]
_IDENT_RE = re.compile("|".join(_IDENTIFIERS))


def find_hits(text: str) -> list[int]:
    """Line numbers (1-based) where "FreeAI" appears as prose."""
    return [n for n, line in enumerate(text.splitlines(), 1)
            if _PROSE.search(line) and not any(e in line for e in _EXEMPT_LINE)]


def identifier_counts(text: str) -> Counter:
    return Counter(_IDENT_RE.findall(text))


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stdout


def _files(paths: list[str]) -> list[str]:
    out = _git("ls-files", "--cached", "--others", "--exclude-standard", "--", *paths)
    return [f for f in out.splitlines() if f and not f.startswith(_EXCLUDED)]


def check_prose(paths: list[str]) -> int:
    bad = 0
    for f in _files(paths):
        try:
            text = (ROOT / f).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
        lines = text.splitlines()
        for n in find_hits(text):
            print(f"{f}:{n}: {lines[n - 1].strip()[:140]}")
            bad += 1
    print(f"{bad} prose FreeAI mention(s)" if bad else "brand ok")
    return 1 if bad else 0


def _grep_counts(rev: str | None) -> Counter:
    excludes = [f":(exclude){e}" for e in _EXCLUDED]
    args = ["grep", "-o", "-h", "-I", "-E"]
    for p in _IDENTIFIERS:
        args += ["-e", p]
    if rev:
        args.append(rev)
    out = _git(*args, "--", ".", *excludes)
    return Counter(line for line in out.splitlines() if line)


def check_identifiers(rev: str) -> int:
    probe = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
                           cwd=ROOT, capture_output=True, text=True)
    if probe.returncode != 0:
        print(f"unknown revision: {rev}", file=sys.stderr)
        return 2
    before, now = _grep_counts(rev), _grep_counts(None)
    lost = {k: (v, now.get(k, 0)) for k, v in before.items() if now.get(k, 0) < v}
    for k, (b, n) in sorted(lost.items()):
        print(f"LOST {k}: {b} -> {n}")
    gained = {k: now[k] - before.get(k, 0) for k in now if now[k] > before.get(k, 0)}
    for k, d in sorted(gained.items()):
        print(f"added {k}: +{d}")
    print(f"identifiers: {len(lost)} lost" if lost else "identifiers ok")
    return 1 if lost else 0


def main(argv: list[str]) -> int:
    # A Windows console (cp1252) cannot print every character a hit line
    # may hold; replace those instead of crashing mid-report.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if argv[:1] == ["--identifiers"]:
        if len(argv) != 2:
            print("usage: check_brand.py --identifiers REV", file=sys.stderr)
            return 2
        return check_identifiers(argv[1])
    return check_prose(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
