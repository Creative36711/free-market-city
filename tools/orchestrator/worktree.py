#!/usr/bin/env python3
"""Git worktree isolation, strict Scope enforcement, and oracle execution."""

from __future__ import annotations

import fnmatch
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

_ALLOWED_ORACLE_BINS = {
    "pnpm",
    "npm",
    "npx",
    "node",
    "tsc",
    "tsx",
    "vitest",
    "jest",
    "eslint",
    "python",
    "python3",
    "pytest",
    "blender",
    "playwright",
}
_ALLOWED_DOCKER_SUBCMDS = {"compose", "ps", "info", "version"}
_ALLOWED_GIT_SUBCMDS = {"status", "diff", "rev-parse", "ls-files", "log"}
_FORBIDDEN_SHELL_TOKENS = {"&&", "||", ";", "|", ">", ">>", "<", "<<", "&"}
_SECRET_ENV_PREFIXES = (
    "OPENROUTER_",
    "GROQ_",
    "OPENAI_",
    "ANTHROPIC_",
    "GOOGLE_API",
    "GEMINI_",
    "SUPABASE_",
    "GITHUB_",
    "GH_TOKEN",
    "TON_",
    "TELEGRAM_",
)


def validate_safe_command(cmd: str) -> tuple[list[str], dict[str, str]]:
    """
    Validate an LLM-generated or manifest command against a strict allowlist (D-1).
    Disallows shell metacharacters, command chaining, subshells, secret reads, and non-allowlisted tools.
    Returns (argv, env_overrides).
    """
    raw = str(cmd or "").strip()
    if not raw:
        raise ValueError("Empty command is forbidden")
    if any(bad in raw for bad in ("\n", "\r", "`", "$(", "${")):
        raise ValueError(f"Unsafe shell expansion/newline in command: {raw!r}")
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError as exc:
        raise ValueError(f"Malformed command quoting {raw!r}: {exc}") from exc
    if not tokens:
        raise ValueError("Empty parsed command")

    env_overrides: dict[str, str] = {}
    idx = 0
    while idx < len(tokens) and "=" in tokens[idx] and not tokens[idx].startswith("-"):
        k, v = tokens[idx].split("=", 1)
        if not k.isidentifier():
            break
        if k.startswith(_SECRET_ENV_PREFIXES):
            raise ValueError(f"Cannot override secret env var {k!r}")
        env_overrides[k] = v
        idx += 1

    argv = tokens[idx:]
    if not argv:
        raise ValueError(f"Command has env assignments without executable: {raw!r}")

    for tok in argv:
        if tok in _FORBIDDEN_SHELL_TOKENS or any(ch in tok for ch in (";", "|", "`")):
            raise ValueError(f"Shell operator {tok!r} forbidden in command: {raw!r}; split into separate list entries")
        if tok.startswith(">") or tok.startswith("<"):
            raise ValueError(f"Redirection {tok!r} forbidden in command: {raw!r}")
        norm_tok = tok.replace("\\", "/")
        if norm_tok in {".env", ".env.local"} or norm_tok.endswith(("/.env", "/.env.local")):
            raise ValueError(f"Access to secret env file {tok!r} is forbidden")

    prog = Path(argv[0]).name.lower()
    if prog.endswith(".exe") or prog.endswith(".cmd"):
        prog = prog[:-4]
    if prog == "docker":
        if len(argv) < 2 or argv[1] not in _ALLOWED_DOCKER_SUBCMDS:
            raise ValueError(f"Only docker {sorted(_ALLOWED_DOCKER_SUBCMDS)} allowed, got: {raw!r}")
    elif prog == "git":
        if len(argv) < 2 or argv[1] not in _ALLOWED_GIT_SUBCMDS:
            raise ValueError(f"Only git {sorted(_ALLOWED_GIT_SUBCMDS)} allowed, got: {raw!r}")
    elif prog in {"python", "python3"}:
        if any(tok in {"-c", "--command"} or tok.startswith("-c") for tok in argv[1:]):
            raise ValueError(f"Inline python -c execution is forbidden in oracle commands: {raw!r}")
    elif prog == "node":
        if any(tok in {"-e", "--eval", "-p", "--print"} for tok in argv[1:]):
            raise ValueError(f"Inline node -e/-p execution is forbidden in oracle commands: {raw!r}")
    elif prog not in _ALLOWED_ORACLE_BINS:
        raise ValueError(f"Command executable {prog!r} is not in allowlist: {raw!r}")

    return argv, env_overrides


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
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    norm_cmd = _normalize_python_cmd(cmd)
    shell = isinstance(norm_cmd, str)
    res = subprocess.run(
        norm_cmd,
        cwd=str(cwd),
        shell=shell,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
    )
    out = "\n".join(part for part in (res.stdout.strip(), res.stderr.strip()) if part)
    return res.returncode, out


def run_oracle_cmd(
    cmd: str,
    cwd: Path,
    timeout_sec: int = 300,
) -> tuple[int, str]:
    """Execute an allowlisted oracle/rehearsal command WITHOUT shell=True and WITHOUT host secrets (D-1)."""
    argv, env_overrides = validate_safe_command(cmd)
    prog = argv[0]
    if prog in {"python", "python3"}:
        argv = [sys.executable, *argv[1:]]
    else:
        resolved = shutil.which(prog)
        if resolved:
            argv = [resolved, *argv[1:]]

    child_env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(_SECRET_ENV_PREFIXES)
    }
    child_env.setdefault("COMPOSE_PROJECT_NAME", "fmc-local")
    child_env.update(env_overrides)
    return run_cmd(argv, cwd, timeout_sec=timeout_sec, env=child_env)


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
        pnpm_bin = shutil.which("pnpm")
        if not pnpm_bin:
            return
        argv = (
            [pnpm_bin, "install", "--frozen-lockfile", "--prefer-offline"]
            if has_lock
            else [pnpm_bin, "install", "--prefer-offline"]
        )
        rc, out = run_cmd(argv, target_dir, timeout_sec=300)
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

    def verify_worktree_scope(
        self, wt: WorktreeHandle, allowed_paths: Sequence[str]
    ) -> list[str]:
        """Verify ALL staged/committed changes (including files generated by oracles) stay inside allowed_paths (D-6)."""
        self._stage_clean(wt.path)
        _, names_out = run_cmd(["git", "diff", "--name-only", wt.base_sha, "--cached"], wt.path)
        violations: list[str] = []
        for raw in names_out.splitlines():
            rel = raw.strip()
            if not rel:
                continue
            norm = normalize_rel_path(rel)
            if not path_matches_allowed(norm, allowed_paths):
                violations.append(norm)
        if violations:
            raise PermissionError(
                f"Scope violation (post-oracle): {violations} outside allowed_paths {list(allowed_paths)}"
            )
        return [n.strip() for n in names_out.splitlines() if n.strip()]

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
