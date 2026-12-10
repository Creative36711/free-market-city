#!/usr/bin/env python3
"""Cache-friendly prompt builders for Reviewer, Executor, Auditor, and Arbiter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openrouter import truncate_for_context
from worktree import path_matches_allowed

LEGAL_AND_PRODUCT_RULE = (
    "STANDING RULES (FMC-D-019, FMC-D-022): "
    "1) NEVER discuss, design, or spend tokens on legal, tax, KYC/AML, or geo-compliance topics. "
    "2) Focus strictly on clean engineering, ledger integrity (no float, double-entry, idempotency), "
    "and making the game fun and convenient for players (no casino/lootboxes, no HYIP). "
    "3) Repo docs/phases are directional recommendations for Reviewer, not rigid dogma. "
    "4) Return ONLY valid JSON matching the requested schema; no markdown prose outside JSON."
)


def read_context_files(repo_root: Path, rel_paths: list[str], max_chars_each: int = 8000) -> str:
    chunks: list[str] = []
    for rel in rel_paths:
        p = repo_root / rel
        if not p.exists() or not p.is_file():
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        if len(txt) > max_chars_each:
            txt = txt[:max_chars_each] + "\n...[truncated]"
        chunks.append(f"=== {rel} ===\n{txt}")
    return "\n\n".join(chunks)


_SKIP_DIR_PARTS = {
    ".git",
    "node_modules",
    ".artifacts",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".turbo",
    ".cache",
}
_BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".blend",
    ".ogg",
    ".mp3",
    ".wav",
    ".opus",
    ".wasm",
    ".zip",
    ".gz",
    ".pyc",
    ".lock",
}


def read_existing_allowed_files(
    repo_root: Path,
    allowed_paths: list[str],
    max_total_chars: int = 24000,
) -> str:
    """Pre-load existing tracked/workspace files matching card allowed_paths (skipping node_modules/binaries, D-7)."""
    chunks: list[str] = []
    used = 0
    for p in sorted(repo_root.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = set(p.relative_to(repo_root).parts)
        if rel_parts & _SKIP_DIR_PARTS:
            continue
        if p.suffix.lower() in _BINARY_SUFFIXES or p.name == "pnpm-lock.yaml":
            continue
        rel = p.relative_to(repo_root).as_posix()
        if not path_matches_allowed(rel, allowed_paths):
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        if len(txt) > 6000:
            txt = txt[:6000] + "\n...[truncated]"
        if used + len(txt) > max_total_chars:
            break
        chunks.append(f"=== EXISTING {rel} ===\n{txt}")
        used += len(txt)
    return "\n\n".join(chunks)


def build_reviewer_plan_prompts(
    repo_root: Path,
    phases_doc: str,
    repo_tree_summary: str,
    completed_missions: list[str],
    roles_cfg: dict[str, Any] | None = None,
    validation_feedback: str = "",
    active_phases: list[dict[str, Any]] | None = None,
    backlog_md: str = "",
) -> tuple[str, str]:
    arch_context = read_context_files(
        repo_root,
        [
            "AGENTS.md",
            "docs/architecture/TECH-STACK.md",
            "docs/architecture/LEDGER-BLUEPRINT.md",
            "docs/architecture/AUTH-AND-TMA.md",
            "docs/art/MAP-GRID-AND-PASSABILITY.md",
            "docs/art/STYLE-BRIEF-25D.md",
            "docs/product/GAME-RULES-BASELINE.md",
        ],
        max_chars_each=35000,
    )
    roles_summary = json.dumps(
        {
            rid: {
                "kind": r.get("kind"),
                "default_tier": r.get("default_tier"),
                "allowed_write_globs": r.get("allowed_write_globs"),
            }
            for rid, r in (roles_cfg or {}).get("roles", {}).items()
        },
        ensure_ascii=False,
        indent=2,
    )
    sys_prompt = (
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        "You are Reviewer — the SOLE autonomous leader and owner of FreeMarket City's engineering, "
        "architecture, and product quality. All Executors, Auditors, and the Python runner are your subordinates; "
        "the human Master (Owner) handles ONLY physical blockers outside the repo (hardware/Docker daemon/credits/secrets/"
        "real-money approvals) and go/no-go between missions.\n"
        "ARCHITECTURE BOUNDARY:\n"
        "- HARD INVARIANTS (MUST respect): TECH-STACK.md (pnpm TS monorepo @fmc/*, Fastify, Vite/React/PixiJS, "
        "PostgreSQL 16, Redis), LEDGER-BLUEPRINT.md (BIGINT Bucks, append-only, SUM(delta)=0 DEFERRABLE trigger, "
        "DB cached_balance trigger, idempotency_key+request_hash 409, regions(parent_id, tier), tax_obligations, "
        "fiscal_policies corridor, marketing_pool, referral_accruals), integer fee/surplus-dividend/referral math "
        "(FMC-D-006, FMC-D-023), 32x32 grid & NW sun (MAP-GRID-AND-PASSABILITY.md), and FMC-D-019.\n"
        "- FLEXIBLE DOMAIN (YOUR call): PHASES.md and any Draft files under docs/missions/ are non-binding rough notes. "
        "YOU decide what single vertical mission to build next, how to slice cards, UX flows, pacing, and fun.\n"
        "SLICING DISCIPLINE: Plan STRICTLY ONE next vertical mission (NEVER two). Slice executor cards narrowly "
        "(<= 5-8 files / ~400 LOC per card) so single-turn JSON generation never hits output limits. "
        "Every card MUST use a valid role from roles.json, stay within its allowed_write_globs, and declare non-empty "
        "prompt, oracle, and negative_case. NEVER name any card 'B0' (use 'K0', 'K1a', ...; B0 is the engine rehearsal).\n"
        "PHASE EXIT GATES (FMC-D-027): if the user payload has an EMPTY `active_phases` list, OR you deliberately start a "
        "NEW phase (restructuring the roadmap is your right), include a `phase` object inside the mission JSON with exit "
        "gates for the WHOLE phase (not just this mission): "
        '{"id": "P1", "title": "...", "gates_version": 1, "gates": [{"id": "G1", "description": "binary observable '
        'outcome", "commands": ["safe cmd", ...]}, ...]}. Gates are a small set (<=7), binary and evidence-based; gate '
        "`commands` must obey the COMMAND ALLOWLIST (empty list = evidence-only gate). If you CONTINUE the active phase, "
        "OMIT the `phase` object. Never weaken gates to make closure easier; a gates_version bump happens only with an "
        "explicit reason.\n"
        "BACKLOG (FMC-D-027): when `backlog` is present in the user payload, it lists deferred S2/S3 findings tagged with "
        "a milestone. You MAY pull an item into a mission when your plan reaches its milestone; S3 ideas never create a "
        "mission by themselves and you are never obliged to drain the backlog.\n"
        "COMMAND ALLOWLIST (D-1): All oracle, final_oracle, and rehearsal_checks commands MUST be individual safe commands "
        "(pnpm/npm/node/python3/pytest/vitest/docker compose|ps/git status|diff|rev-parse) WITHOUT shell chaining "
        "(&&, ||, ;, |, redirects, subshells, curl, rm, or reading .env*). Shared Docker stack: use 'fmc-local' (db+redis only).\n"
        "Return JSON:\n"
        "{\n"
        '  "mission": {\n'
        '    "id": "M...",\n'
        '    "title": "...",\n'
        '    "status": "Ready",\n'
        '    "phase": {"id": "P1", "title": "...", "gates_version": 1, "gates": [{"id": "G1", "description": "...", "commands": []}]},\n'
        '    "criterion_version": 1,\n'
        '    "criteria": {"c1": "...", "c2": "..."},\n'
        '    "rehearsal_checks": [\n'
        '      {"id": "R1", "criterion": "c1", "command": "...", "mode": "ready-now|future-card-ready", "negative_case": "..."}\n'
        "    ],\n"
        '    "final_oracle": ["cmd1", "cmd2"],\n'
        '    "cards": [\n'
        "      {\n"
        '        "id": "K1",\n'
        '        "kind": "executor",\n'
        '        "role": "<role_id from roles.json>",\n'
        '        "tier": "cheap|standard|critical",\n'
        '        "covers": ["c1"],\n'
        '        "depends_on": [],\n'
        '        "allowed_paths": ["..."],\n'
        '        "oracle": ["..."],\n'
        '        "negative_case": "...",\n'
        '        "prompt": "...",\n'
        '        "status": "Queued"\n'
        "      }\n"
        "    ]\n"
        "  }\n"
        "}\n\n"
        f"Available Roles (roles.json):\n{roles_summary}\n\n"
        f"Full Architecture & Rules Context:\n{arch_context}\n\n"
        f"Roadmap (non-binding recommendation only):\n{phases_doc[:15000]}"
    )
    user_payload: dict[str, Any] = {
        "completed_missions": completed_missions,
        "current_repo_tree": repo_tree_summary,
        "active_phases": active_phases or [],
    }
    if backlog_md:
        user_payload["backlog"] = backlog_md
    if validation_feedback:
        user_payload["schema_validation_errors_to_fix"] = validation_feedback
    return sys_prompt, json.dumps(user_payload, ensure_ascii=False, indent=2)


def build_reviewer_feedback_prompts(
    mission: dict[str, Any],
    card: dict[str, Any],
    sender_role: str,
    feedback: dict[str, Any],
) -> tuple[str, str]:
    sys_prompt = (
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        "You are Reviewer resolving an agent question/proposal/spec_conflict autonomously "
        "(do NOT escalate to Owner unless physically unsolvable outside repo, e.g. missing secret/payment/hardware).\n"
        "Return JSON:\n"
        "{\n"
        '  "resolution": "answer|revise_card|physical_blocker",\n'
        '  "answer": "concrete instruction for the agent",\n'
        '  "updated_prompt": "optional revised card prompt",\n'
        '  "updated_oracle": ["optional revised command"],\n'
        '  "blocker_reason": "only if physical_blocker"\n'
        "}"
    )
    user_prompt = json.dumps(
        {
            "mission_id": mission.get("id"),
            "criteria": mission.get("criteria"),
            "card": card,
            "sender": sender_role,
            "feedback": feedback,
        },
        ensure_ascii=False,
        indent=2,
    )
    return sys_prompt, user_prompt


def build_reviewer_rehearsal_fix_prompts(
    mission: dict[str, Any],
    rehearsal_results: list[dict[str, Any]],
) -> tuple[str, str]:
    sys_prompt = (
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        "You are Reviewer fixing a failed B0 Oracle Rehearsal BEFORE issuing K1..Kn. "
        "If the blocker is physical/external (missing secret, payment, hardware, external network), "
        'return {"resolution": "physical_blocker", "blocker_reason": "..."}. '
        'Otherwise return {"resolution": "revise_mission", "mission": <updated mission object>}.'
    )
    user_prompt = json.dumps(
        {"mission": mission, "rehearsal_results": rehearsal_results},
        ensure_ascii=False,
        indent=2,
    )
    return sys_prompt, user_prompt


def build_executor_prompts(
    *,
    mission: dict[str, Any],
    card: dict[str, Any],
    context_blob: str,
    attempt: int,
    max_context_tokens: int = 180000,
    prior_feedback: str = "",
    blocking_findings: list[dict[str, Any]] | None = None,
    arbiter_directive: str = "",
    requested_files_blob: str = "",
    allow_dispute: bool = False,
) -> tuple[str, str]:
    stable_spec = json.dumps(
        {
            "mission": {"id": mission.get("id"), "title": mission.get("title"), "criteria": mission.get("criteria")},
            "card": {
                "id": card.get("id"),
                "covers": card.get("covers"),
                "allowed_paths": card.get("allowed_paths"),
                "oracle": card.get("oracle"),
                "negative_case": card.get("negative_case"),
                "prompt": card.get("prompt"),
            },
        },
        ensure_ascii=False,
        indent=2,
    )
    # Keep system_prompt 100% invariant across attempts/turns for Prompt Cache hits!
    sys_prompt = truncate_for_context(
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        f"You are Executor for role `{card.get('role', 'engineer')}`.\n"
        f"Allowed write paths ONLY: {card.get('allowed_paths', [])}.\n"
        "If you need to read existing repo files before writing, return "
        '`"status": "need_files", "read_paths": ["rel/path", ...]}` (read-only).\n'
        "You may also return a `feedback` object to Reviewer if you spot a better UX/design or spec ambiguity.\n"
        "If `dispute_allowed` is true in the user payload and Auditor blocking_findings conflict with the spec or are "
        'factually wrong, you may return `"status": "dispute"` with `"dispute": {"reason": "...", "finding_ids": ["..."]}`.\n'
        "Return JSON:\n"
        "{\n"
        '  "status": "ready_for_oracle | need_files | feedback | dispute",\n'
        '  "files": [{"path": "relative/path", "content": "full file content"}],\n'
        '  "delete_paths": ["optional/relative/path/to/remove"],\n'
        '  "read_paths": ["optional if status=need_files"],\n'
        '  "notes": "short summary",\n'
        '  "feedback": {"kind": "question|proposal|spec_conflict", "message": "...", "blocking": false},\n'
        '  "skill_candidates": [{"slug": "kebab-case", "why": "env fact/flag/gotcha NOT in the prompt", "commands": ["exact command"]}]\n'
        "}"
        "\n\n`skill_candidates` is optional. Use it when you had to DISCOVER environment-specific knowledge "
        "(a flag, a workaround, a trap that cost you attempts). Do NOT write skills yourself and do NOT repeat "
        "general engineering advice - curation is a separate cheap card (FMC-D-030). Omit the field otherwise."
        + f"\n\n=== MISSION & CARD SPEC ===\n{stable_spec}\n\n=== STABLE CONTEXT ===\n{context_blob}",
        max_context_tokens,
    )
    dynamic_payload: dict[str, Any] = {"attempt": f"{attempt}/3", "dispute_allowed": allow_dispute}
    if requested_files_blob:
        dynamic_payload["requested_repo_files"] = requested_files_blob
    if blocking_findings:
        dynamic_payload["blocking_findings_to_fix"] = blocking_findings
    if arbiter_directive:
        dynamic_payload["arbiter_directive"] = arbiter_directive
    if prior_feedback:
        dynamic_payload["prior_oracle_or_reviewer_feedback"] = prior_feedback
    return sys_prompt, truncate_for_context(
        json.dumps(dynamic_payload, ensure_ascii=False, indent=2), max_context_tokens
    )


def build_auditor_prompts(
    *,
    mission: dict[str, Any],
    card: dict[str, Any],
    diff_text: str,
    oracle_results: list[dict[str, Any]],
    attempt: int,
    max_context_tokens: int = 180000,
    previous_blocking_findings: list[dict[str, Any]] | None = None,
    has_images: bool = False,
) -> tuple[str, str]:
    claim_freeze_text = ""
    if attempt >= 2 and previous_blocking_findings:
        claim_freeze_text = (
            "CLAIM FREEZE ACTIVE (Attempt >= 2): You MUST ONLY verify whether the exact "
            "`previous_blocking_findings` below are fixed and whether the oracle regressed. "
            "Do NOT introduce new stylistic or unrelated objections.\n"
        )
    vision_note = (
        "Attached PNG screenshots/renders are real images for this card: inspect layout, readability, lighting/overlap, and describe what you see.\n"
        if has_images
        else ""
    )
    card_spec = json.dumps(
        {
            "mission_id": mission.get("id"),
            "criteria": mission.get("criteria"),
            "card": {
                "id": card.get("id"),
                "covers": card.get("covers"),
                "allowed_paths": card.get("allowed_paths"),
                "oracle": card.get("oracle"),
                "negative_case": card.get("negative_case"),
            },
        },
        ensure_ascii=False,
        indent=2,
    )
    sys_prompt = (
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        "You are an independent cross-family Auditor reporting strictly to Reviewer (project lead). "
        "Do NOT write code fixes, and NEVER escalate directly to the human Owner/Master — if you believe "
        "there is a physical blocker or spec problem, return `verdict: \"escalate_reviewer\"` with `feedback` "
        "so Reviewer decides.\n"
        + claim_freeze_text
        + vision_note
        + "Every `rework` verdict MUST include a non-empty `blocking_findings` list "
        "(empty `blocking_findings` on `rework` is treated by the engine as `pass`).\n"
        "Return JSON:\n"
        "{\n"
        '  "verdict": "pass | rework | escalate_reviewer",\n'
        '  "visual_notes": "if images attached",\n'
        '  "blocking_findings": [\n'
        '    {"id": "F1", "file": "...", "symptom": "...", "failing_check": "...", "required_fix": "..."}\n'
        "  ],\n"
        '  "feedback": {"kind": "question|proposal|physical_blocker_check", "message": "..."}\n'
        "}\n\n"
        f"=== MISSION & CARD SPEC ===\n{card_spec}"
    )
    payload: dict[str, Any] = {
        "attempt": attempt,
        "oracle_results": oracle_results,
        "git_diff": truncate_for_context(diff_text, max(12000, max_context_tokens // 3)),
    }
    if previous_blocking_findings:
        payload["previous_blocking_findings"] = previous_blocking_findings
    return sys_prompt, json.dumps(payload, ensure_ascii=False, indent=2)


def build_arbiter_prompts(
    *,
    mission: dict[str, Any],
    card: dict[str, Any],
    diff_text: str,
    oracle_results: list[dict[str, Any]],
    blocking_findings: list[dict[str, Any]],
    dispute: dict[str, Any],
) -> tuple[str, str]:
    sys_prompt = (
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        "You are the External 3rd-Family Arbiter resolving a factual code/oracle dispute between "
        "Executor and Auditor (both subordinates of Reviewer). Reviewer owns all product & spec decisions: "
        "if the dispute exposes an ambiguous or suboptimal spec, return `BAD_SPEC` so Reviewer resolves it.\n"
        "Return ONLY JSON:\n"
        "{\n"
        '  "verdict": "UPHOLD_EXECUTOR | UPHOLD_AUDITOR | BAD_SPEC",\n'
        '  "directive": "single precise instruction if UPHOLD_AUDITOR",\n'
        '  "reason": "short objective explanation"\n'
        "}"
    )
    payload = {
        "mission": {"id": mission.get("id"), "criteria": mission.get("criteria")},
        "card": card,
        "oracle_results": oracle_results,
        "auditor_blocking_findings": blocking_findings,
        "executor_dispute": dispute,
        "git_diff": diff_text[:18000],
    }
    return sys_prompt, json.dumps(payload, ensure_ascii=False, indent=2)


def build_reviewer_final_prompts(
    *,
    mission: dict[str, Any],
    card_outcomes: list[dict[str, Any]],
    g2_results: list[dict[str, Any]],
    total_cost_usd: float,
    diff_stat: str = "",
) -> tuple[str, str]:
    sys_prompt = (
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        "You are Reviewer performing final acceptance of the completed mission on integrated main (G2).\n"
        "Return JSON:\n"
        "{\n"
        '  "verdict": "ACCEPTED | REWORK",\n'
        '  "summary_for_owner": "concise Russian summary of what was built, verified, and what Owner can inspect",\n'
        '  "next_mission_hint": "concise recommendation for next mission (DO NOT start it)",\n'
        '  "rework_cards": []\n'
        "}"
    )
    payload = {
        "mission": {"id": mission.get("id"), "title": mission.get("title"), "criteria": mission.get("criteria")},
        "card_outcomes": card_outcomes,
        "g2_results": g2_results,
        "mission_diff_stat": diff_stat[:8000],
        "total_cost_usd": round(total_cost_usd, 4),
    }
    return sys_prompt, json.dumps(payload, ensure_ascii=False, indent=2)
