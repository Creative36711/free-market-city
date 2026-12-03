#!/usr/bin/env python3
"""Git worktree isolation, strict Scope enforcement, and oracle execution."""

from __future__ import annotations

import fnmatch
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


def normalize_rel_path(raw: str) -> str:
    rel = raw.replace("\\", "/").strip().lstrip("./")
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        raise ValueError(f"Unsafe relative path: {raw!r}")
    if rel == ".git" or rel.startswith(".git/") or rel in {".env", ".env.local"}:
        raise ValueError(f"Protected path forbidden: {raw!r}")
    return rel


def path_matches_allowed(rel_path: str, allowed_patterns: Sequence[str]) -> bool:
    norm = normalize_rel_path(rel_path)
    for pat in allowed_patterns:
        np = pat.replace("\\", "/").strip().lstrip("./")
        if norm == np:
            return True
        if np.endswith("/**"):
            prefix = np[:-3].rstrip("/")
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
        elif np.endswith("/"):
            prefix = np.rstrip("/")
            if norm.startswith(prefix + "/"):
                return True
        elif fnmatch.fnmatch(norm, np):
            return True
    return False


def _normalize_python_cmd(cmd: str | Sequence[str]) -> str | Sequence[str]:
    """Map `python3` to sys.executable on Windows where Microsoft Store alias breaks rc=9009."""
    if os.name != "nt":
        return cmd
    w3 = shutil.which("python3") or ""
    is_real_py3 = bool(w3) and "WindowsApps" not in w3
    if is_real_py3:
        return cmd
    py = sys.executable
    if isinstance(cmd, str):
        if cmd == "python3":
            return f'"{py}"'
        if cmd.startswith("python3 "):
            return f'"{py}" ' + cmd[len("python3 ") :]
        return cmd
    seq = list(cmd)
    if seq and seq[0] == "python3":
        seq[0] = py
    return seq


def run_cmd(
    cmd: str | Sequence[str],
    cwd: Path,
    timeout_sec: int = 300,
) -> tuple[int, str]:
    norm_cmd = _normalize_python_cmd(cmd)
    shell = isinstance(norm_cmd, str)
    res = subprocess.run(
        norm_cmd,
        cwd=str(cwd),
        shell=shell,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
    )
    out = "\n".join(part for part in (res.stdout.strip(), res.stderr.strip()) if part)
    return res.returncode, out


@dataclass
class WorktreeHandle:
    repo_root: Path
    path: Path
    branch: str
    base_sha: str


