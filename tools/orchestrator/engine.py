#!/usr/bin/env python3
"""
FreeMarket City · Local Orchestrator Execution Engine (FMC-D-022).

Implements:
- Cycle: Reviewer plans strictly 1 mission -> B0 Oracle Rehearsal -> Worktree Executors ->
  Cross-family Auditors (:batch / vision sync) -> 3-attempt Anti-Ping-Pong + 3rd-family Arbiter ->
  G2 Final Oracle -> Reviewer Acceptance -> HARD STOP (MISSION_ACCEPTED_WAIT_OWNER).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ORCH_DIR = Path(__file__).resolve().parent
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from openrouter import InsufficientBalanceError, OpenRouterClient, extract_json_payload  # noqa: E402
from orchestrator import (  # noqa: E402
    load_active_phases,
    render_html_board,
    resolve_arbiter_model,
    resolve_card_routing,
    resolve_escalated_tier,
    validate_mission,
)
from prompts import (  # noqa: E402
    build_arbiter_prompts,
    build_auditor_prompts,
    build_executor_prompts,
    build_reviewer_feedback_prompts,
    build_reviewer_final_prompts,
    build_reviewer_plan_prompts,
    build_reviewer_rehearsal_fix_prompts,
    read_context_files,
    read_existing_allowed_files,
)
from worktree import WorktreeManager, normalize_rel_path, run_cmd, run_oracle_cmd  # noqa: E402

STATUS_ACCEPTED_WAIT_OWNER = "MISSION_ACCEPTED_WAIT_OWNER"
STATUS_BLOCKED_WAIT_OWNER = "BLOCKED_WAIT_OWNER"
STATUS_ERROR = "ABORTED_ERROR"


@dataclass
class RunOutcome:
    status: str
    mission_id: str
    cost_usd: float
    summary: str
    report_path: Path | None = None

    @property
    def exit_code(self) -> int:
        if self.status == STATUS_ACCEPTED_WAIT_OWNER:
            return 0
        if self.status == STATUS_BLOCKED_WAIT_OWNER:
            return 2
        return 1


def _slugify(value: str) -> str:
    """kebab-case a candidate name; empty string means 'not usable'."""
    value = value.strip().lower()
    out: list[str] = []
    for ch in value:
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    return "".join(out).strip("-")[:64]


class OrchestratorEngine:
    """Deterministic state machine driving Reviewer, Executors, Auditors, and Arbiter."""

    def __init__(
        self,
        *,
        repo_root: Path,
        models_cfg: dict[str, Any],
        roles_cfg: dict[str, Any],
        client: OpenRouterClient,
        mode: str = "production",  # "production" | "sync-free"
        no_batch: bool = False,
        budget_cap_usd: float | None = None,
        daily_cap_usd: float | None = None,
        state_dir: Path | None = None,
        log_fn: Callable[[str], None] = print,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.models_cfg = models_cfg
        self.roles_cfg = roles_cfg
        self.client = client
        self.mode = mode
        self.no_batch = no_batch
        guardrails = models_cfg.get("game_runtime", {}).get("budget_guardrails_usd", {})
        self.budget_cap_usd = (
            budget_cap_usd
            if budget_cap_usd is not None
            else float(guardrails.get("dev_phase_cap", 15.0))
        )
        env_daily = os.environ.get("DEV_DAILY_CAP_USD", "").strip()
        self.daily_cap_usd = (
            daily_cap_usd
            if daily_cap_usd is not None
            else float(env_daily) if env_daily else float(guardrails.get("dev_daily_cap", 5.0))
        )
        self.state_dir = state_dir or (self.repo_root / ".artifacts" / "orchestrator")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self.client.ledger.daily_spend_path is None:
            self.client.ledger.daily_spend_path = self.state_dir / "daily-spend.json"
        self.wt_mgr = WorktreeManager(self.repo_root)
        self.log = log_fn
        self._free_pool: list[str] | None = None

    def _prefer_batch(self) -> bool:
        return self.mode == "production" and not self.no_batch

    def _invoke_with_batch_persist(
        self,
        *,
        mission_id: str,
        state: dict[str, Any],
        **kwargs: Any,
    ) -> Any:
        def _on_batch(bid: str, model_name: str) -> None:
            state["active_batch"] = {
                "batch_id": bid,
                "model": model_name,
                "role": kwargs.get("role"),
                "card_id": kwargs.get("card_id"),
            }
            self._save_state(mission_id, state)

        res = self.client.invoke(on_batch_created=_on_batch, **kwargs)
        if "active_batch" in state:
            state.pop("active_batch", None)
            self._save_state(mission_id, state)
        return res

    def _get_free_pool(self) -> list[str]:
        if self._free_pool is None:
            raw = self.client.fetch_free_models()
            pref = [
                "nvidia/nemotron-3-ultra-550b-a55b:free",
                "baidu/ernie-5.5-flash-preview:free",
                "google/gemma-4-31b-it:free",
                "nvidia/nemotron-3.5-lightning:free",
                "recursive/flint-v1.1:free",
                "google/gemma-4-26b-a4b-it:free",
                "particle-ai/particle-1:free",
            ]
            ordered = [m for m in pref if m in raw] + [
                m for m in raw if m not in pref and "1.7b" not in m
            ]
            self._free_pool = ordered or raw
        return self._free_pool

    def _pick_models_for_role(
        self,
        role_kind: str,
        tier: str = "standard",
        used_families: set[str] | None = None,
        heavy: bool = False,
        routine_card: bool = False,
    ) -> tuple[list[str], str, str | None, int]:
        """Return (ordered_models, primary_family, reasoning_effort, max_context_tokens)."""
        used = used_families or set()
        if self.mode == "sync-free":
            pool = self._get_free_pool()
            if not pool:
                raise RuntimeError("No :free models available on OpenRouter")
            disjoint = [m for m in pool if m.split("/")[0] not in used]
            chosen = disjoint or pool
            return chosen[:6], chosen[0].split("/")[0], None, 128000

        dev_tiers = self.models_cfg["dev_tiers"]
        if role_kind == "reviewer":
            cfg = dev_tiers["reviewer"]
            cands = [cfg["primary"]]
            if cfg.get("fallback"):
                cands.append(cfg["fallback"])
            return cands, cfg.get("family", "anthropic"), None, 200000

        if role_kind == "arbiter":
            arb_pool = dev_tiers["arbiter"].get(
                "heavy_escalation" if heavy else "candidates", []
            )
            disjoint = [c["model"] for c in arb_pool if c["family"] not in used]
            if not disjoint:
                disjoint = [c["model"] for c in dev_tiers["arbiter"].get("candidates", [])]
            return disjoint, disjoint[0].split("/")[0], None, 200000

        if role_kind == "auditor":
            cross_map = dev_tiers.get("audit_cross_family", {})
            if "anthropic" in used:
                rule = cross_map.get("when_executor_family_in_anthropic", {})
            elif "google" in used:
                rule = cross_map.get("when_executor_family_in_google", {})
            else:
                rule = cross_map.get("when_executor_family_in_openai_or_deepseek", {})

            ordered: list[str] = []
            if routine_card and rule.get("routine_primary"):
                ordered.append(str(rule["routine_primary"]))
            if rule.get("primary"):
                ordered.append(str(rule["primary"]))
            if rule.get("fallback"):
                ordered.append(str(rule["fallback"]))
            for c in dev_tiers.get("audit_candidates", []):
                if c["family"] not in used and c["model"] not in ordered:
                    if c.get("routine_only") and not routine_card:
                        continue
                    ordered.append(str(c["model"]))
            if not ordered:
                ordered = [str(c["model"]) for c in dev_tiers.get("audit_candidates", [])]
            # Filter out any model whose family collides with used if disjoint exists
            disjoint_only = [m for m in ordered if m.split("/")[0] not in used]
            final = disjoint_only or ordered
            return final, final[0].split("/")[0], None, 200000

        # Executor
        cfg = dev_tiers[tier]
        cands = [cfg["primary"]]
        if cfg.get("fallback"):
            cands.append(cfg["fallback"])
        if cfg.get("secondary_fallback"):
            cands.append(cfg["secondary_fallback"])
        if heavy and cfg.get("escalation_ceiling"):
            cands.insert(0, cfg["escalation_ceiling"])
        effort = cfg.get("fallback_reasoning") if heavy else None
        max_ctx = int(cfg.get("max_context_tokens", 200000))
        return cands, cfg.get("family", "openai"), effort, max_ctx

    def _check_budget(self, mission_id: str) -> RunOutcome | None:
        if self.client.ledger.total_cost_usd >= self.budget_cap_usd:
            return RunOutcome(
                status=STATUS_BLOCKED_WAIT_OWNER,
                mission_id=mission_id,
                cost_usd=self.client.ledger.total_cost_usd,
                summary=(
                    f"Phase/run budget cap hit: spent ${self.client.ledger.total_cost_usd:.4f} "
                    f">= cap ${self.budget_cap_usd:.2f}."
                ),
            )
        daily_spent = self.client.ledger.load_daily_spend()
        if daily_spent >= self.daily_cap_usd:
            return RunOutcome(
                status=STATUS_BLOCKED_WAIT_OWNER,
                mission_id=mission_id,
                cost_usd=self.client.ledger.total_cost_usd,
                summary=(
                    f"Daily budget cap hit (UTC): spent ${daily_spent:.4f} "
                    f">= DEV_DAILY_CAP_USD ${self.daily_cap_usd:.2f}."
                ),
            )
        return None

    def _save_state(self, mission_id: str, state: dict[str, Any]) -> Path:
        p = self.state_dir / f"{mission_id}-state.json"
        p.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return p

    def _persist_phase_block(self, mission: dict[str, Any]) -> None:
        """FMC-D-027: persist phase exit gates to docs/phases/<id>.json at phase start (anti-retrofit).

        A new phase declaration supersedes any other open phase (single active phase invariant).
        Idempotent on resume: identical open record -> no write, no commit.
        """
        phase = mission.get("phase")
        if not isinstance(phase, dict):
            return
        pid = str(phase.get("id") or "").strip()
        if not pid:
            return
        phases_dir = self.repo_root / "docs" / "phases"
        phases_dir.mkdir(parents=True, exist_ok=True)
        record = dict(phase)
        record["status"] = str(phase.get("status") or "open")
        changed: list[str] = []
        for other in sorted(phases_dir.glob("*.json")):
            if other.name == f"{pid}.json":
                continue
            try:
                data = json.loads(other.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if str(data.get("status", "open")) == "open":
                data["status"] = "superseded"
                data["superseded_by"] = pid
                other.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                changed.append(other.name)
        target = phases_dir / f"{pid}.json"
        if target.exists():
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing = None
            if (
                isinstance(existing, dict)
                and existing.get("gates_version") == record.get("gates_version")
                and existing.get("gates") == record.get("gates")
                and str(existing.get("status", "open")) == "open"
            ):
                if not changed:
                    return  # already persisted (resume)
                target = None  # only superseded files changed
        if target is not None:
            target.write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            changed.append(f"{pid}.json")
        if not changed:
            return
        rc_add, out_add = run_cmd(["git", "add", "--", "docs/phases"], self.repo_root)
        if rc_add != 0:
            raise RuntimeError(f"git add docs/phases failed: {out_add}")
        rc_c, out_c = run_cmd(
            [
                "git",
                "commit",
                "-m",
                f"chore(phase): open {pid} - exit gates v{record.get('gates_version', 1)}",
            ],
            self.repo_root,
        )
        if rc_c != 0:
            raise RuntimeError(f"git commit phase gates failed: {out_c}")
        self.log(f"[{pid}] exit gates persisted: docs/phases/{pid}.json")

    def _write_owner_report(
        self,
        mission: dict[str, Any],
        status: str,
        summary: str,
        state: dict[str, Any],
    ) -> Path:
        mid = str(mission.get("id", "M"))
        board_path = self.state_dir / "board.html"
        _, enriched = validate_mission(mission, self.models_cfg, self.roles_cfg)
        board_path.write_text(
            render_html_board([(mid, mission.get("status", "Ready"), enriched)]),
            encoding="utf-8",
        )
        rep = self.state_dir / f"{mid}-owner-report.md"
        cost_by_role: dict[str, float] = {}
        by_model: dict[str, dict[str, Any]] = {}
        cost_by_card: dict[str, float] = {}
        for call in self.client.ledger.calls:
            rk = str(call.get("role") or "unknown")
            mk = str(call.get("model") or "unknown")
            ck = str(call.get("card_id") or "—")
            c_usd = float(call.get("cost_usd") or 0.0)
            pt = int(call.get("prompt_tokens") or 0)
            ct = int(call.get("completion_tokens") or 0)
            ca = int(call.get("cached_tokens") or 0)
            cost_by_role[rk] = round(cost_by_role.get(rk, 0.0) + c_usd, 6)
            cost_by_card[ck] = round(cost_by_card.get(ck, 0.0) + c_usd, 6)
            m_rec = by_model.setdefault(mk, {"calls": 0, "pt": 0, "ct": 0, "ca": 0, "cost": 0.0})
            m_rec["calls"] += 1
            m_rec["pt"] += pt
            m_rec["ct"] += ct
            m_rec["ca"] += ca
            m_rec["cost"] = round(m_rec["cost"] + c_usd, 6)
        role_lines = [f"  - `{rk}`: `${val:.4f}`" for rk, val in sorted(cost_by_role.items())]
        model_lines = [
            f"  - `{mk}`: calls={v['calls']}, in={v['pt']}, out={v['ct']}, cached={v['ca']}, cost=`${v['cost']:.4f}`"
            for mk, v in sorted(by_model.items())
        ]
        lines = [
            f"# {mid} · {mission.get('title', '')}",
            "",
            f"- **Outcome:** `{status}`",
            f"- **Run OpenRouter cost:** `${self.client.ledger.total_cost_usd:.4f}`",
            *(role_lines or ["  - `(no calls recorded)`"]),
            "- **Model telemetry (D-9):**",
            *(model_lines or ["  - `(no model calls recorded)`"]),
            f"- **Daily spend (UTC):** `${self.client.ledger.load_daily_spend():.4f}` / `${self.daily_cap_usd:.2f}`",
            f"- **Cached input tokens:** `{self.client.ledger.total_cached_tokens}`",
            f"- **Reworks:** `{state.get('rework_total', 0)}`",
            f"- **Board:** `{board_path}`",
            "",
            "## Summary",
            summary,
            "",
            "## Card Outcomes",
        ]
        for cid, info in state.get("card_outcomes", {}).items():
            c_cost = cost_by_card.get(cid, 0.0)
            lines.append(
                f"- **{cid}:** `{info.get('status')}` (attempts={info.get('attempts')}, cost=`${c_cost:.4f}`)"
            )
        rep.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return rep

    def _plan_single_mission(self, completed_missions: list[str]) -> dict[str, Any]:
        phases_path = self.repo_root / "docs" / "product" / "PHASES.md"
        phases_doc = phases_path.read_text(encoding="utf-8") if phases_path.exists() else ""
        _, tree_out = run_cmd(["git", "ls-files"], self.repo_root)
        active_phases = load_active_phases(self.repo_root)
        backlog_path = self.repo_root / "docs" / "product" / "BACKLOG.md"
        backlog_md = backlog_path.read_text(encoding="utf-8") if backlog_path.exists() else ""
        validation_feedback = ""
        for _ in range(2):
            sys_p, user_p = build_reviewer_plan_prompts(
                self.repo_root,
                phases_doc,
                tree_out[:8000],
                completed_missions,
                roles_cfg=self.roles_cfg,
                validation_feedback=validation_feedback,
                active_phases=active_phases,
                backlog_md=backlog_md[:6000],
            )
            models, _, _, _ = self._pick_models_for_role("reviewer")
            res = self.client.invoke(
                role="reviewer_plan",
                role_kind="reviewer",
                card_id="PLAN",
                models=models,
                system_prompt=sys_p,
                user_prompt=user_p,
                prefer_batch=False,
                max_tokens=32768,
                timeout_sec=600,
            )
            payload = extract_json_payload(res.content)
            mission = payload.get("mission") or payload
            if not isinstance(mission, dict) or "cards" not in mission:
                validation_feedback = "Response missing 'mission.cards' dict"
                continue
            errs, _ = validate_mission(
                mission,
                self.models_cfg,
                self.roles_cfg,
                enforce_executable_contract=True,
                require_phase=True,
                active_phase=(active_phases[0] if active_phases else None),
            )
            if not errs:
                return mission
            validation_feedback = "; ".join(errs)
        raise ValueError(f"Reviewer plan failed validation: {validation_feedback}")

    SKILL_INBOX_MIN_MISSIONS = 2

    def skill_inbox_path(self) -> Path:
        return self.state_dir / "skills-inbox.json"

    def _load_skill_inbox(self) -> dict[str, Any]:
        path = self.skill_inbox_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"schema": 1, "candidates": {}}
        if not isinstance(data, dict):
            return {"schema": 1, "candidates": {}}
        if not isinstance(data.get("candidates"), dict):
            data["candidates"] = {}
        data["schema"] = 1
        return data

    def _record_skill_candidates(
        self, mission_id: str, card_id: str, role: str, payload: dict[str, Any]
    ) -> list[str]:
        """FMC-D-030: capture skill candidates for $0.

        The executor only OPTIONALLY adds a `skill_candidates` array to the JSON answer it
        already returns, so this costs a few dozen output tokens and triggers no extra model
        call, no extra card and no extra mission. Nothing is written to `skills/` here: a
        candidate becomes a curation card only when the SAME skill is reported by two
        different missions, which is the mechanical version of "after 2-3 manual runs".
        """
        raw = payload.get("skill_candidates")
        if not isinstance(raw, list) or not raw:
            return []
        data = self._load_skill_inbox()
        bucket: dict[str, Any] = data["candidates"]
        due: list[str] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            slug = _slugify(str(item.get("slug") or item.get("name") or ""))
            if not slug:
                continue
            entry = bucket.setdefault(
                slug,
                {"slug": slug, "why": "", "commands": [], "missions": [], "cards": [], "roles": []},
            )
            why = str(item.get("why") or item.get("trigger") or "").strip()
            if why and not entry.get("why"):
                entry["why"] = why[:600]
            for cmd in item.get("commands") or []:
                cmd = str(cmd).strip()[:300]
                if cmd and cmd not in entry["commands"]:
                    entry["commands"].append(cmd)
            if str(mission_id) not in entry["missions"]:
                entry["missions"].append(str(mission_id))
            tag = f"{mission_id}:{card_id}"
            if tag not in entry["cards"]:
                entry["cards"].append(tag)
            if role and role not in entry["roles"]:
                entry["roles"].append(role)
            entry["needs_curation"] = len(entry["missions"]) >= self.SKILL_INBOX_MIN_MISSIONS
            if entry["needs_curation"]:
                due.append(slug)
        try:
            self.skill_inbox_path().parent.mkdir(parents=True, exist_ok=True)
            self.skill_inbox_path().write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            self.log(f"[{mission_id}] skill capture skipped (inbox not writable): {exc}")
            return []
        if due:
            self.log(f"[{mission_id}] skills due for curation: {sorted(set(due))}")
        return due

    def _run_b0_rehearsal(
        self, mission: dict[str, Any], state: dict[str, Any]
    ) -> tuple[bool, dict[str, Any], str]:
        """
        Two-layer B0 Oracle Rehearsal BEFORE issuing K1..Kn:
        Layer 1: strict executable contract & static DAG validation.
        Layer 2: executable environment/precondition checks on current main.
        """
        mid = str(mission.get("id", "M"))
        for loop in range(1, 4):
            active = load_active_phases(self.repo_root)
            errs, _ = validate_mission(
                mission,
                self.models_cfg,
                self.roles_cfg,
                enforce_executable_contract=True,
                require_phase=True,
                active_phase=(active[0] if active else None),
            )
            rehearsal_results: list[dict[str, Any]] = []
            if errs:
                rehearsal_results.append(
                    {"id": "L1-static", "status": "blocked", "detail": "; ".join(errs)}
                )
            else:
                checks = mission.get("rehearsal_checks") or []
                for chk in checks:
                    cmd = str(chk.get("command", "")).strip()
                    mode = chk.get("mode", "ready-now")
                    if not cmd:
                        rehearsal_results.append(
                            {"id": chk.get("id"), "status": "blocked", "detail": "empty command"}
                        )
                        continue
                    if mode == "ready-now":
                        try:
                            rc, out = run_oracle_cmd(cmd, self.repo_root, timeout_sec=120)
                        except ValueError as exc:
                            rc, out = 1, f"Unsafe command blocked (D-1): {exc}"
                        st = "ready-now" if rc == 0 else "blocked"
                        rehearsal_results.append(
                            {"id": chk.get("id"), "status": st, "rc": rc, "output": out[-500:]}
                        )
                    else:
                        prog = cmd.split()[0]
                        if prog in {"python", "python3"}:
                            found = sys.executable
                        else:
                            found = shutil.which(prog)
                        if found:
                            rehearsal_results.append(
                                {"id": chk.get("id"), "status": "future-card-ready", "tool": found}
                            )
                        else:
                            rehearsal_results.append(
                                {
                                    "id": chk.get("id"),
                                    "status": "blocked",
                                    "detail": f"Required CLI tool '{prog}' not found on host",
                                }
                            )

            blocked = [r for r in rehearsal_results if r["status"] == "blocked"]
            state["b0_rehearsal"] = rehearsal_results
            self._save_state(mid, state)
            if not blocked:
                self.log(f"[{mid}] B0 Oracle Rehearsal PASS ({len(rehearsal_results)} checks)")
                return True, mission, ""

            self.log(f"[{mid}] B0 Oracle Rehearsal blocked (loop {loop}): {blocked}")
            if loop == 3:
                return False, mission, f"B0 blocked after {loop} attempts: {blocked}"

            sys_p, user_p = build_reviewer_rehearsal_fix_prompts(mission, rehearsal_results)
            rev_models, _, _, _ = self._pick_models_for_role("reviewer")
            res = self._invoke_with_batch_persist(
                mission_id=mid,
                state=state,
                role="reviewer_b0_fix",
                role_kind="reviewer",
                card_id="B0",
                models=rev_models,
                system_prompt=sys_p,
                user_prompt=user_p,
                prefer_batch=False,
                max_tokens=32768,
                timeout_sec=600,
            )
            fix = extract_json_payload(res.content)
            if fix.get("resolution") == "physical_blocker":
                return False, mission, str(fix.get("blocker_reason") or blocked)
            if isinstance(fix.get("mission"), dict):
                mission = fix["mission"]
                state["mission"] = mission
                self._persist_phase_block(mission)  # Reviewer may have added the phase block here
            else:
                return False, mission, f"Reviewer could not revise blocked B0: {blocked}"

        return False, mission, "B0 rehearsal failed"

    def _resolve_feedback_with_reviewer(
        self,
        mission: dict[str, Any],
        card: dict[str, Any],
        sender_role: str,
        feedback: dict[str, Any],
        state: dict[str, Any],
    ) -> tuple[str, str]:
        """Route agent question/proposal/spec_conflict to Reviewer (never Owner unless physical)."""
        sys_p, user_p = build_reviewer_feedback_prompts(mission, card, sender_role, feedback)
        rev_models, _, _, _ = self._pick_models_for_role("reviewer")
        res = self.client.invoke(
            role="reviewer_feedback",
            role_kind="reviewer",
            card_id=str(card.get("id")),
            models=rev_models,
            system_prompt=sys_p,
            user_prompt=user_p,
            prefer_batch=False,
        )
        ans = extract_json_payload(res.content)
        state.setdefault("feedback_log", []).append(
            {
                "card_id": card.get("id"),
                "sender": sender_role,
                "feedback": feedback,
                "reviewer_response": ans,
            }
        )
        resolution = str(ans.get("resolution", "answer"))
        if resolution == "physical_blocker":
            return "physical_blocker", str(ans.get("blocker_reason") or ans.get("answer") or "Physical blocker")
        if resolution == "revise_card":
            cid = str(card.get("id"))
            cstate = state["card_outcomes"].setdefault(cid, {"attempts": 0, "spec_revisions": 0})
            if cstate.get("spec_revisions", 0) < int(
                self.models_cfg["retry_policy"].get("max_spec_revisions_per_card", 1)
            ):
                cstate["spec_revisions"] = cstate.get("spec_revisions", 0) + 1
                if ans.get("updated_prompt"):
                    card["prompt"] = ans["updated_prompt"]
                if ans.get("updated_oracle"):
                    card["oracle"] = ans["updated_oracle"]
        return resolution, str(ans.get("answer") or "")

    def _run_card_oracles(self, cwd: Path, commands: list[str]) -> tuple[bool, list[dict[str, Any]]]:
        if not commands:
            return False, [{"command": "(missing)", "rc": 1, "output": "No oracle commands declared"}]
        results: list[dict[str, Any]] = []
        all_ok = True
        for cmd in commands:
            try:
                rc, out = run_oracle_cmd(cmd, cwd, timeout_sec=300)
            except ValueError as exc:
                rc, out = 1, f"Unsafe command blocked (D-1): {exc}"
            results.append({"command": cmd, "rc": rc, "output": out[-2500:]})
            if rc != 0:
                all_ok = False
        return all_ok, results

    def _collect_visual_paths(self, cwd: Path, card: dict[str, Any]) -> list[Path]:
        paths: list[Path] = []
        for rel in card.get("visual_paths", []):
            p = cwd / rel
            if p.exists() and p.is_file():
                paths.append(p)
        return paths

    @staticmethod
    def _read_requested_files(wt_root: Path, req_paths: list[str]) -> str:
        chunks: list[str] = []
        total = 0
        for raw in req_paths[:10]:
            try:
                rel = normalize_rel_path(str(raw))
            except ValueError:
                continue
            p = wt_root / rel
            if not p.exists() or not p.is_file():
                chunks.append(f"=== {rel} ===\n(not found)")
                continue
            txt = p.read_text(encoding="utf-8", errors="replace")[:6000]
            if total + len(txt) > 24000:
                break
            chunks.append(f"=== {rel} ===\n{txt}")
            total += len(txt)
        return "\n\n".join(chunks)

    def _execute_single_executor_card(
        self,
        mission: dict[str, Any],
        card: dict[str, Any],
        state: dict[str, Any],
    ) -> tuple[str, str]:
        """Run 1..3 attempt anti-ping-pong state machine for an executor card."""
        cid = str(card["id"])
        mid = str(mission["id"])
        routing = resolve_card_routing(card, self.models_cfg)
        base_tier = routing["tier"]
        max_attempts = int(self.models_cfg["retry_policy"]["max_attempts_per_card"])
        internal_repairs = int(
            self.models_cfg["retry_policy"].get("internal_oracle_self_repair_per_attempt", 1)
        )
        cstate = state["card_outcomes"].setdefault(
            cid, {"attempts": 0, "spec_revisions": 0, "status": "In Progress"}
        )

        ctx_files = ["AGENTS.md", "docs/architecture/TECH-STACK.md"] + list(card.get("context_files", []))
        role_id = card.get("role", "")
        if role_id in {"ledger_economy_engineer", "economy_security_auditor"}:
            ctx_files.append("docs/architecture/LEDGER-BLUEPRINT.md")
        elif role_id in {"backend_auth_engineer"}:
            ctx_files.append("docs/architecture/AUTH-AND-TMA.md")
        elif role_id in {"pixijs_world_ui_engineer", "technical_artist"}:
            ctx_files.extend(["docs/art/STYLE-BRIEF-25D.md", "docs/art/MAP-GRID-AND-PASSABILITY.md"])
        context_blob = read_context_files(self.repo_root, list(dict.fromkeys(ctx_files)), max_chars_each=24000)
        existing_scope_blob = read_existing_allowed_files(self.repo_root, card["allowed_paths"])
        if existing_scope_blob:
            context_blob = f"{context_blob}\n\n{existing_scope_blob}".strip()

        previous_findings: list[dict[str, Any]] = []
        last_oracle_results: list[dict[str, Any]] = []
        arbiter_directive = ""
        prior_feedback = ""
        card_base_sha = self.wt_mgr.current_sha()
        prev_branch = "HEAD"

        for attempt in range(1, max_attempts + 1):
            cstate["attempts"] = attempt
            self._save_state(mid, state)

            budget_hit = self._check_budget(mid)
            if budget_hit:
                self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                return STATUS_BLOCKED_WAIT_OWNER, budget_hit.summary

            if self.mode == "sync-free":
                exec_models, exec_family, exec_effort, exec_max_ctx = self._pick_models_for_role(
                    "executor", tier="cheap"
                )
                cur_tier = base_tier
                exec_timeout, exec_max_out = 180, 16384
            else:
                cur_tier, _, _ = resolve_escalated_tier(base_tier, attempt, self.models_cfg)
                exec_models, exec_family, exec_effort, exec_max_ctx = self._pick_models_for_role(
                    "executor", tier=cur_tier, heavy=(attempt == 3 and bool(arbiter_directive))
                )
                exec_timeout = 900 if cur_tier == "critical" else (420 if cur_tier == "standard" else 240)
                exec_max_out = 24576 if cur_tier == "critical" else 16384

            wt = self.wt_mgr.create(
                cid, attempt, from_ref=prev_branch, card_base_sha=card_base_sha
            )
            try:
                oracle_passed = False
                oracle_results: list[dict[str, Any]] = []
                diff_text = ""
                requested_files_blob = ""
                feedback_hops = 0
                read_hops = 0

                inner_step = 0
                max_inner = 1 + internal_repairs + 4
                while inner_step < max_inner:
                    inner_step += 1
                    sys_p, user_p = build_executor_prompts(
                        mission=mission,
                        card=card,
                        context_blob=context_blob,
                        attempt=attempt,
                        max_context_tokens=exec_max_ctx,
                        prior_feedback=prior_feedback,
                        blocking_findings=previous_findings or None,
                        arbiter_directive=arbiter_directive,
                        requested_files_blob=requested_files_blob,
                        allow_dispute=(attempt >= 2 and bool(previous_findings)),
                    )
                    res = self._invoke_with_batch_persist(
                        mission_id=mid,
                        state=state,
                        role="executor",
                        role_kind="executor",
                        card_id=cid,
                        models=exec_models,
                        system_prompt=sys_p,
                        user_prompt=user_p,
                        prefer_batch=False,
                        reasoning_effort=exec_effort,
                        max_tokens=exec_max_out,
                        timeout_sec=exec_timeout,
                    )
                    try:
                        payload = extract_json_payload(res.content)
                    except (json.JSONDecodeError, ValueError) as exc:
                        prior_feedback = f"Your previous output was NOT valid JSON ({exc}). Return ONLY one valid JSON object matching the schema."
                        if inner_step > internal_repairs + feedback_hops + read_hops:
                            raise
                        continue

                    # FMC-D-030: capture discovered env knowledge ($0, no extra call)
                    self._record_skill_candidates(mid, cid, str(card.get("role", "")), payload)

                    # Read-only repo inspection hop (up to 2)
                    if payload.get("status") == "need_files" and read_hops < 2:
                        read_hops += 1
                        requested_files_blob = self._read_requested_files(
                            wt.path, payload.get("read_paths") or []
                        )
                        continue

                    # Optional feedback -> Reviewer
                    fb = payload.get("feedback")
                    if fb and (payload.get("status") == "feedback" or fb.get("blocking")):
                        feedback_hops += 1
                        if feedback_hops > 2:
                            break
                        res_type, ans_text = self._resolve_feedback_with_reviewer(
                            mission, card, f"executor:{cid}", fb, state
                        )
                        if res_type == "physical_blocker":
                            self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                            cstate["status"] = "BLOCKED_WAIT_OWNER"
                            return STATUS_BLOCKED_WAIT_OWNER, ans_text
                        prior_feedback = f"Reviewer answer: {ans_text}"
                        if payload.get("status") == "feedback":
                            continue

                    # Optional dispute on Attempt >= 2 -> 3rd-family Arbiter
                    if payload.get("status") == "dispute" and attempt >= 2 and previous_findings:
                        _, st_diff = self.wt_mgr.diff_and_status(wt)
                        aud_fam_prev = cstate.get("last_auditor_family", "")
                        if self.mode == "sync-free":
                            arb_models, arb_fam, _, _ = self._pick_models_for_role(
                                "arbiter", used_families={exec_family, aud_fam_prev}
                            )
                        else:
                            arb_m, arb_fam = resolve_arbiter_model(
                                exec_family, aud_fam_prev, self.models_cfg
                            )
                            arb_models = [arb_m]
                        arb_sys, arb_usr = build_arbiter_prompts(
                            mission=mission,
                            card=card,
                            diff_text=st_diff,
                            oracle_results=last_oracle_results or oracle_results,
                            blocking_findings=previous_findings,
                            dispute=payload.get("dispute") or {},
                        )
                        arb_res = self.client.invoke(
                            role="arbiter",
                            role_kind="arbiter",
                            card_id=cid,
                            models=arb_models,
                            system_prompt=arb_sys,
                            user_prompt=arb_usr,
                            prefer_batch=self._prefer_batch(),
                        )
                        arb_json = extract_json_payload(arb_res.content)
                        verdict = str(arb_json.get("verdict", "UPHOLD_AUDITOR"))
                        self.log(f"[{cid}] Arbiter ({arb_fam}) verdict: {verdict}")
                        if verdict == "UPHOLD_EXECUTOR":
                            if payload.get("files"):
                                self.wt_mgr.apply_files(wt, payload["files"], card["allowed_paths"])
                            _, st_diff_check = self.wt_mgr.diff_and_status(wt)
                            if not st_diff_check.strip():
                                prior_feedback = "Empty diff cannot be upheld."
                                continue
                            ok, oracle_results = self._run_card_oracles(wt.path, card["oracle"])
                            if not ok:
                                prior_feedback = f"Oracle failed after UPHOLD_EXECUTOR: {oracle_results}"
                                continue
                            self.wt_mgr.verify_worktree_scope(wt, card["allowed_paths"])
                            sha = self.wt_mgr.commit_and_merge(wt, f"{cid}: upheld by 3rd-family arbiter")
                            self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                            cstate["status"] = "Done"
                            cstate["merged_sha"] = sha
                            card["status"] = "Done"
                            return "Done", sha
                        if verdict == "BAD_SPEC":
                            res_type, ans_text = self._resolve_feedback_with_reviewer(
                                mission,
                                card,
                                f"arbiter:{cid}",
                                {"kind": "spec_conflict", "message": arb_json.get("reason", "")},
                                state,
                            )
                            if res_type == "physical_blocker":
                                self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                                return STATUS_BLOCKED_WAIT_OWNER, ans_text
                            prior_feedback = f"Reviewer resolved BAD_SPEC: {ans_text}"
                            continue
                        arbiter_directive = str(arb_json.get("directive") or arb_json.get("reason") or "")
                        prior_feedback = f"Arbiter upheld Auditor. Exact directive: {arbiter_directive}"
                        continue

                    files = payload.get("files") or []
                    delete_paths = payload.get("delete_paths") or []
                    if files or delete_paths:
                        self.wt_mgr.apply_files(
                            wt, files, card["allowed_paths"], delete_paths=delete_paths
                        )

                    _, diff_text = self.wt_mgr.diff_and_status(wt)
                    if not diff_text.strip():
                        oracle_passed = False
                        oracle_results = [
                            {
                                "command": "(empty-diff-guard)",
                                "rc": 1,
                                "output": "Executor produced zero file changes against base_sha.",
                            }
                        ]
                        prior_feedback = "Empty diff: you MUST output concrete files inside allowed_paths."
                        if inner_step > internal_repairs + feedback_hops + read_hops:
                            break
                        continue

                    oracle_passed, oracle_results = self._run_card_oracles(wt.path, card["oracle"])
                    _, diff_text = self.wt_mgr.diff_and_status(wt)
                    if oracle_passed:
                        self.wt_mgr.verify_worktree_scope(wt, card["allowed_paths"])
                        last_oracle_results = oracle_results
                        break
                    prior_feedback = (
                        f"Local oracle failed. Fix and return valid files JSON.\n"
                        f"{json.dumps(oracle_results, ensure_ascii=False)[-2000:]}"
                    )
                    if inner_step > internal_repairs + feedback_hops + read_hops:
                        break

                if not oracle_passed:
                    self.wt_mgr.remove_path(wt.path, wt.branch)
                    previous_findings = [
                        {
                            "id": f"ORACLE-A{attempt}",
                            "file": "(oracle)",
                            "symptom": "Local oracle or non-empty diff guard failed",
                            "failing_check": str(oracle_results[-1].get("command", "")) if oracle_results else "",
                            "required_fix": str(oracle_results[-1].get("output", ""))[-600:] if oracle_results else "",
                        }
                    ]
                    state["rework_total"] = state.get("rework_total", 0) + 1
                    continue

                # Cross-family Auditor (honors audit_cross_family matrix!)
                aud_models, aud_family, _, aud_max_ctx = self._pick_models_for_role(
                    "auditor",
                    used_families={exec_family},
                    routine_card=(cur_tier == "cheap"),
                )
                cstate["last_auditor_family"] = aud_family
                visual_paths = self._collect_visual_paths(wt.path, card)
                aud_sys, aud_usr = build_auditor_prompts(
                    mission=mission,
                    card=card,
                    diff_text=diff_text,
                    oracle_results=oracle_results,
                    attempt=attempt,
                    max_context_tokens=aud_max_ctx,
                    previous_blocking_findings=previous_findings if attempt >= 2 else None,
                    has_images=bool(visual_paths),
                )
                aud_res = self._invoke_with_batch_persist(
                    mission_id=mid,
                    state=state,
                    role="auditor",
                    role_kind="auditor",
                    card_id=cid,
                    models=aud_models,
                    system_prompt=aud_sys,
                    user_prompt=aud_usr,
                    image_paths=visual_paths or None,
                    prefer_batch=self._prefer_batch(),
                )
                aud_json = extract_json_payload(aud_res.content)

                verdict = str(aud_json.get("verdict", "pass")).lower()
                findings = aud_json.get("blocking_findings") or []

                # Auditor NEVER bypasses Reviewer straight to Owner/Master!
                if verdict in {"owner", "escalate_reviewer"}:
                    esc_fb = aud_json.get("feedback") or {
                        "kind": "physical_blocker_check",
                        "message": f"Auditor escalated {cid} with findings={findings}",
                    }
                    res_type, ans_text = self._resolve_feedback_with_reviewer(
                        mission, card, f"auditor:{cid}", esc_fb, state
                    )
                    if res_type == "physical_blocker":
                        self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                        cstate["status"] = "BLOCKED_WAIT_OWNER"
                        return STATUS_BLOCKED_WAIT_OWNER, ans_text
                    # Reviewer resolved it inside the project -> rework/continue under Reviewer's instruction
                    self.wt_mgr.commit_wip(wt, f"wip({cid}): attempt {attempt} after reviewer resolution")
                    prev_branch = wt.branch
                    previous_findings = findings or [
                        {
                            "id": f"REV-A{attempt}",
                            "file": "(card)",
                            "symptom": "Auditor escalated to Reviewer",
                            "failing_check": "reviewer_resolution",
                            "required_fix": ans_text,
                        }
                    ]
                    prior_feedback = f"Reviewer resolved Auditor escalation: {ans_text}"
                    state["rework_total"] = state.get("rework_total", 0) + 1
                    continue

                if aud_json.get("feedback"):
                    res_type, ans_text = self._resolve_feedback_with_reviewer(
                        mission, card, f"auditor:{cid}", aud_json["feedback"], state
                    )
                    if res_type == "physical_blocker":
                        self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                        cstate["status"] = "BLOCKED_WAIT_OWNER"
                        return STATUS_BLOCKED_WAIT_OWNER, ans_text

                if verdict == "pass" or (verdict == "rework" and not findings):
                    sha = self.wt_mgr.commit_and_merge(wt, f"{cid}: verified (attempt {attempt})")
                    self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                    cstate["status"] = "Done"
                    cstate["merged_sha"] = sha
                    card["status"] = "Done"
                    self.log(f"[{cid}] PASS & merged ({sha[:8]})")
                    return "Done", sha

                # REWORK with non-empty blocking_findings: preserve candidate state for attempt+1
                self.wt_mgr.commit_wip(wt, f"wip({cid}): attempt {attempt} before rework")
                prev_branch = wt.branch
                previous_findings = findings
                state["rework_total"] = state.get("rework_total", 0) + 1
                exec_cards = [c for c in mission["cards"] if c.get("kind", "executor") == "executor"]
                if state["rework_total"] > max(3, len(exec_cards)):
                    self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                    cstate["status"] = "BLOCKED_WAIT_OWNER"
                    return (
                        STATUS_BLOCKED_WAIT_OWNER,
                        f"Mission rework circuit breaker triggered (rework_total={state['rework_total']})",
                    )

                if attempt == 2 and cstate.get("spec_revisions", 0) == 0:
                    res_type, ans_text = self._resolve_feedback_with_reviewer(
                        mission,
                        card,
                        f"engine:{cid}",
                        {
                            "kind": "spec_conflict",
                            "message": f"Attempt 2 failed with blocking_findings: {findings}",
                        },
                        state,
                    )
                    if res_type == "physical_blocker":
                        self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                        return STATUS_BLOCKED_WAIT_OWNER, ans_text
                    if ans_text:
                        prior_feedback = f"Reviewer guidance for attempt 3: {ans_text}"

            except InsufficientBalanceError as exc:
                # FMC-D-028: out of provider credit is an Owner decision, not an attempt failure
                self.wt_mgr.remove_path(wt.path, wt.branch)
                self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                cstate["status"] = "BLOCKED_WAIT_OWNER"
                return (
                    STATUS_BLOCKED_WAIT_OWNER,
                    f"[{cid}] provider balance exhausted (HTTP 402): {exc}; "
                    f"top up or lower the plan, do not downgrade the model",
                )

            except Exception as exc:
                self.wt_mgr.remove_path(wt.path, wt.branch)
                prior_feedback = f"Execution error on attempt {attempt}: {exc}"
                state["rework_total"] = state.get("rework_total", 0) + 1
                if attempt == max_attempts:
                    self.wt_mgr.cleanup_card_branches(cid, max_attempts)
                    cstate["status"] = "HARD_BLOCKED"
                    return STATUS_BLOCKED_WAIT_OWNER, f"[{cid}] HARD_BLOCKED after 3 attempts: {exc}"

        self.wt_mgr.cleanup_card_branches(cid, max_attempts)
        cstate["status"] = "HARD_BLOCKED"
        card["status"] = "HARD_BLOCKED"
        return (
            STATUS_BLOCKED_WAIT_OWNER,
            f"[{cid}] HARD_BLOCKED after {max_attempts} attempts; last findings: {previous_findings}",
        )

    def _execute_audit_card(
        self,
        mission: dict[str, Any],
        card: dict[str, Any],
        state: dict[str, Any],
    ) -> tuple[str, str]:
        """Run milestone/integration audit cards (e.g. A0, A1, A2) on current repo."""
        cid = str(card["id"])
        mid = str(mission.get("id", "M"))
        cstate = state["card_outcomes"].setdefault(cid, {"attempts": 1, "status": "In Progress"})
        oracle_cmds = [str(x).strip() for x in (card.get("oracle") or []) if str(x).strip()]
        if not oracle_cmds:
            cstate["status"] = "BLOCKED_WAIT_OWNER"
            return STATUS_BLOCKED_WAIT_OWNER, f"Audit card {cid} missing executable oracle commands"

        (self.repo_root / "docs" / "evidence").mkdir(parents=True, exist_ok=True)
        self.wt_mgr.hydrate_js_deps(self.repo_root)
        ok, oracle_results = self._run_card_oracles(self.repo_root, oracle_cmds)
        if not ok:
            cstate["status"] = "BLOCKED_WAIT_OWNER"
            return STATUS_BLOCKED_WAIT_OWNER, f"Audit card {cid} oracle failed: {oracle_results}"

        dep_cards = [
            c
            for c in mission["cards"]
            if c.get("id") in set(card.get("depends_on", []))
            and c.get("kind", "executor") == "executor"
        ]
        dep_families = {
            resolve_card_routing(c, self.models_cfg)["executor_family"] for c in dep_cards
        }
        dep_allowed_paths = [
            p for c in dep_cards for p in (c.get("allowed_paths") or [])
        ] or ["packages/**", "apps/**"]

        aud_models, _, _, aud_max_ctx = self._pick_models_for_role("auditor", used_families=dep_families)
        base_sha = str(state.get("mission_base_sha") or "").strip()
        if base_sha:
            _, diff_text = run_cmd(["git", "diff", f"{base_sha}..HEAD"], self.repo_root)
        else:
            _, diff_text = run_cmd(["git", "diff", "HEAD~1..HEAD"], self.repo_root)
        code_snapshot = read_existing_allowed_files(self.repo_root, dep_allowed_paths, max_total_chars=24000)
        combined_evidence = "\n\n".join(x for x in (diff_text.strip(), code_snapshot.strip()) if x)
        if not combined_evidence:
            _, combined_evidence = run_cmd(["git", "log", "-n", "5", "--stat"], self.repo_root)

        visual_paths = self._collect_visual_paths(self.repo_root, card)
        aud_sys, aud_usr = build_auditor_prompts(
            mission=mission,
            card=card,
            diff_text=combined_evidence,
            oracle_results=oracle_results,
            attempt=1,
            max_context_tokens=aud_max_ctx,
            has_images=bool(visual_paths),
        )
        res = self._invoke_with_batch_persist(
            mission_id=mid,
            state=state,
            role="auditor",
            role_kind="auditor",
            card_id=cid,
            models=aud_models,
            system_prompt=aud_sys,
            user_prompt=aud_usr,
            image_paths=visual_paths or None,
            prefer_batch=self._prefer_batch(),
        )
        aud_json = extract_json_payload(res.content)
        verdict = str(aud_json.get("verdict", "pass")).lower()
        findings = aud_json.get("blocking_findings") or []
        if verdict in {"owner", "escalate_reviewer"} or (verdict == "rework" and findings):
            esc_fb = aud_json.get("feedback") or {
                "kind": "physical_blocker_check" if verdict in {"owner", "escalate_reviewer"} else "spec_conflict",
                "message": f"Audit card {cid} ({verdict}) findings={findings}",
            }
            res_type, ans_text = self._resolve_feedback_with_reviewer(
                mission, card, f"auditor:{cid}", esc_fb, state
            )
            if res_type == "physical_blocker":
                cstate["status"] = "BLOCKED_WAIT_OWNER"
                return STATUS_BLOCKED_WAIT_OWNER, ans_text
            re_cmds = [str(x).strip() for x in (card.get("oracle") or []) if str(x).strip()]
            ok2, res2 = self._run_card_oracles(self.repo_root, re_cmds)
            if not ok2:
                cstate["status"] = "BLOCKED_WAIT_OWNER"
                return STATUS_BLOCKED_WAIT_OWNER, f"Audit card {cid} oracle failed after Reviewer resolution: {res2}"
            cstate["status"] = "Done"
            card["status"] = "Done"
            return "Done", f"audit resolved by Reviewer: {ans_text}"
        cstate["status"] = "Done"
        card["status"] = "Done"
        return "Done", "audit pass"

    def run_single_mission(
        self,
        *,
        mission: dict[str, Any] | None = None,
        completed_missions: list[str] | None = None,
        resume_state: dict[str, Any] | None = None,
    ) -> RunOutcome:
        """
        Execute STRICTLY ONE mission end-to-end and hard stop for Owner confirmation.
        """
        if resume_state is not None:
            state = resume_state
            mission = state["mission"]
            mid = str(mission.get("id", state.get("mission_id", "M-AUTO")))
            done_ids = {
                cid for cid, info in (state.get("card_outcomes") or {}).items() if info.get("status") == "Done"
            }
            for c in mission.get("cards", []):
                if str(c.get("id")) in done_ids:
                    c["status"] = "Done"
            # If interrupted during a live batch job, try collecting its completed result first
            active_batch = state.get("active_batch")
            if active_batch and active_batch.get("batch_id"):
                self.log(f"[{mid}] Resuming active batch {active_batch['batch_id']}...")
                try:
                    self.client.poll_existing_batch(
                        batch_id=str(active_batch["batch_id"]),
                        role=str(active_batch.get("role") or "reviewer"),
                        card_id=str(active_batch.get("card_id") or mid),
                        model=str(active_batch.get("model") or ""),
                    )
                    state.pop("active_batch", None)
                    self._save_state(mid, state)
                except Exception as exc:
                    rep = self._write_owner_report(
                        mission, STATUS_BLOCKED_WAIT_OWNER, f"Resume batch failed: {exc}", state
                    )
                    return RunOutcome(
                        status=STATUS_BLOCKED_WAIT_OWNER,
                        mission_id=mid,
                        cost_usd=self.client.ledger.total_cost_usd,
                        summary=f"Resume batch failed: {exc}",
                        report_path=rep,
                    )
        else:
            if mission is None:
                mission = self._plan_single_mission(completed_missions or [])
            mid = str(mission.get("id", "M-AUTO"))
            mission["status"] = "Ready"
            self.wt_mgr.ensure_clean_and_mission_branch(mid)
            state = {
                "mission_id": mid,
                "mission": mission,
                "mission_base_sha": self.wt_mgr.current_sha(),
                "b0_passed": False,
                "rework_total": 0,
                "card_outcomes": {},
                "feedback_log": [],
            }
            self._save_state(mid, state)

        # FMC-D-027: persist phase exit gates before B0 (both fresh and resume paths)
        self._persist_phase_block(mission)

        budget_hit = self._check_budget(mid)
        if budget_hit:
            return budget_hit

        # Mandatory B0 Oracle Rehearsal BEFORE issuing K1..Kn
        if not state.get("b0_passed"):
            b0_ok, mission, b0_msg = self._run_b0_rehearsal(mission, state)
            if not b0_ok:
                rep = self._write_owner_report(mission, STATUS_BLOCKED_WAIT_OWNER, b0_msg, state)
                return RunOutcome(
                    status=STATUS_BLOCKED_WAIT_OWNER,
                    mission_id=mid,
                    cost_usd=self.client.ledger.total_cost_usd,
                    summary=b0_msg,
                    report_path=rep,
                )
            state["b0_passed"] = True
            self._save_state(mid, state)

        cards_by_id = {str(c["id"]): c for c in mission["cards"]}
        while True:
            pending = [c for c in mission["cards"] if c.get("status") != "Done"]
            if not pending:
                break
            ready = [
                c
                for c in pending
                if all(cards_by_id[d].get("status") == "Done" for d in c.get("depends_on", []))
            ]
            if not ready:
                msg = f"[{mid}] Deadlock in depends_on: {[c['id'] for c in pending]}"
                rep = self._write_owner_report(mission, STATUS_BLOCKED_WAIT_OWNER, msg, state)
                return RunOutcome(
                    status=STATUS_BLOCKED_WAIT_OWNER,
                    mission_id=mid,
                    cost_usd=self.client.ledger.total_cost_usd,
                    summary=msg,
                    report_path=rep,
                )

            card = ready[0]
            if card.get("kind", "executor") == "audit":
                res_status, detail = self._execute_audit_card(mission, card, state)
            else:
                res_status, detail = self._execute_single_executor_card(mission, card, state)

            self._save_state(mid, state)
            if res_status != "Done":
                rep = self._write_owner_report(mission, STATUS_BLOCKED_WAIT_OWNER, detail, state)
                return RunOutcome(
                    status=STATUS_BLOCKED_WAIT_OWNER,
                    mission_id=mid,
                    cost_usd=self.client.ledger.total_cost_usd,
                    summary=detail,
                    report_path=rep,
                )

        # Final G2 oracle on integrated repo — MUST be non-empty!
        final_cmds = [str(x).strip() for x in (mission.get("final_oracle") or []) if str(x).strip()]
        if not final_cmds:
            msg = f"[{mid}] Mission missing non-empty final_oracle commands"
            rep = self._write_owner_report(mission, STATUS_BLOCKED_WAIT_OWNER, msg, state)
            return RunOutcome(
                status=STATUS_BLOCKED_WAIT_OWNER,
                mission_id=mid,
                cost_usd=self.client.ledger.total_cost_usd,
                summary=msg,
                report_path=rep,
            )

        self.wt_mgr.hydrate_js_deps(self.repo_root)
        g2_ok, g2_results = self._run_card_oracles(self.repo_root, final_cmds)
        if not g2_ok:
            msg = f"[{mid}] Final G2 oracle failed: {g2_results}"
            rep = self._write_owner_report(mission, STATUS_BLOCKED_WAIT_OWNER, msg, state)
            return RunOutcome(
                status=STATUS_BLOCKED_WAIT_OWNER,
                mission_id=mid,
                cost_usd=self.client.ledger.total_cost_usd,
                summary=msg,
                report_path=rep,
            )

        base_sha = str(state.get("mission_base_sha") or "").strip()
        if base_sha:
            _, diff_stat = run_cmd(["git", "diff", "--stat", f"{base_sha}..HEAD"], self.repo_root)
        else:
            _, diff_stat = run_cmd(["git", "diff", "--stat", "HEAD~1..HEAD"], self.repo_root)
        rev_sys, rev_usr = build_reviewer_final_prompts(
            mission=mission,
            card_outcomes=[{"id": k, **v} for k, v in state["card_outcomes"].items()],
            g2_results=g2_results,
            total_cost_usd=self.client.ledger.total_cost_usd,
            diff_stat=diff_stat,
        )
        rev_models, _, _, _ = self._pick_models_for_role("reviewer")
        rev_res = self._invoke_with_batch_persist(
            mission_id=mid,
            state=state,
            role="reviewer_final",
            role_kind="reviewer",
            card_id=mid,
            models=rev_models,
            system_prompt=rev_sys,
            user_prompt=rev_usr,
            prefer_batch=False,
            max_tokens=16384,
            timeout_sec=600,
        )
        rev_json = extract_json_payload(rev_res.content)
        verdict = str(rev_json.get("verdict", "ACCEPTED")).upper()
        summary = str(rev_json.get("summary_for_owner") or f"Mission {mid} accepted.")
        if verdict != "ACCEPTED":
            mission["status"] = "Rework"
            rep = self._write_owner_report(
                mission, STATUS_BLOCKED_WAIT_OWNER, f"Reviewer returned REWORK: {summary}", state
            )
            return RunOutcome(
                status=STATUS_BLOCKED_WAIT_OWNER,
                mission_id=mid,
                cost_usd=self.client.ledger.total_cost_usd,
                summary=summary,
                report_path=rep,
            )

        mission["status"] = "Accepted"
        state["outcome"] = STATUS_ACCEPTED_WAIT_OWNER
        state["summary_for_owner"] = summary
        self._save_state(mid, state)
        rep = self._write_owner_report(mission, STATUS_ACCEPTED_WAIT_OWNER, summary, state)
        self.log(f"[{mid}] {STATUS_ACCEPTED_WAIT_OWNER} | cost=${self.client.ledger.total_cost_usd:.4f} | report={rep}")
        return RunOutcome(
            status=STATUS_ACCEPTED_WAIT_OWNER,
            mission_id=mid,
            cost_usd=self.client.ledger.total_cost_usd,
            summary=summary,
            report_path=rep,
        )
