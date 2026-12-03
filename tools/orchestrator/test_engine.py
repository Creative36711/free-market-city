#!/usr/bin/env python3
"""Deterministic $0 test suite for the live FreeMarket City orchestrator engine."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ORCH_DIR = Path(__file__).resolve().parent
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from engine import (  # noqa: E402
    STATUS_ACCEPTED_WAIT_OWNER,
    STATUS_BLOCKED_WAIT_OWNER,
    OrchestratorEngine,
)
from openrouter import LLMResult, OpenRouterClient  # noqa: E402
from orchestrator import load_json  # noqa: E402


def _init_temp_git_repo(tmp_dir: Path) -> Path:
    repo = tmp_dir / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@fmc.local"],
        ["git", "config", "user.name", "FMC Test"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    (repo / "AGENTS.md").write_text("# Test Repo\n", encoding="utf-8")
    (repo / "docs" / "product").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "product" / "PHASES.md").write_text("# Phases\nM1: demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


class MockClient(OpenRouterClient):
    """Deterministic in-memory OpenRouter mock recording batch/sync routing and prompts."""

    def __init__(self, models_cfg: dict[str, Any], handler: Any) -> None:
        super().__init__(api_key="mock-key", models_cfg=models_cfg)
        self.handler = handler
        self.calls: list[dict[str, Any]] = []
        self._batch_capable_cache = {
            "anthropic/claude-opus-5.5",
            "anthropic/claude-sonnet-5.5",
            "google/gemini-4-neon",
            "google/gemini-4-hydrogen",
            "openai/gpt-6.2-sol",
            "openai/gpt-6.2-astra",
        }

    def invoke(
        self,
        *,
        role: str,
        role_kind: str,
        card_id: str,
        models: list[str],
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path] | None = None,
        prefer_batch: bool = False,
        reasoning_effort: str | None = None,
    ) -> LLMResult:
        use_batch = self.should_use_batch(role_kind, models[0], bool(image_paths), prefer_batch)
        call_rec = {
            "role": role,
            "role_kind": role_kind,
            "card_id": card_id,
            "models": list(models),
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "image_paths": [str(p) for p in (image_paths or [])],
            "mode": "batch" if use_batch else "sync",
        }
        self.calls.append(call_rec)
        content = self.handler(call_rec)
        res = LLMResult(
            content=content if isinstance(content, str) else json.dumps(content),
            model=models[0],
            mode=call_rec["mode"],
            cost_usd=0.01,
        )
        self.ledger.record(role, card_id, res)
        return res


def test_happy_path_and_batch_vs_vision_routing(models_cfg: dict[str, Any], roles_cfg: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))

        def handler(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "reviewer_plan":
                return {
                    "mission": {
                        "id": "M-TEST-1",
                        "title": "Demo vertical slice",
                        "status": "Ready",
                        "criteria": {"c1": "math works", "c2": "png artifact exists"},
                        "rehearsal_checks": [
                            {"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}
                        ],
                        "final_oracle": ["python3 -m unittest discover -s packages/contracts"],
                        "cards": [
                            {
                                "id": "K1",
                                "kind": "executor",
                                "role": "bootstrap_workspace_engineer",
                                "tier": "cheap",
                                "covers": ["c1", "c2"],
                                "depends_on": [],
                                "allowed_paths": ["packages/contracts/**", "apps/worker/**"],
                                "visual_paths": ["apps/worker/ui.png"],
                                "oracle": ["python3 -m unittest discover -s packages/contracts"],
                                "prompt": "Create math + test + dummy png",
                                "status": "Queued",
                            }
                        ],
                    }
                }
            if c["role"] == "executor":
                return {
                    "status": "ready_for_oracle",
                    "files": [
                        {
                            "path": "packages/contracts/math_ok.py",
                            "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
                        },
                        {
                            "path": "packages/contracts/test_math_ok.py",
                            "content": (
                                "import pathlib, sys, unittest\n"
                                "sys.path.insert(0, 'packages/contracts')\n"
                                "from math_ok import add\n"
                                "pathlib.Path('apps/worker').mkdir(parents=True, exist_ok=True)\n"
                                "pathlib.Path('apps/worker/ui.png').write_bytes(b'\\x89PNG\\r\\n\\x1a\\n')\n"
                                "class T(unittest.TestCase):\n"
                                "    def test_add(self): self.assertEqual(add(2, 3), 5)\n"
                            ),
                        },
                    ],
                }
            if c["role"] == "auditor":
                assert c["mode"] == "sync", "Vision audit with PNG MUST use sync, not batch!"
                assert len(c["image_paths"]) == 1
                return {"verdict": "pass", "blocking_findings": []}
            if c["role"] == "reviewer_final":
                assert c["mode"] == "batch", "Reviewer final acceptance MUST use batch in production!"
                return {"verdict": "ACCEPTED", "summary_for_owner": "Всё готово и проверено."}
            raise AssertionError(f"Unexpected role {c['role']}")

        client = MockClient(models_cfg, handler)
        # Ensure never_batch_models guard works
        assert not client.should_use_batch("auditor", "deepseek/deepseek-v4.1-flash-1017", False, True)
        assert client.should_use_batch("auditor", "google/gemini-4-neon", False, True)

        eng = OrchestratorEngine(
            repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client, mode="production"
        )
        out = eng.run_single_mission(completed_missions=[])
        assert out.status == STATUS_ACCEPTED_WAIT_OWNER
        assert out.exit_code == 0
        assert (repo / "packages" / "contracts" / "math_ok.py").exists()
        assert out.report_path and out.report_path.exists()
        # Only 1 mission planned!
        assert sum(1 for c in client.calls if c["role"] == "reviewer_plan") == 1


def test_b0_blocks_before_executor(models_cfg: dict[str, Any], roles_cfg: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        mission = {
            "id": "M-B0-BLOCK",
            "title": "Blocked B0",
            "status": "Ready",
            "criteria": {"c1": "needs secret"},
            "rehearsal_checks": [
                {"id": "R1", "criterion": "c1", "command": "nonexistent_cli_tool_xyz --v", "mode": "future-card-ready"}
            ],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 --version"],
                    "status": "Queued",
                }
            ],
        }

        def handler(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "reviewer_b0_fix":
                return {"resolution": "physical_blocker", "blocker_reason": "Need physical hardware key"}
            raise AssertionError(f"Executor must NEVER run when B0 blocks! Got {c['role']}")

        client = MockClient(models_cfg, handler)
        eng = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client)
        out = eng.run_single_mission(mission=mission)
        assert out.status == STATUS_BLOCKED_WAIT_OWNER
        assert out.exit_code == 2
        assert not any(c["role"] == "executor" for c in client.calls)


def test_feedback_to_reviewer_and_empty_findings_pass(models_cfg: dict[str, Any], roles_cfg: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        mission = {
            "id": "M-FB",
            "title": "Feedback + Empty findings",
            "status": "Ready",
            "criteria": {"c1": "ok"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "final_oracle": ["python3 -c \"import apps.worker.ok\""],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 -c \"import apps.worker.ok\""],
                    "prompt": "Make worker ok",
                    "status": "Queued",
                }
            ],
        }
        exec_step = {"n": 0}

        def handler(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                exec_step["n"] += 1
                if exec_step["n"] == 1:
                    return {
                        "status": "feedback",
                        "feedback": {"kind": "question", "message": "Should ok.py export VERSION?"},
                    }
                assert "Reviewer answer: Yes" in c["user_prompt"]
                return {
                    "status": "ready_for_oracle",
                    "files": [{"path": "apps/worker/ok.py", "content": "VERSION = 1\n"}],
                }
            if c["role"] == "reviewer_feedback":
                return {"resolution": "answer", "answer": "Yes, export VERSION = 1."}
            if c["role"] == "auditor":
                # Vague rework with empty blocking_findings must be forced to PASS!
                return {"verdict": "rework", "blocking_findings": []}
            if c["role"] == "reviewer_final":
                return {"verdict": "ACCEPTED", "summary_for_owner": "Accepted."}
            raise AssertionError(f"Unexpected call {c['role']}")

        client = MockClient(models_cfg, handler)
        eng = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client)
        out = eng.run_single_mission(mission=mission)
        assert out.status == STATUS_ACCEPTED_WAIT_OWNER
        assert (repo / "apps" / "worker" / "ok.py").exists()


def test_escalation_claim_freeze_and_3rd_family_arbiter(models_cfg: dict[str, Any], roles_cfg: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        mission = {
            "id": "M-ARB",
            "title": "Escalation + 3rd-family Arbiter",
            "status": "Ready",
            "criteria": {"c1": "ok"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "final_oracle": ["python3 -c \"import apps.worker.arb\""],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "tier": "cheap",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 -c \"import apps.worker.arb\""],
                    "prompt": "Create apps/worker/arb.py",
                    "status": "Queued",
                }
            ],
        }
        seen_exec_models: list[str] = []

        def handler(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                seen_exec_models.append(c["models"][0])
                if len(seen_exec_models) == 1:
                    assert c["models"][0] == "openai/gpt-6-luna"
                    return {
                        "status": "ready_for_oracle",
                        "files": [{"path": "apps/worker/arb.py", "content": "X = 42\n"}],
                    }
                # Attempt 2 escalated to standard (claude-sonnet-5.5) and disputes Auditor!
                assert c["models"][0] == "anthropic/claude-sonnet-5.5"
                return {
                    "status": "dispute",
                    "dispute": {"reason": "X=42 satisfies criterion c1", "finding_ids": ["F1"]},
                }
            if c["role"] == "auditor":
                return {
                    "verdict": "rework",
                    "blocking_findings": [
                        {"id": "F1", "file": "apps/worker/arb.py", "symptom": "Dislike X=42", "failing_check": "style", "required_fix": "Use 43"}
                    ],
                }
            if c["role"] == "arbiter":
                # Attempt 1 auditor = google, Attempt 2 executor = anthropic -> 3rd disjoint family = openai!
                assert c["models"][0] == "openai/gpt-6.2-sol", f"Got arbiter {c['models']}"
                assert c["models"][0].split("/")[0] not in {"anthropic", "google"}
                assert c["mode"] == "batch"
                return {"verdict": "UPHOLD_EXECUTOR", "reason": "Code passes oracle and spec."}
            if c["role"] == "reviewer_final":
                return {"verdict": "ACCEPTED", "summary_for_owner": "Upheld by arbiter and merged."}
            raise AssertionError(f"Unexpected call {c['role']}")

        client = MockClient(models_cfg, handler)
        eng = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client)
        out = eng.run_single_mission(mission=mission)
        assert out.status == STATUS_ACCEPTED_WAIT_OWNER, f"Got {out.status}: {out.summary}"
        # Critical check: Attempt 1 code MUST survive into main when Arbiter upholds Attempt 2 dispute!
        assert (repo / "apps" / "worker" / "arb.py").read_text(encoding="utf-8") == "X = 42\n"


def test_hard_stop_after_3_attempts(models_cfg: dict[str, Any], roles_cfg: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        mission = {
            "id": "M-HARD",
            "title": "Hard stop at 3",
            "status": "Ready",
            "criteria": {"c1": "ok"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "tier": "cheap",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 -c \"import apps.worker.fail_mod\""],
                    "prompt": "Create fail_mod",
                    "status": "Queued",
                }
            ],
        }
        auditor_calls = {"n": 0}

        def handler(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                return {
                    "status": "ready_for_oracle",
                    "files": [{"path": "apps/worker/fail_mod.py", "content": "OK = True\n"}],
                }
            if c["role"] == "auditor":
                auditor_calls["n"] += 1
                if auditor_calls["n"] >= 2:
                    assert "CLAIM FREEZE ACTIVE" in c["system_prompt"]
                return {
                    "verdict": "rework",
                    "blocking_findings": [
                        {"id": "F1", "file": "apps/worker/fail_mod.py", "symptom": "bad", "failing_check": "chk", "required_fix": "fix"}
                    ],
                }
            if c["role"] == "reviewer_feedback":
                return {"resolution": "answer", "answer": "Try harder on attempt 3."}
            raise AssertionError(f"Unexpected call {c['role']}")

        client = MockClient(models_cfg, handler)
        eng = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client)
        out = eng.run_single_mission(mission=mission)
        assert out.status == STATUS_BLOCKED_WAIT_OWNER
        assert out.exit_code == 2
        assert auditor_calls["n"] == 3, f"Expected exactly 3 attempts, got {auditor_calls['n']}"
        assert "HARD_BLOCKED" in out.summary


def test_scope_violation_rejected(models_cfg: dict[str, Any], roles_cfg: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        mission = {
            "id": "M-SCOPE",
            "title": "Scope guard",
            "status": "Ready",
            "criteria": {"c1": "ok"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 --version"],
                    "prompt": "Write worker",
                    "status": "Queued",
                }
            ],
        }

        def handler(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                return {
                    "status": "ready_for_oracle",
                    "files": [{"path": ".env", "content": "SECRET=1\n"}],
                }
            raise AssertionError(f"Unexpected role {c['role']}")

        client = MockClient(models_cfg, handler)
        eng = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client)
        out = eng.run_single_mission(mission=mission)
        assert out.status == STATUS_BLOCKED_WAIT_OWNER
        assert not (repo / ".env").exists()


def main() -> int:
    models_cfg = load_json(ORCH_DIR / "models.json")
    roles_cfg = load_json(ORCH_DIR / "roles.json")
    test_happy_path_and_batch_vs_vision_routing(models_cfg, roles_cfg)
    test_b0_blocks_before_executor(models_cfg, roles_cfg)
    test_feedback_to_reviewer_and_empty_findings_pass(models_cfg, roles_cfg)
    test_escalation_claim_freeze_and_3rd_family_arbiter(models_cfg, roles_cfg)
    test_hard_stop_after_3_attempts(models_cfg, roles_cfg)
    test_scope_violation_rejected(models_cfg, roles_cfg)
    print("test_engine: PASS (6/6 end-to-end scenarios: 1-mission stop, batch/vision routing, B0 block, feedback->Reviewer, escalation+claim-freeze+3rd-family Arbiter, HARD_BLOCKED cap=3, scope guard)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
