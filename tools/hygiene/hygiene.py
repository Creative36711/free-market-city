#!/usr/bin/env python3
"""Deterministic repository hygiene gate (FMC-D-029).

Why: clutter is paid for in tokens every time an agent reads it, and an "agent
janitor" costs more (it must read files to judge them) than the problem it fixes.
So garbage control here is a *script* plus a *ratchet*:

  * every finding category is computed deterministically (no model judgement);
  * `baseline.json` freezes today's state, so legacy debt never blocks work;
  * a mission/phase fails only when the number of findings GROWS (ratchet);
  * an intentionally kept file is whitelisted in the baseline, not negotiated.

Usage:
    python3 tools/hygiene/hygiene.py --check            # gate: exit 1 on regression
    python3 tools/hygiene/hygiene.py --report           # json findings + summary
    python3 tools/hygiene/hygiene.py --update-baseline  # re-freeze current state
    python3 tools/hygiene/hygiene.py --self-test        # test the gate itself
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = Path(__file__).resolve().parent / "baseline.json"

IGNORED_DIRS = {
    ".git",
    ".arena",
    ".artifacts",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "out",
    "target",
}

TEXT_SUFFIXES = {
    ".md",
    ".json",
    ".py",
    ".yml",
    ".yaml",
    ".txt",
    ".sh",
    ".ps1",
    ".toml",
    ".cfg",
    ".ini",
    ".css",
    ".html",
    ".ts",
    ".js",
}

SCRATCH_PATTERNS = (
    ".bak",
    ".tmp",
    ".orig",
    ".rej",
    ".log",
    ".swp",
    "~",
    ".DS_Store",
    ".pyc",
)

OVERSIZE_BYTES = 512 * 1024
# Declared asset trees hold art references and evidence on purpose; they are the
# project's visual contract, not clutter. They still get a much higher ceiling.
ASSET_DIRS = ("docs/art/references/", "docs/evidence/")
ASSET_MAX_BYTES = 8 * 1024 * 1024
# The scanner itself contains secret-shaped regexes.
SELF_EXEMPT = {"tools/hygiene/hygiene.py"}

# Deliberately narrow: we look for shapes that are never legitimate in this repo.
SECRET_PATTERNS = (
    re.compile(r"sk-nano-[A-Za-z0-9-]{16,}"),
    re.compile(r"sk-or-[A-Za-z0-9-]{16,}"),
    re.compile(r"sk-ant-[A-Za-z0-9-]{16,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b\d{9,10}:AA[A-Za-z0-9_-]{30,}\b"),  # telegram bot token
)

# Docs that exist to be linked from elsewhere; never orphans themselves.
ORPHAN_EXEMPT_NAMES = {"README.md", "INDEX.md", "SKILL.md"}
ORPHAN_SCAN_ROOT = "docs"


def iter_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        parts = set(path.parts)
        if parts & IGNORED_DIRS:
            continue
        out.append(path)
    return sorted(out)


def rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def read_text_safe(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def find_duplicates(root: Path, files: list[Path]) -> list[str]:
    by_hash: dict[str, list[str]] = {}
    for path in files:
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size < 1024:  # tiny files legitimately repeat (empty __init__, license stubs)
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        by_hash.setdefault(digest, []).append(rel(root, path))
    findings: list[str] = []
    for group in by_hash.values():
        if len(group) > 1:
            group = sorted(group)
            findings.extend(group[1:])  # keep the first as canonical, flag the copies
    return sorted(findings)


def find_scratch(root: Path, files: list[Path]) -> list[str]:
    out = []
    for path in files:
        name = path.name
        if name.endswith(SCRATCH_PATTERNS) or name in {".DS_Store"}:
            out.append(rel(root, path))
    return sorted(out)


def find_oversize(root: Path, files: list[Path]) -> list[str]:
    out = []
    for path in files:
        name = rel(root, path)
        limit = ASSET_MAX_BYTES if name.startswith(ASSET_DIRS) else OVERSIZE_BYTES
        try:
            if path.stat().st_size > limit:
                out.append(name)
        except OSError:
            continue
    return sorted(out)


def find_secrets(root: Path, files: list[Path]) -> list[str]:
    out = []
    for path in files:
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if rel(root, path) in SELF_EXEMPT:
            continue
        text = read_text_safe(path)
        if text is None:
            continue
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                out.append(rel(root, path))
                break
    return sorted(out)


def find_invalid_json(root: Path, files: list[Path]) -> list[str]:
    out = []
    for path in files:
        if path.suffix.lower() != ".json":
            continue
        text = read_text_safe(path)
        if text is None:
            continue
        try:
            json.loads(text)
        except json.JSONDecodeError:
            out.append(rel(root, path))
    return sorted(out)


def find_orphan_docs(root: Path, files: list[Path]) -> list[str]:
    """Docs nobody links to are dead weight: they enter context only by accident."""
    docs = [p for p in files if rel(root, p).startswith(f"{ORPHAN_SCAN_ROOT}/")]
    if not docs:
        return []
    corpus: list[tuple[str, str]] = []
    for path in files:
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        text = read_text_safe(path)
        if text is not None:
            corpus.append((rel(root, path), text))
    findings = []
    for doc in docs:
        name = doc.name
        if name in ORPHAN_EXEMPT_NAMES:
            continue
        target = rel(root, doc)
        stem = doc.stem
        referenced = False
        for other, text in corpus:
            if other == target:
                continue
            if target in text or name in text or stem in text:
                referenced = True
                break
        if not referenced:
            findings.append(target)
    return sorted(findings)


CHECKS = {
    "duplicates": find_duplicates,
    "scratch": find_scratch,
    "oversize": find_oversize,
    "secrets": find_secrets,
    "invalid_json": find_invalid_json,
    "orphan_docs": find_orphan_docs,
}


def scan(root: Path) -> dict[str, list[str]]:
    files = iter_files(root)
    return {name: sorted(fn(root, files)) for name, fn in CHECKS.items()}


def load_baseline(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "frozen_at": None, "allow": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def diff_against_baseline(findings: dict[str, list[str]], baseline: dict[str, Any]) -> dict[str, Any]:
    allow = baseline.get("allow") or {}
    regressions: dict[str, list[str]] = {}
    resolved: dict[str, list[str]] = {}
    for category, items in findings.items():
        allowed = set(allow.get(category) or [])
        new = sorted(set(items) - allowed)
        fixed = sorted(allowed - set(items))
        if new:
            regressions[category] = new
        if fixed:
            resolved[category] = fixed
    return {"regressions": regressions, "resolved": resolved}


def make_baseline(findings: dict[str, list[str]], frozen_at: str) -> dict[str, Any]:
    return {
        "version": 1,
        "frozen_at": frozen_at,
        "note": (
            "Ratchet baseline (FMC-D-029). Entries listed here are known legacy debt and do not "
            "block missions. Remove an entry only together with the actual cleanup."
        ),
        "allow": {category: sorted(items) for category, items in findings.items() if items},
    }


def _write_fixture_repo(root: Path) -> None:
    (root / "docs" / "process").mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text("# t\n\n- [a](docs/process/a.md)\n", encoding="utf-8")
    (root / "docs" / "process" / "a.md").write_text("# a\n", encoding="utf-8")
    (root / "docs" / "process" / "orphan.md").write_text("# nobody links here\n", encoding="utf-8")
    (root / "notes.bak").write_text("x", encoding="utf-8")
    (root / "big.bin").write_bytes(b"0" * (OVERSIZE_BYTES + 10))
    (root / "dup1.txt").write_text("y" * 2048, encoding="utf-8")
    (root / "dup2.txt").write_text("y" * 2048, encoding="utf-8")
    (root / "broken.json").write_text("{not json", encoding="utf-8")
    (root / "leak.py").write_text('KEY = "sk-nano-abcdefghijklmnop1234"\n', encoding="utf-8")


def self_test() -> int:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _write_fixture_repo(root)
        findings = scan(root)

        assert findings["scratch"] == ["notes.bak"], findings["scratch"]
        assert findings["oversize"] == ["big.bin"], findings["oversize"]
        assert findings["duplicates"] == ["dup2.txt"], findings["duplicates"]
        assert findings["invalid_json"] == ["broken.json"], findings["invalid_json"]
        assert findings["secrets"] == ["leak.py"], findings["secrets"]
        assert findings["orphan_docs"] == ["docs/process/orphan.md"], findings["orphan_docs"]

        # Ratchet: baseline suppresses legacy debt, new garbage still fails
        base = make_baseline(findings, "test")
        clean_diff = diff_against_baseline(findings, base)
        assert not clean_diff["regressions"], clean_diff

        (root / "new_junk.tmp").write_text("z", encoding="utf-8")
        (root / "docs" / "process" / "new_orphan.md").write_text("# new\n", encoding="utf-8")
        grown = diff_against_baseline(scan(root), base)
        assert grown["regressions"]["scratch"] == ["new_junk.tmp"], grown
        assert grown["regressions"]["orphan_docs"] == ["docs/process/new_orphan.md"], grown

        # Cleaning up is reported as resolved, never as a failure
        (root / "notes.bak").unlink()
        shrunk = diff_against_baseline(scan(root), base)
        assert shrunk["resolved"]["scratch"] == ["notes.bak"], shrunk
        assert shrunk["regressions"]["scratch"] == ["new_junk.tmp"], shrunk

    print("hygiene self-test: PASS (6 detectors + ratchet semantics)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic repository hygiene gate (FMC-D-029)")
    ap.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root to scan")
    ap.add_argument("--baseline", type=Path, default=BASELINE_PATH, help="Baseline JSON path")
    ap.add_argument("--check", action="store_true", help="Fail (exit 1) when garbage grows vs baseline")
    ap.add_argument("--report", action="store_true", help="Print JSON findings (no exit code change)")
    ap.add_argument("--update-baseline", action="store_true", help="Freeze current state into the baseline")
    ap.add_argument("--self-test", action="store_true", help="Test the gate itself")
    ap.add_argument("--frozen-at", default=None, help="Date stamp for --update-baseline (YYYY-MM-DD)")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    root = args.root.resolve()
    if not root.exists():
        print(f"ERROR: root {root} does not exist", file=sys.stderr)
        return 2

    findings = scan(root)
    total = sum(len(v) for v in findings.values())

    if args.update_baseline:
        stamp = args.frozen_at or "unset"
        baseline = make_baseline(findings, stamp)
        args.baseline.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"hygiene baseline: frozen {total} findings into {args.baseline}")
        for category, items in baseline["allow"].items():
            print(f"  {category}: {len(items)}")
        return 0

    if args.report:
        print(json.dumps({"total": total, "findings": findings}, ensure_ascii=False, indent=2))
        if not args.check:
            return 0

    baseline = load_baseline(args.baseline)
    diff = diff_against_baseline(findings, baseline)
    regressions = diff["regressions"]
    resolved = diff["resolved"]

    if resolved:
        print("hygiene: cleaned up since baseline (consider --update-baseline):")
        for category, items in resolved.items():
            for item in items:
                print(f"  - [{category}] {item}")

    if regressions:
        print("hygiene: REGRESSION — new garbage vs baseline (FMC-D-029):", file=sys.stderr)
        for category, items in regressions.items():
            for item in items:
                print(f"  + [{category}] {item}", file=sys.stderr)
        print(
            "Fix: delete the file, link the doc, or register it intentionally with --update-baseline.",
            file=sys.stderr,
        )
        return 1

    print(f"hygiene: PASS ({total} known findings, 0 regressions)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