class WorktreeManager:
    """Manages isolated git worktrees for executor cards."""

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root.resolve()
        self.wt_root = self.repo_root.parent / f".fmc-worktrees-{self.repo_root.name}"
        self.wt_root.mkdir(parents=True, exist_ok=True)

    def current_sha(self) -> str:
        rc, out = run_cmd(["git", "rev-parse", "HEAD"], self.repo_root)
        if rc != 0:
            raise RuntimeError(f"git rev-parse HEAD failed: {out}")
        return out.strip()

    def current_branch(self) -> str:
        rc, out = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], self.repo_root)
        if rc != 0:
            raise RuntimeError(f"git rev-parse --abbrev-ref HEAD failed: {out}")
        return out.strip()

    def ensure_clean_and_mission_branch(self, mission_id: str) -> str:
        """Refuse dirty worktree and switch off protected main/master onto mission/<id>."""
        rc, st = run_cmd(["git", "status", "--porcelain"], self.repo_root)
        if rc != 0:
            raise RuntimeError(f"git status failed: {st}")
        dirty = [
            line
            for line in st.splitlines()
            if line.strip()
            and not any(
                skip in line[3:].replace("\\", "/").strip()
                for skip in (".artifacts/", "__pycache__/", ".pyc", "node_modules/")
            )
        ]
        if dirty:
            raise RuntimeError(
                "Repository has uncommitted changes before mission start:\n" + "\n".join(dirty[:15])
            )
        cur = self.current_branch()
        if cur in {"main", "master"}:
            safe_m = mission_id.lower().replace("/", "-")
            target_br = f"mission/{safe_m}"
            rc_chk, _ = run_cmd(["git", "rev-parse", "--verify", target_br], self.repo_root)
            cmd = ["git", "checkout", target_br] if rc_chk == 0 else ["git", "checkout", "-b", target_br]
            rc_sw, out_sw = run_cmd(cmd, self.repo_root)
            if rc_sw != 0:
                raise RuntimeError(f"Failed to switch off '{cur}' to '{target_br}': {out_sw}")
            return target_br
        return cur

    @staticmethod
    def hydrate_js_deps(target_dir: Path) -> None:
        """Install workspace JS deps offline/cached when pnpm workspace exists without node_modules."""
        if (target_dir / "node_modules").exists():
            return
        has_lock = (target_dir / "pnpm-lock.yaml").exists()
        has_ws = (target_dir / "pnpm-workspace.yaml").exists() and (target_dir / "package.json").exists()
        if not (has_lock or has_ws):
            return
        if not shutil.which("pnpm"):
            return
        cmd = (
            "pnpm install --frozen-lockfile --prefer-offline"
            if has_lock
            else "pnpm install --prefer-offline"
        )
        rc, out = run_cmd(cmd, target_dir, timeout_sec=300)
        if rc != 0:
            raise RuntimeError(f"pnpm dependency hydration failed in {target_dir}: {out[-800:]}")

    def create(
        self,
        card_id: str,
        attempt: int = 1,
        from_ref: str = "HEAD",
        card_base_sha: str | None = None,
    ) -> WorktreeHandle:
        safe_id = card_id.lower().replace("/", "-")
        branch = f"fmc-card/{safe_id}-a{attempt}"
        wt_dir = self.wt_root / f"{safe_id}-a{attempt}"
        self.remove_path(wt_dir, branch)
        base_sha = card_base_sha or self.current_sha()
        rc, out = run_cmd(
            ["git", "worktree", "add", "-b", branch, str(wt_dir), from_ref],
            self.repo_root,
        )
        if rc != 0:
            raise RuntimeError(f"git worktree add failed for {card_id}: {out}")
        self.hydrate_js_deps(wt_dir)
        return WorktreeHandle(repo_root=self.repo_root, path=wt_dir, branch=branch, base_sha=base_sha)

    def remove_path(self, wt_dir: Path, branch: str | None = None) -> None:
        if wt_dir.exists():
            run_cmd(["git", "worktree", "remove", "--force", str(wt_dir)], self.repo_root)
            shutil.rmtree(wt_dir, ignore_errors=True)
        run_cmd(["git", "worktree", "prune"], self.repo_root)
        if branch:
            run_cmd(["git", "branch", "-D", branch], self.repo_root)

    def cleanup_card_branches(self, card_id: str, max_attempts: int = 3) -> None:
        safe_id = card_id.lower().replace("/", "-")
        for att in range(1, max_attempts + 2):
            self.remove_path(self.wt_root / f"{safe_id}-a{att}", f"fmc-card/{safe_id}-a{att}")

    def apply_files(
        self,
        wt: WorktreeHandle,
        files: list[dict[str, str]],
        allowed_paths: Sequence[str],
        delete_paths: Sequence[str] | None = None,
    ) -> list[str]:
        written: list[str] = []
        for raw_del in delete_paths or []:
            rel = normalize_rel_path(str(raw_del))
            if not path_matches_allowed(rel, allowed_paths):
                raise PermissionError(
                    f"Scope violation (delete): '{rel}' is outside allowed_paths {list(allowed_paths)}"
                )
            target = wt.path / rel
            if target.exists() and target.is_file():
                target.unlink()
                written.append(f"-{rel}")
        for entry in files:
            rel = normalize_rel_path(str(entry["path"]))
            if not path_matches_allowed(rel, allowed_paths):
                raise PermissionError(
                    f"Scope violation: '{rel}' is outside allowed_paths {list(allowed_paths)}"
                )
            content = str(entry["content"]).replace("\r\n", "\n")
            target = wt.path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")
            written.append(rel)
        return written

    @staticmethod
    def _stage_clean(wt_path: Path) -> tuple[int, str]:
        return run_cmd(
            [
                "git",
                "add",
                "-A",
                "--",
                ".",
                ":!*__pycache__*",
                ":!*.pyc",
                ":!.artifacts",
                ":!*node_modules*",
            ],
            wt_path,
        )

    def commit_wip(self, wt: WorktreeHandle, label: str) -> None:
        self._stage_clean(wt.path)
        _, staged = run_cmd(["git", "diff", "--cached", "--name-only"], wt.path)
        if staged.strip():
            run_cmd(["git", "commit", "-m", label], wt.path)

    def diff_and_status(self, wt: WorktreeHandle) -> tuple[str, str]:
        self._stage_clean(wt.path)
        _, st = run_cmd(["git", "status", "--short"], wt.path)
        _, diff = run_cmd(["git", "diff", wt.base_sha, "--cached"], wt.path)
        if not diff.strip():
            _, diff = run_cmd(["git", "diff", wt.base_sha, "HEAD"], wt.path)
        return st, diff

    def commit_and_merge(self, wt: WorktreeHandle, message: str) -> str:
        rc, out = self._stage_clean(wt.path)
        if rc != 0:
            raise RuntimeError(f"git add failed: {out}")
        _, staged = run_cmd(["git", "diff", "--cached", "--name-only"], wt.path)
        if staged.strip():
            rc, out = run_cmd(["git", "commit", "-m", message], wt.path)
            if rc != 0:
                raise RuntimeError(f"git commit failed: {out}")
        _, head_sha = run_cmd(["git", "rev-parse", "HEAD"], wt.path)
        if head_sha.strip() != wt.base_sha:
            rc, out = run_cmd(
                ["git", "merge", "--no-ff", wt.branch, "-m", f"merge: {message}"],
                self.repo_root,
            )
            if rc != 0:
                raise RuntimeError(f"git merge failed for {wt.branch}: {out}")
        sha = self.current_sha()
        self.remove_path(wt.path, wt.branch)
        return sha
