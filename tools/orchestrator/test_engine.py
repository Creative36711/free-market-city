#!/usr/bin/env python3
"""Deterministic $0 test suite for the live FreeMarket City orchestrator engine."""

from __future__ import annotations

import copy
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
from openrouter import (  # noqa: E402
    BatchAcceptedExecutionError,
    BatchSubmitRejectedError,
    InsufficientBalanceError,
    LLMResult,
    OpenRouterClient,
    apply_provider_env_overrides,
    provider_supports_mode,
    resolve_provider_runtime,
)
from orchestrator import (  # noqa: E402
    load_active_phases,
    load_json,
    validate_mission,
    validate_models_config,
)
from prompts import build_reviewer_plan_prompts  # noqa: E402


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
    # FMC-D-027: seed one open phase so existing tests model "continuing the active phase"
    (repo / "docs" / "phases").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "phases" / "P0.json").write_text(
        json.dumps(
            {
                "id": "P0",
                "title": "Seeded active phase for tests",
                "gates_version": 1,
                "gates": [{"id": "G1", "description": "seed gate", "commands": []}],
                "status": "open",
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


class MockClient(OpenRouterClient):
    """Deterministic in-memory OpenRouter mock recording batch/sync routing and prompts."""

    def __init__(self, models_cfg: dict[str, Any], handler: Any) -> None:
        super().__init__(api_key="mock-key", models_cfg=models_cfg)
        self.handler = handler
        self.calls: list[dict[str, Any]] = []
        # The mock simulates a provider WITH a wired Batch API, independent of models.json provider
        # flags (FMC-D-028 gate is covered by test_provider_switch_contract_and_402_block).
        self.provider_batch_supported = True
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
        max_tokens: int | None = None,
        timeout_sec: int = 300,
        on_batch_created: Any = None,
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
            "reasoning_effort": reasoning_effort,
            "max_tokens": max_tokens,
            "timeout_sec": timeout_sec,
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
                                "placeholder": True,
                                "oracle": ["python3 -m unittest discover -s packages/contracts"],
                                "negative_case": "Broken add() fails test_math_ok",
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
                assert c["mode"] == "sync", "Reviewer uses sync+cache in sequential pipeline (D-3)!"
                return {"verdict": "ACCEPTED", "summary_for_owner": "Всё готово и проверено."}
            raise AssertionError(f"Unexpected role {c['role']}")

        client = MockClient(models_cfg, handler)
        # Ensure never_batch_models guard & D-3 Reviewer sync rule work
        assert not client.should_use_batch("auditor", "deepseek/deepseek-v4.1-flash-1017", False, True)
        assert not client.should_use_batch("reviewer", "anthropic/claude-opus-5.5", False, True)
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
            "final_oracle": ["python3 --version"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 --version"],
                    "negative_case": "Missing CLI tool fails B0",
                    "prompt": "Make worker",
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
            "final_oracle": ["python3 -m py_compile apps/worker/ok.py"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 -m py_compile apps/worker/ok.py"],
                    "negative_case": "Missing module fails import",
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
            "final_oracle": ["python3 -m py_compile apps/worker/arb.py"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "tier": "cheap",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 -m py_compile apps/worker/arb.py"],
                    "negative_case": "Missing module fails import",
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
                # Attempt 1 auditor = anthropic (per audit_cross_family vs openai), Attempt 2 executor = anthropic -> 3rd disjoint family = google!
                assert c["models"][0] == "google/gemini-4-neon", f"Got arbiter {c['models']}"
                assert c["models"][0].split("/")[0] not in {"anthropic", "openai"}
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
            "final_oracle": ["python3 -m py_compile apps/worker/fail_mod.py"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "tier": "cheap",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 -m py_compile apps/worker/fail_mod.py"],
                    "negative_case": "Missing module fails import",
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
            "final_oracle": ["python3 --version"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 --version"],
                    "negative_case": "Out-of-scope write rejected",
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


def test_empty_final_oracle_and_empty_diff_fail(models_cfg: dict[str, Any], roles_cfg: dict[str, Any]) -> None:
    """Negative test: empty final_oracle OR empty executor diff can NEVER return MISSION_ACCEPTED_WAIT_OWNER."""
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        # Case A: Executor outputs empty files=[] -> must fail empty-diff guard!
        mission_empty_diff = {
            "id": "M-EMPTY-DIFF",
            "title": "Empty diff rejected",
            "status": "Ready",
            "criteria": {"c1": "ok"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "final_oracle": ["python3 --version"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 --version"],
                    "negative_case": "Empty diff fails",
                    "prompt": "Make worker",
                    "status": "Queued",
                }
            ],
        }

        def handler_empty(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                return {"status": "ready_for_oracle", "files": []}
            if c["role"] == "reviewer_feedback":
                return {"resolution": "answer", "answer": "Write files."}
            raise AssertionError(f"Auditor must not run on empty diff! Got {c['role']}")

        client1 = MockClient(models_cfg, handler_empty)
        eng1 = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client1)
        out1 = eng1.run_single_mission(mission=mission_empty_diff)
        assert out1.status == STATUS_BLOCKED_WAIT_OWNER, out1

        # Case B: Missing final_oracle in mission -> B0 static gate must block!
        mission_no_final = {**mission_empty_diff, "id": "M-NO-FINAL", "final_oracle": []}
        client2 = MockClient(
            models_cfg,
            lambda c: {"resolution": "physical_blocker", "blocker_reason": "No final_oracle"},
        )
        eng2 = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client2)
        out2 = eng2.run_single_mission(mission=mission_no_final)
        assert out2.status == STATUS_BLOCKED_WAIT_OWNER, out2
        assert not any(c["role"] == "executor" for c in client2.calls)


def test_audit_cross_family_and_need_files_and_daily_cap(
    models_cfg: dict[str, Any], roles_cfg: dict[str, Any]
) -> None:
    """Verify audit_cross_family routing, executor read-only need_files hop, and persistent daily cap."""
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        (repo / "README.md").write_text("FMC_SECRET_MARKER=42\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "readme"], cwd=repo, check=True, capture_output=True)

        # Check routing matrix explicitly
        dummy_client = MockClient(models_cfg, lambda c: {})
        eng_r = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=dummy_client)
        aud_vs_anth, fam1, _, _ = eng_r._pick_models_for_role("auditor", used_families={"anthropic"})
        assert aud_vs_anth[0] == "google/gemini-4-neon" and fam1 == "google"
        aud_vs_anth_cheap, _, _, _ = eng_r._pick_models_for_role(
            "auditor", used_families={"anthropic"}, routine_card=True
        )
        assert aud_vs_anth_cheap[0] == "google/gemini-4-hydrogen"
        aud_vs_google, fam2, _, _ = eng_r._pick_models_for_role("auditor", used_families={"google"})
        assert aud_vs_google[0] == "anthropic/claude-sonnet-5.5" and fam2 == "anthropic"
        aud_vs_openai, _, _, _ = eng_r._pick_models_for_role("auditor", used_families={"openai"})
        assert aud_vs_openai[0] == "anthropic/claude-sonnet-5.5"
        cheap_models, _, _, cheap_ctx = eng_r._pick_models_for_role("executor", tier="cheap")
        assert "deepseek/deepseek-v4.1-flash-1017" in cheap_models
        assert "anthropic/claude-haiku-5.5" in cheap_models
        assert cheap_ctx == 200000
        crit_models, _, crit_effort, _ = eng_r._pick_models_for_role("executor", tier="critical", heavy=True)
        assert crit_models[0] == "openai/gpt-6.2-astra"
        assert "openai/gpt-6.2-sol" in crit_models
        assert crit_effort == "high"

        # Check need_files read-only hop + persistent daily cap across engine instances
        mission = {
            "id": "M-NEED-FILES",
            "title": "Read-only inspection + daily cap",
            "status": "Ready",
            "criteria": {"c1": "reads README"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "final_oracle": ["python3 -m py_compile apps/worker/rf.py"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 -m py_compile apps/worker/rf.py"],
                    "negative_case": "Missing module fails",
                    "prompt": "Inspect README and write apps/worker/rf.py",
                    "status": "Queued",
                }
            ],
        }
        exec_n = {"n": 0}

        def handler(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                exec_n["n"] += 1
                if exec_n["n"] == 1:
                    return {"status": "need_files", "read_paths": ["README.md"]}
                assert "FMC_SECRET_MARKER=42" in c["user_prompt"]
                return {
                    "status": "ready_for_oracle",
                    "files": [{"path": "apps/worker/rf.py", "content": "MARKER = 42\n"}],
                }
            if c["role"] == "auditor":
                return {"verdict": "pass", "blocking_findings": []}
            if c["role"] == "reviewer_final":
                return {"verdict": "ACCEPTED", "summary_for_owner": "Done."}
            raise AssertionError(f"Unexpected {c['role']}")

        client1 = MockClient(models_cfg, handler)
        eng1 = OrchestratorEngine(
            repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client1, daily_cap_usd=5.0
        )
        out1 = eng1.run_single_mission(mission=copy.deepcopy(mission))
        assert out1.status == STATUS_ACCEPTED_WAIT_OWNER
        # Run spent $0.04 across 4 calls; now start fresh engine with daily_cap_usd=0.03 -> MUST block!
        client2 = MockClient(models_cfg, handler)
        eng2 = OrchestratorEngine(
            repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client2, daily_cap_usd=0.03
        )
        m2 = copy.deepcopy(mission)
        m2["id"] = "M-CAP-HIT"
        out2 = eng2.run_single_mission(mission=m2)
        assert out2.status == STATUS_BLOCKED_WAIT_OWNER
        assert "DEV_DAILY_CAP_USD" in out2.summary


def test_claude_temperature_omitted_and_zero_double_spend_batch(models_cfg: dict[str, Any]) -> None:
    """Verify Anthropic payloads omit temperature and BatchAcceptedExecutionError does NOT double-spend sync."""
    client = OpenRouterClient(api_key="test-key", models_cfg=models_cfg)
    # Simulate a provider WITH a wired Batch API: models.json declares NanoGPT (batch fail-closed),
    # the FMC-D-028 gate itself is asserted in test_provider_switch_contract_and_402_block.
    client.provider_batch_supported = True
    assert not client._supports_temperature("anthropic/claude-opus-5.5")
    assert not client._supports_temperature("anthropic/claude-sonnet-5.5")
    assert client._supports_temperature("openai/gpt-6-luna")
    msgs = client._build_messages("sys", "usr", enable_cache_control=True)
    assert msgs[0]["content"][0]["cache_control"] == {"type": "ephemeral"}

    sync_called = {"n": 0}
    client._batch_capable_cache = {"google/gemini-4-neon"}
    # Case 1: BatchAcceptedExecutionError -> MUST propagate immediately (ZERO sync double-spend!)
    client.call_batch_single = lambda **kw: (_ for _ in ()).throw(  # type: ignore[method-assign]
        BatchAcceptedExecutionError("batch-123", "batch accepted, failed downstream")
    )
    client.call_sync = lambda **kw: (  # type: ignore[method-assign]
        sync_called.__setitem__("n", sync_called["n"] + 1),
        LLMResult("{}", kw["models"][0], "sync"),
    )[1]
    try:
        client.invoke(
            role="auditor",
            role_kind="auditor",
            card_id="C1",
            models=["google/gemini-4-neon"],
            system_prompt="s",
            user_prompt="u",
            prefer_batch=True,
        )
        raise AssertionError("Expected BatchAcceptedExecutionError")
    except BatchAcceptedExecutionError as exc:
        assert exc.batch_id == "batch-123"
        assert sync_called["n"] == 0

    # Case 2: BatchSubmitRejectedError -> cleanly falls back to call_sync!
    client.call_batch_single = lambda **kw: (_ for _ in ()).throw(BatchSubmitRejectedError("HTTP 400 rejected"))  # type: ignore[method-assign]
    res = client.invoke(
        role="auditor",
        role_kind="auditor",
        card_id="C2",
        models=["google/gemini-4-neon"],
        system_prompt="s",
        user_prompt="u",
        prefer_batch=True,
    )
    assert res.mode == "sync" and sync_called["n"] == 1


def test_auditor_cannot_bypass_reviewer_to_owner(
    models_cfg: dict[str, Any], roles_cfg: dict[str, Any]
) -> None:
    """Auditor verdict 'escalate_reviewer' / 'owner' MUST go to Reviewer, NEVER directly to Owner/Master."""
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        mission = {
            "id": "M-ESC-REV",
            "title": "Auditor escalates to Reviewer only",
            "status": "Ready",
            "criteria": {"c1": "worker module"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "final_oracle": ["python3 -m py_compile apps/worker/esc.py"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 -m py_compile apps/worker/esc.py"],
                    "negative_case": "Missing module fails",
                    "prompt": "Create apps/worker/esc.py",
                    "status": "Queued",
                }
            ],
        }
        aud_calls = {"n": 0}
        rev_fb_calls = {"n": 0}

        def handler_resolved(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                val = 2 if rev_fb_calls["n"] > 0 else 1
                return {
                    "status": "ready_for_oracle",
                    "files": [{"path": "apps/worker/esc.py", "content": f"VAL = {val}\n"}],
                }
            if c["role"] == "auditor":
                aud_calls["n"] += 1
                if aud_calls["n"] == 1:
                    return {
                        "verdict": "escalate_reviewer",
                        "blocking_findings": [],
                        "feedback": {"kind": "physical_blocker_check", "message": "Need VAL=2?"},
                    }
                return {"verdict": "pass", "blocking_findings": []}
            if c["role"] == "reviewer_feedback":
                rev_fb_calls["n"] += 1
                return {"resolution": "answer", "answer": "Use VAL=2 inside repo; not a physical blocker."}
            if c["role"] == "reviewer_final":
                return {"verdict": "ACCEPTED", "summary_for_owner": "Done."}
            raise AssertionError(f"Unexpected {c['role']}")

        client1 = MockClient(models_cfg, handler_resolved)
        eng1 = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client1)
        out1 = eng1.run_single_mission(mission=copy.deepcopy(mission))
        assert out1.status == STATUS_ACCEPTED_WAIT_OWNER, out1.summary
        assert rev_fb_calls["n"] == 1
        assert "VAL = 2" in (repo / "apps" / "worker" / "esc.py").read_text(encoding="utf-8")

        # Case B: Only when Reviewer explicitly returns physical_blocker does it stop at BLOCKED_WAIT_OWNER
        def handler_physical(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                return {
                    "status": "ready_for_oracle",
                    "files": [{"path": "apps/worker/esc.py", "content": "VAL = 1\n"}],
                }
            if c["role"] == "auditor":
                return {
                    "verdict": "owner",  # even legacy 'owner' from Auditor must route through Reviewer!
                    "blocking_findings": [],
                    "feedback": {"kind": "physical_blocker_check", "message": "Missing hardware token"},
                }
            if c["role"] == "reviewer_feedback":
                return {"resolution": "physical_blocker", "blocker_reason": "Master must plug in physical token."}
            raise AssertionError(f"Unexpected {c['role']}")

        repo2 = _init_temp_git_repo(Path(td) / "r2")
        client2 = MockClient(models_cfg, handler_physical)
        eng2 = OrchestratorEngine(repo_root=repo2, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client2)
        out2 = eng2.run_single_mission(mission=copy.deepcopy(mission))
        assert out2.status == STATUS_BLOCKED_WAIT_OWNER
        assert "physical token" in out2.summary
        assert any(c["role"] == "reviewer_feedback" for c in client2.calls)


def test_branch_safety_delete_paths_audit_diff_resume_and_truncation(
    models_cfg: dict[str, Any], roles_cfg: dict[str, Any]
) -> None:
    """Verify mission/<id> branch safety off main, delete_paths, real diff in A1, --no-batch, --resume, and finish_reason=length."""
    # 1. OpenRouter truncation & Anthropic provider stickiness
    try:
        OpenRouterClient._extract_choice_content(
            {"choices": [{"finish_reason": "length", "message": {"content": "{partial"}}]},
            "anthropic/claude-opus-5.5",
        )
        raise AssertionError("Expected RuntimeError on finish_reason=length")
    except RuntimeError as exc:
        assert "finish_reason=length" in str(exc)
    assert OpenRouterClient._provider_prefs("anthropic/claude-sonnet-5.5", True) == {
        "order": ["Anthropic"],
        "allow_fallbacks": True,
    }

    # 2. Protected main branch safety + delete_paths + real diff in A1 + --no-batch + --resume
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        main_before = subprocess.run(
            ["git", "rev-parse", "main"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()
        (repo / "apps" / "worker").mkdir(parents=True, exist_ok=True)
        (repo / "apps" / "worker" / "stale.py").write_text("OLD = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "add stale"], cwd=repo, check=True, capture_output=True)
        main_after_stale = subprocess.run(
            ["git", "rev-parse", "main"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()
        assert main_before != main_after_stale

        mission = {
            "id": "M-SAFE-1",
            "title": "Branch safety + delete_paths + audit diff + resume",
            "status": "Ready",
            "criteria": {"c1": "replace stale with clean.py"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "final_oracle": ["python3 -m py_compile apps/worker/clean.py"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 -m py_compile apps/worker/clean.py"],
                    "negative_case": "Missing clean fails",
                    "prompt": "Remove stale.py and create clean.py",
                    "status": "Queued",
                },
                {
                    "id": "A1",
                    "kind": "audit",
                    "role": "integration_migration_auditor",
                    "covers": ["all"],
                    "depends_on": ["K1"],
                    "allowed_paths": ["docs/evidence/**"],
                    "oracle": ["python3 -m py_compile apps/worker/clean.py"],
                    "negative_case": "Audit fails if clean missing",
                    "prompt": "Audit K1 diff",
                    "status": "Queued",
                },
            ],
        }

        def handler_interrupt(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                return {
                    "status": "ready_for_oracle",
                    "files": [{"path": "apps/worker/clean.py", "content": "CLEAN_MARKER = 777\n"}],
                    "delete_paths": ["apps/worker/stale.py"],
                }
            if c["role"] == "auditor" and c["card_id"] == "K1":
                assert c["mode"] == "sync", "no_batch=True must force sync!"
                return {"verdict": "pass", "blocking_findings": []}
            if c["role"] == "auditor" and c["card_id"] == "A1":
                assert "CLEAN_MARKER = 777" in c["user_prompt"], "Audit card A1 MUST receive real code/diff, not just --stat!"
                return {
                    "verdict": "rework",
                    "blocking_findings": [{"id": "F1", "file": "apps/worker/clean.py", "symptom": "check", "failing_check": "x", "required_fix": "ok"}],
                }
            if c["role"] == "reviewer_feedback":
                return {"resolution": "physical_blocker", "blocker_reason": "Simulated pause before A1 completes"}
            raise AssertionError(f"Unexpected {c['role']}")

        c1 = MockClient(models_cfg, handler_interrupt)
        e1 = OrchestratorEngine(
            repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=c1, no_batch=True
        )
        out1 = e1.run_single_mission(mission=copy.deepcopy(mission))
        assert out1.status == STATUS_BLOCKED_WAIT_OWNER
        # Local main must NEVER have been mutated! Work happened on mission/m-safe-1
        cur_main = subprocess.run(
            ["git", "rev-parse", "main"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()
        assert cur_main == main_after_stale, "Local main must stay untouched!"
        cur_branch = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()
        assert cur_branch == "mission/m-safe-1"
        assert not (repo / "apps" / "worker" / "stale.py").exists()
        assert (repo / "apps" / "worker" / "clean.py").exists()

        # Resume from saved state: K1 must NOT re-run; only A1 + reviewer_final run!
        saved = json.loads((repo / ".artifacts" / "orchestrator" / "M-SAFE-1-state.json").read_text(encoding="utf-8"))

        def handler_resume(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                raise AssertionError("K1 was already Done and must NOT re-run on --resume!")
            if c["role"] == "auditor":
                assert "CLEAN_MARKER = 777" in c["user_prompt"]
                return {"verdict": "pass", "blocking_findings": []}
            if c["role"] == "reviewer_final":
                assert "mission_diff_stat" in c["user_prompt"], "Reviewer_final must receive diff_stat!"
                return {"verdict": "ACCEPTED", "summary_for_owner": "Resumed and accepted."}
            raise AssertionError(f"Unexpected {c['role']}")

        c2 = MockClient(models_cfg, handler_resume)
        e2 = OrchestratorEngine(
            repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=c2, no_batch=True
        )
        out2 = e2.run_single_mission(resume_state=saved)
        assert out2.status == STATUS_ACCEPTED_WAIT_OWNER, out2.summary

        # Fail-closed batch check: if catalog fetch fails (_batch_capable_cache empty), should_use_batch MUST be False
        fail_client = OpenRouterClient(api_key="k", models_cfg=models_cfg)
        fail_client.fetch_models = lambda: (_ for _ in ()).throw(RuntimeError("network down"))  # type: ignore[method-assign]
        assert not fail_client.should_use_batch("reviewer", "anthropic/claude-opus-5.5", False, True)
        assert not fail_client.should_use_batch("auditor", "google/gemini-4-neon", False, True)


def test_audit_hardening_d1_d2_d6_d7_d9(models_cfg: dict[str, Any], roles_cfg: dict[str, Any]) -> None:
    import os
    from prompts import read_existing_allowed_files
    from worktree import WorktreeManager, run_oracle_cmd, validate_safe_command

    # D-1: allowlist & inline-eval ban & secret stripping
    for bad in (
        "echo ok && rm -rf /",
        "curl https://evil.example",
        "python3 .env.local",
        "git push origin main",
        'python3 -c "print(1)"',
        'node -e "console.log(1)"',
    ):
        try:
            validate_safe_command(bad)
            raise AssertionError(f"Expected ValueError for {bad}")
        except ValueError:
            pass
    old_secret = os.environ.get("OPENROUTER_API_KEY")
    os.environ["OPENROUTER_API_KEY"] = "sk-test-secret-xyz"
    try:
        with tempfile.TemporaryDirectory() as td_sec:
            chk = Path(td_sec) / "chk_env.py"
            chk.write_text("import os\nprint(os.environ.get('OPENROUTER_API_KEY', 'STRIPPED'))\n", encoding="utf-8")
            rc, out = run_oracle_cmd(f"python3 {chk.as_posix()}", Path(td_sec))
            assert rc == 0 and "STRIPPED" in out and "sk-test-secret-xyz" not in out, out
    finally:
        if old_secret is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
        else:
            os.environ["OPENROUTER_API_KEY"] = old_secret

    # D-7: node_modules & binaries skipped by read_existing_allowed_files
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "apps" / "web" / "src").mkdir(parents=True)
        (root / "apps" / "web" / "node_modules" / "pkg").mkdir(parents=True)
        (root / "apps" / "web" / "src" / "main.ts").write_text("export const OK = 1;\n", encoding="utf-8")
        (root / "apps" / "web" / "src" / "sprite.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00")
        (root / "apps" / "web" / "node_modules" / "pkg" / "index.js").write_text("NOPE\n", encoding="utf-8")
        blob = read_existing_allowed_files(root, ["apps/web/**"])
        assert "main.ts" in blob and "NOPE" not in blob and "sprite.png" not in blob

        # D-6: post-oracle scope violation detected
        repo = _init_temp_git_repo(root / "repo")
        wtm = WorktreeManager(repo)
        wt = wtm.create("K9", 1)
        (wt.path / "outside_oracle_file.txt").write_text("oops\n", encoding="utf-8")
        try:
            wtm.verify_worktree_scope(wt, ["apps/worker/**"])
            raise AssertionError("Expected post-oracle scope violation")
        except PermissionError as exc:
            assert "post-oracle" in str(exc)
        wtm.remove_path(wt.path, wt.branch)

    # D-9: model telemetry in owner report
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        mission = {
            "id": "M-TEL",
            "title": "Telemetry check",
            "status": "Ready",
            "criteria": {"c1": "ok"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "final_oracle": ["python3 --version"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 --version"],
                    "negative_case": "fails",
                    "prompt": "ok",
                    "status": "Queued",
                }
            ],
        }

        def h(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                return {"status": "ready_for_oracle", "files": [{"path": "apps/worker/t.py", "content": "X = 1\n"}]}
            if c["role"] == "auditor":
                return {"verdict": "pass", "blocking_findings": []}
            if c["role"] == "reviewer_final":
                return {"verdict": "ACCEPTED", "summary_for_owner": "Telemetry ok."}
            raise AssertionError(c["role"])

        client = MockClient(models_cfg, h)
        eng = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client)
        out = eng.run_single_mission(mission=mission)
        assert out.report_path is not None
        rep_txt = out.report_path.read_text(encoding="utf-8")
        assert "Model telemetry (D-9)" in rep_txt and "cost=`$" in rep_txt

    # D-2: verify_models_against_live detects drift and passes when matching
    vc = OpenRouterClient(api_key="k", models_cfg=models_cfg)
    vc.fetch_models = lambda: [  # type: ignore[method-assign]
        {"id": "openai/gpt-6-luna", "pricing": {"prompt": "1e-7", "completion": "5e-7"}, "context_length": 1050000},
        {"id": "deepseek/deepseek-v4.1-flash-1017", "pricing": {"prompt": "2e-8", "completion": "2e-7"}, "context_length": 1048576},
        {"id": "anthropic/claude-haiku-5.5", "pricing": {"prompt": "1e-6", "completion": "5e-6"}, "context_length": 1000000},
        {"id": "anthropic/claude-sonnet-5.5", "pricing": {"prompt": "2e-6", "completion": "1e-5"}, "context_length": 1000000},
        {"id": "anthropic/claude-opus-5.5", "pricing": {"prompt": "4e-6", "completion": "2e-5"}, "context_length": 1000000},
        {"id": "openai/gpt-6.2-sol", "pricing": {"prompt": "2e-6", "completion": "1e-5"}, "context_length": 1050000},
        {"id": "openai/gpt-6.2-sol:batch", "pricing": {"prompt": "1e-6", "completion": "5e-6"}, "context_length": 1050000},
        {"id": "google/gemini-4-neon", "pricing": {"prompt": "3e-6", "completion": "1.5e-5"}, "context_length": 1048576},
        {"id": "google/gemini-4-neon:batch", "pricing": {"prompt": "1.5e-6", "completion": "7.5e-6"}, "context_length": 1048576},
        {"id": "google/gemini-4-hydrogen", "pricing": {"prompt": "1.5e-6", "completion": "7.5e-6"}, "context_length": 1048576},
        {"id": "google/gemini-4-carbon", "pricing": {"prompt": "4e-6", "completion": "2e-5"}, "context_length": 1048576},
        {"id": "anthropic/claude-sonnet-5.5:batch", "pricing": {"prompt": "1e-6", "completion": "5e-6"}, "context_length": 1000000},
        {"id": "anthropic/claude-opus-5.5:batch", "pricing": {"prompt": "2e-6", "completion": "1e-5"}, "context_length": 1000000},
        {"id": "openai/gpt-6.2-astra", "pricing": {"prompt": "8e-6", "completion": "4e-5"}, "context_length": 1050000},
        {"id": "openai/gpt-6.2-astra:batch", "pricing": {"prompt": "4e-6", "completion": "2e-5"}, "context_length": 1050000},
        {"id": "anthropic/claude-fable-5.2:batch", "pricing": {"prompt": "4e-6", "completion": "2e-5"}, "context_length": 1000000},
    ]
    issues, rows = vc.verify_models_against_live()
    assert not issues, f"Unexpected verify_models issues: {issues}"
    assert len(rows) >= 10
    # Negative test: price drift > 20% detected
    vc_drift = OpenRouterClient(api_key="k", models_cfg=models_cfg)
    vc_drift.fetch_models = lambda: [  # type: ignore[method-assign]
        {"id": "openai/gpt-6-luna", "pricing": {"prompt": "5e-7", "completion": "2e-6"}, "context_length": 1050000},
    ]
    d_issues, _ = vc_drift.verify_models_against_live()
    assert any("drift" in x for x in d_issues), d_issues


def test_phase_exit_gates_declared_persisted_and_validated(
    models_cfg: dict[str, Any], roles_cfg: dict[str, Any]
) -> None:
    """FMC-D-027: phase block declared by Reviewer -> persisted to docs/phases/, P0 superseded."""
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))

        # Fixture seeds exactly one open phase (P0)
        active = load_active_phases(repo)
        assert len(active) == 1 and active[0]["id"] == "P0", active

        # Plan prompt exposes the phase-gate schema and passes active phases through
        sys_p, usr_p = build_reviewer_plan_prompts(
            repo, "# Phases\n", "AGENTS.md", [], roles_cfg=roles_cfg, active_phases=active
        )
        assert "PHASE EXIT GATES" in sys_p
        assert '"active_phases"' in usr_p

        # Unit: require_phase semantics — no open phase + no block fails, block itself validates
        no_block, _ = validate_mission(
            {"id": "M-X", "status": "Ready", "criteria": {"c1": "x"},
             "rehearsal_checks": [{"id": "R1", "command": "python3 --version", "mode": "ready-now"}],
             "final_oracle": ["python3 --version"],
             "cards": [{"id": "K1", "role": "bootstrap_workspace_engineer", "covers": ["c1"],
                        "depends_on": [], "allowed_paths": ["apps/worker/**"], "prompt": "p",
                        "oracle": ["python3 --version"], "negative_case": "n", "status": "Queued"}]},
            models_cfg, roles_cfg, enforce_executable_contract=True,
            require_phase=True, active_phase=None,
        )
        assert any("must declare 'phase' block" in e for e in no_block), no_block

        mission = {
            "id": "M-PHASE-1",
            "title": "Open phase P1 with exit gates",
            "status": "Ready",
            "phase": {
                "id": "P1",
                "title": "Walking Skeleton & Ledger Core",
                "gates_version": 1,
                "gates": [
                    {"id": "G1", "description": "M1 accepted", "commands": []},
                    {"id": "G2", "description": "suite green", "commands": ["python3 --version"]},
                ],
            },
            "criteria": {"c1": "phase opens"},
            "rehearsal_checks": [
                {"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}
            ],
            "final_oracle": ["python3 --version"],
            "cards": [
                {
                    "id": "K1",
                    "kind": "executor",
                    "role": "bootstrap_workspace_engineer",
                    "tier": "cheap",
                    "covers": ["c1"],
                    "depends_on": [],
                    "allowed_paths": ["apps/worker/**"],
                    "oracle": ["python3 --version"],
                    "negative_case": "missing stub fails oracle",
                    "prompt": "Create worker stub",
                    "status": "Queued",
                }
            ],
        }

        def handler(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "executor":
                return {
                    "status": "ready_for_oracle",
                    "files": [{"path": "apps/worker/stub.py", "content": "# stub\n"}],
                }
            if c["role"] == "auditor":
                return {"verdict": "pass", "blocking_findings": []}
            if c["role"] == "reviewer_final":
                return {"verdict": "ACCEPTED", "summary_for_owner": "Фаза открыта, гейты записаны."}
            raise AssertionError(f"Unexpected role {c['role']}")

        client = MockClient(models_cfg, handler)
        eng = OrchestratorEngine(
            repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client, mode="production"
        )
        out = eng.run_single_mission(mission=mission)
        assert out.status == STATUS_ACCEPTED_WAIT_OWNER, out.summary

        # Phase gates persisted on the mission branch and committed (anti-retrofit)
        p1_path = repo / "docs" / "phases" / "P1.json"
        assert p1_path.exists(), "phase record must be persisted to docs/phases/"
        p1 = json.loads(p1_path.read_text(encoding="utf-8"))
        assert p1["id"] == "P1" and p1["status"] == "open"
        assert p1["gates_version"] == 1 and len(p1["gates"]) == 2
        p0 = json.loads((repo / "docs" / "phases" / "P0.json").read_text(encoding="utf-8"))
        assert p0["status"] == "superseded" and p0["superseded_by"] == "P1"
        log = subprocess.run(
            ["git", "log", "--oneline"], cwd=repo, capture_output=True, text=True, check=True
        ).stdout
        assert "chore(phase): open P1" in log

        # Idempotent re-persist (resume path): no duplicate commit
        before = len(log.splitlines())
        eng._persist_phase_block(mission)
        log2 = subprocess.run(
            ["git", "log", "--oneline"], cwd=repo, capture_output=True, text=True, check=True
        ).stdout
        assert len(log2.splitlines()) == before, "identical re-persist must not create a commit"




def test_visual_refs_gate_and_hygiene_ratchet(models_cfg: dict[str, Any], roles_cfg: dict[str, Any]) -> None:
    """FMC-D-029: shipped visuals need refs or an explicit placeholder; hygiene fails on growth."""
    def base_mission(card_extra: dict[str, Any]) -> dict[str, Any]:
        card = {
            "id": "K1",
            "kind": "executor",
            "role": "bootstrap_workspace_engineer",
            "tier": "cheap",
            "covers": ["c1"],
            "depends_on": [],
            "allowed_paths": ["apps/worker/**"],
            "oracle": ["python3 --version"],
            "negative_case": "fails",
            "prompt": "render an icon",
            "status": "Queued",
        }
        card.update(card_extra)
        return {
            "id": "M-VIS",
            "title": "visual gate",
            "status": "Ready",
            "criteria": {"c1": "icon exists"},
            "rehearsal_checks": [{"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}],
            "final_oracle": ["python3 --version"],
            "cards": [card],
        }

    # No visuals at all -> no reference requirement
    errs, _ = validate_mission(base_mission({}), models_cfg, roles_cfg)
    assert not any("visual_refs" in e for e in errs), errs

    # Visual without refs and without placeholder -> rejected
    errs, _ = validate_mission(
        base_mission({"visual_paths": ["apps/worker/icon.png"]}), models_cfg, roles_cfg
    )
    assert any("visual_refs" in e for e in errs), errs

    # Explicit placeholder -> allowed
    errs, _ = validate_mission(
        base_mission({"visual_paths": ["apps/worker/icon.png"], "placeholder": True}),
        models_cfg,
        roles_cfg,
    )
    assert not any("visual_refs" in e for e in errs), errs

    # References declared -> allowed
    errs, _ = validate_mission(
        base_mission(
            {
                "visual_paths": ["apps/worker/icon.png"],
                "visual_refs": ["docs/art/references/02-building-diner.png", "docs/art/STYLE-CARD.md"],
            }
        ),
        models_cfg,
        roles_cfg,
    )
    assert not any("visual_refs" in e for e in errs), errs

    # Unrelated errors must still surface (the gate must not swallow validation)
    bad = base_mission({"visual_paths": ["apps/worker/icon.png"]})
    bad["criteria"] = {}
    errs, _ = validate_mission(bad, models_cfg, roles_cfg)
    assert any("no criteria" in e for e in errs), errs



def test_skill_capture_costs_nothing_and_needs_second_mission(
    models_cfg: dict[str, Any], roles_cfg: dict[str, Any]
) -> None:
    """FMC-D-030: skills are captured for $0 (no extra call) and curated only on repetition."""
    # The curator role must exist and must be able to write skills/ (otherwise A is unimplementable)
    curator = roles_cfg["roles"]["process_curator"]
    assert "skills/**" in curator["allowed_write_globs"], curator["allowed_write_globs"]
    assert curator["default_tier"] == "cheap", "curation must never run on an expensive tier"

    mission = {
        "id": "M-SKILLS",
        "title": "Skill capture",
        "status": "Ready",
        "criteria": {"c1": "ok"},
        "rehearsal_checks": [
            {"id": "R1", "criterion": "c1", "command": "python3 --version", "mode": "ready-now"}
        ],
        "final_oracle": ["python3 -m unittest discover -s apps/worker"],
        "cards": [
            {
                "id": "K1",
                "kind": "executor",
                "role": "bootstrap_workspace_engineer",
                "tier": "cheap",
                "covers": ["c1"],
                "depends_on": [],
                "allowed_paths": ["apps/worker/**"],
                "oracle": ["python3 -m unittest discover -s apps/worker"],
                "negative_case": "no output fails",
                "prompt": "write a file",
                "status": "Queued",
            }
        ],
    }

    def handler(c: dict[str, Any]) -> dict[str, Any]:
        if c["role"] == "executor":
            return {
                "status": "ready_for_oracle",
                "files": [{"path": "apps/worker/x.txt", "content": "hello\n"}],
                "notes": "wrote file",
                "skill_candidates": [
                    {
                        "slug": "Pytest On PEP 668",
                        "why": "pytest refused to install; had to run the test file directly",
                        "commands": ["python3 tools/orchestrator/test_engine.py"],
                    }
                ],
            }
        if c["role"] == "auditor":
            return {"verdict": "pass", "blocking_findings": []}
        if c["role"] == "reviewer_final":
            return {"verdict": "ACCEPTED", "summary_for_owner": "ok"}
        raise AssertionError(f"Unexpected role {c['role']}")

    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))
        client = MockClient(models_cfg, handler)
        eng = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client)
        calls_before = [c["role"] for c in client.calls]
        out = eng.run_single_mission(mission=copy.deepcopy(mission))
        assert out.status == STATUS_ACCEPTED_WAIT_OWNER, out.status
        # No extra model call for capture: the executor answer was already being produced.
        assert "skill_curator" not in [c["role"] for c in client.calls], "capture must not call a model"
        assert [c["role"] for c in client.calls][: len(calls_before)] == calls_before
        # Nothing else was invoked for capture: same call set as a mission without candidates.

        inbox = eng.skill_inbox_path()
        assert inbox.exists(), "capture inbox must be written by the engine"
        data = json.loads(inbox.read_text(encoding="utf-8"))
        entry = data["candidates"]["pytest-on-pep-668"]
        assert entry["missions"] == ["M-SKILLS"], entry
        assert entry["roles"] == ["bootstrap_workspace_engineer"], entry
        assert entry["commands"] == ["python3 tools/orchestrator/test_engine.py"], entry
        # One mission is not repetition -> not due. That is the money-saving part.
        assert entry["needs_curation"] is False, entry

        # Second distinct mission reports the same skill -> now it is due for a cheap card
        eng._record_skill_candidates(
            "M-SKILLS-2",
            "K2",
            "backend_auth_engineer",
            {
                "skill_candidates": [
                    {"slug": "pytest-on-pep-668", "why": "same trap again", "commands": ["python3 -m pytest -q"]}
                ]
            },
        )
        data = json.loads(inbox.read_text(encoding="utf-8"))
        entry = data["candidates"]["pytest-on-pep-668"]
        assert entry["missions"] == ["M-SKILLS", "M-SKILLS-2"], entry
        assert entry["needs_curation"] is True, entry
        assert "python3 -m pytest -q" in entry["commands"], entry

        # Same mission reporting twice must not fake repetition
        eng2 = OrchestratorEngine(repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client)
        eng2._record_skill_candidates(
            "M-SKILLS", "K1", "bootstrap_workspace_engineer", {"skill_candidates": [{"slug": "pytest-on-pep-668"}]}
        )
        data = json.loads(inbox.read_text(encoding="utf-8"))
        assert data["candidates"]["pytest-on-pep-668"]["missions"] == ["M-SKILLS", "M-SKILLS-2"]


def test_provider_switch_contract_and_402_block(
    models_cfg: dict[str, Any], roles_cfg: dict[str, Any]
) -> None:
    """FMC-D-028: provider block drives base_url/key env, batch fails closed, and HTTP 402 blocks."""
    # Ratified auditor: Fable primary + cross-family Carbon (High) fallback
    pa = models_cfg["dev_tiers"]["phase_auditor"]
    assert pa["primary"] == "anthropic/claude-fable-5.2"
    assert pa["fallback"] == "google/gemini-4-carbon"
    assert pa["fallback_reasoning"] == "high"

    # 1. Provider runtime resolution (defaults keep OpenRouter working with an older models.json)
    assert resolve_provider_runtime({}) == (
        "openrouter",
        "https://openrouter.ai/api/v1",
        "OPENROUTER_API_KEY",
    )
    name, base_url, key_env = resolve_provider_runtime(models_cfg)
    assert (name, base_url, key_env) == (
        "nanogpt",
        "https://api.nano-gpt.com/api/v1",
        "NANO_GPT_API_KEY",
    ), (name, base_url, key_env)
    assert provider_supports_mode(models_cfg, "sync-free") is False
    assert provider_supports_mode(models_cfg, "production") is True
    assert provider_supports_mode({}, "sync-free") is True
    assert validate_models_config(models_cfg) == []

    for broken in (
        {**models_cfg, "provider": {"name": "nanogpt", "base_url": "https://api.nano-gpt.com/api/v1"}},
        {**models_cfg, "provider": {"name": "x", "base_url": "http://insecure.example/v1", "api_key_env": "K"}},
        {**models_cfg, "provider": {"name": "x", "base_url": "https://a.example/v1", "api_key_env": "K",
                                    "batch_supported": "yes"}},
    ):
        assert validate_models_config(broken), f"provider block must be validated: {broken['provider']}"

    # 1b. One-run env override: LLM_PROVIDER/LLM_BASE_URL rebuild the effective provider block
    eff, eff_name, eff_base, eff_key = apply_provider_env_overrides(
        models_cfg,
        {"LLM_PROVIDER": "openrouter", "LLM_BASE_URL": "https://openrouter.ai/api/v1", "LLM_API_KEY": "x"},
    )
    assert (eff_name, eff_base, eff_key) == ("openrouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY")
    assert eff["provider"]["batch_supported"] is True, "OpenRouter override re-enables its native batch"
    assert models_cfg["provider"]["name"] == "nanogpt", "override must not mutate the loaded config"
    assert provider_supports_mode(eff, "sync-free") is True

    # 2. Client honors the provider block; batch is fail-closed on a provider without wired batch
    client = OpenRouterClient(api_key="k", models_cfg=models_cfg, base_url=base_url, api_key_env=key_env)
    assert client.base_url == base_url and client.provider_name == "nanogpt"
    assert client.provider_batch_supported is False
    assert client.should_use_batch("auditor", "google/gemini-4-carbon", False, True) is False

    or_cfg = copy.deepcopy(models_cfg)
    del or_cfg["provider"]
    or_client = OpenRouterClient(api_key="k", models_cfg=or_cfg)
    or_client._batch_capable_cache = {"google/gemini-4-carbon", "anthropic/claude-fable-5.2"}
    assert or_client.provider_batch_supported is True
    assert or_client.should_use_batch("auditor", "google/gemini-4-carbon", False, True) is True

    # 3. Exhausted balance must stop the mission as BLOCKED_WAIT_OWNER instead of retrying attempts
    with tempfile.TemporaryDirectory() as td:
        repo = _init_temp_git_repo(Path(td))

        def handler(c: dict[str, Any]) -> dict[str, Any]:
            if c["role"] == "reviewer_plan":
                return {
                    "mission": {
                        "id": "M-402",
                        "title": "Balance exhaustion stop",
                        "status": "Ready",
                        "criteria": {"c1": "math works"},
                        "rehearsal_checks": [
                            {
                                "id": "R1",
                                "criterion": "c1",
                                "command": "python3 --version",
                                "mode": "ready-now",
                            }
                        ],
                        "final_oracle": ["python3 -m unittest discover -s packages/contracts"],
                        "cards": [
                            {
                                "id": "K1",
                                "kind": "executor",
                                "role": "bootstrap_workspace_engineer",
                                "tier": "cheap",
                                "covers": ["c1"],
                                "depends_on": [],
                                "allowed_paths": ["packages/contracts/**"],
                                "oracle": ["python3 -m unittest discover -s packages/contracts"],
                                "negative_case": "Broken add() fails test_math_ok",
                                "prompt": "Create math + test",
                                "status": "Queued",
                            }
                        ],
                    }
                }
            if c["role"] == "executor":
                raise InsufficientBalanceError("nanogpt HTTP 402 (insufficient balance): no credit")
            raise AssertionError(f"Unexpected role {c['role']}")

        client402 = MockClient(models_cfg, handler)
        eng = OrchestratorEngine(
            repo_root=repo, models_cfg=models_cfg, roles_cfg=roles_cfg, client=client402, mode="production"
        )
        out = eng.run_single_mission(completed_missions=[])
        assert out.status == STATUS_BLOCKED_WAIT_OWNER, out.summary
        assert "HTTP 402" in out.summary and "balance exhausted" in out.summary, out.summary
        assert sum(1 for c in client402.calls if c["role"] == "executor") == 1, "402 must not burn attempts"


def main() -> int:
    models_cfg = load_json(ORCH_DIR / "models.json")
    roles_cfg = load_json(ORCH_DIR / "roles.json")
    test_happy_path_and_batch_vs_vision_routing(models_cfg, roles_cfg)
    test_b0_blocks_before_executor(models_cfg, roles_cfg)
    test_feedback_to_reviewer_and_empty_findings_pass(models_cfg, roles_cfg)
    test_escalation_claim_freeze_and_3rd_family_arbiter(models_cfg, roles_cfg)
    test_hard_stop_after_3_attempts(models_cfg, roles_cfg)
    test_scope_violation_rejected(models_cfg, roles_cfg)
    test_empty_final_oracle_and_empty_diff_fail(models_cfg, roles_cfg)
    test_audit_cross_family_and_need_files_and_daily_cap(models_cfg, roles_cfg)
    test_claude_temperature_omitted_and_zero_double_spend_batch(models_cfg)
    test_auditor_cannot_bypass_reviewer_to_owner(models_cfg, roles_cfg)
    test_branch_safety_delete_paths_audit_diff_resume_and_truncation(models_cfg, roles_cfg)
    test_audit_hardening_d1_d2_d6_d7_d9(models_cfg, roles_cfg)
    test_phase_exit_gates_declared_persisted_and_validated(models_cfg, roles_cfg)
    test_provider_switch_contract_and_402_block(models_cfg, roles_cfg)
    test_visual_refs_gate_and_hygiene_ratchet(models_cfg, roles_cfg)
    test_skill_capture_costs_nothing_and_needs_second_mission(models_cfg, roles_cfg)
    print(
        "test_engine: PASS (16/16 end-to-end & regression scenarios: 1-mission stop, batch/vision routing, "
        "B0 block, feedback->Reviewer, escalation+claim-freeze+3rd-family Arbiter, HARD_BLOCKED cap=3, "
        "scope guard, empty-diff/final_oracle guard, cross-family audit + need_files + DEV_DAILY_CAP_USD, "
        "Claude temperature omission + zero-double-spend batch, Reviewer sovereignty over Auditor, "
        "protected main safety + delete_paths + A1 real diff + --no-batch + --resume + length truncation + "
        "D-1/D-2/D-6/D-7/D-9, FMC-D-027 phase exit gates persist, FMC-D-028 provider switch + "
        "HTTP 402 stop, FMC-D-029 visual refs gate, FMC-D-030 free skill capture + repetition threshold)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
