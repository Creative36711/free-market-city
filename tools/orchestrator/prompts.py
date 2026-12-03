#!/usr/bin/env python3
"""Cache-friendly prompt builders for Reviewer, Executor, Auditor, and Arbiter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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


def build_reviewer_plan_prompts(
    repo_root: Path,
    phases_doc: str,
    repo_tree_summary: str,
    completed_missions: list[str],
) -> tuple[str, str]:
    sys_prompt = (
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        "You are Reviewer (formerly Warden), autonomous technical & product lead for FreeMarket City. "
        "Plan STRICTLY ONE next vertical mission (NEVER two), slice it into dependency-ordered executor "
        "and cross-family audit cards, and define B0 oracle rehearsal checks before K1..Kn.\n"
        "Return JSON:\n"
        "{\n"
        '  "mission": {\n'
        '    "id": "M...",\n'
        '    "title": "...",\n'
        '    "status": "Ready",\n'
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
        '        "role": "...",\n'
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
        "}"
    )
    user_prompt = (
        f"Completed missions: {completed_missions}\n\n"
        f"Current repo tree:\n{repo_tree_summary}\n\n"
        f"Roadmap (recommendation only):\n{phases_doc[:12000]}"
    )
    return sys_prompt, user_prompt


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
    prior_feedback: str = "",
    blocking_findings: list[dict[str, Any]] | None = None,
    arbiter_directive: str = "",
    allow_dispute: bool = False,
) -> tuple[str, str]:
    dispute_note = (
        ' If Auditor blocking_findings conflict with the mission spec or are factually wrong, you may return '
        '"status": "dispute" with "dispute": {"reason": "...", "finding_ids": ["..."]}.'
        if allow_dispute
        else ""
    )
    sys_prompt = (
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        f"You are Executor for role `{card.get('role', 'engineer')}` (attempt {attempt}/3).\n"
        f"Allowed write paths ONLY: {card.get('allowed_paths', [])}.\n"
        "You may also return a non-blocking or blocking `feedback` object to Reviewer if you spot a better UX/design or spec ambiguity.\n"
        "Return JSON:\n"
        "{\n"
        '  "status": "ready_for_oracle | feedback | dispute",\n'
        '  "files": [{"path": "relative/path", "content": "full file content"}],\n'
        '  "notes": "short summary",\n'
        '  "feedback": {"kind": "question|proposal|spec_conflict", "message": "...", "blocking": false}\n'
        "}" + dispute_note
    )
    payload: dict[str, Any] = {
        "mission": {"id": mission.get("id"), "title": mission.get("title"), "criteria": mission.get("criteria")},
        "card": {
            "id": card.get("id"),
            "covers": card.get("covers"),
            "allowed_paths": card.get("allowed_paths"),
            "oracle": card.get("oracle"),
            "negative_case": card.get("negative_case"),
            "prompt": card.get("prompt"),
        },
        "context": context_blob,
    }
    if blocking_findings:
        payload["blocking_findings_to_fix"] = blocking_findings
    if arbiter_directive:
        payload["arbiter_directive"] = arbiter_directive
    if prior_feedback:
        payload["prior_oracle_or_reviewer_feedback"] = prior_feedback
    return sys_prompt, json.dumps(payload, ensure_ascii=False, indent=2)


def build_auditor_prompts(
    *,
    mission: dict[str, Any],
    card: dict[str, Any],
    diff_text: str,
    oracle_results: list[dict[str, Any]],
    attempt: int,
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
    sys_prompt = (
        f"{LEGAL_AND_PRODUCT_RULE}\n\n"
        "You are an independent cross-family Auditor. Do NOT write code fixes. "
        + claim_freeze_text
        + vision_note
        + "Every `rework` verdict MUST include a non-empty `blocking_findings` list "
        "(empty `blocking_findings` on `rework` is treated by the engine as `pass`).\n"
        "Return JSON:\n"
        "{\n"
        '  "verdict": "pass | rework | owner",\n'
        '  "visual_notes": "if images attached",\n'
        '  "blocking_findings": [\n'
        '    {"id": "F1", "file": "...", "symptom": "...", "failing_check": "...", "required_fix": "..."}\n'
        "  ],\n"
        '  "feedback": {"kind": "question|proposal", "message": "..."}\n'
        "}"
    )
    payload: dict[str, Any] = {
        "mission_id": mission.get("id"),
        "criteria": mission.get("criteria"),
        "card": {
            "id": card.get("id"),
            "covers": card.get("covers"),
            "allowed_paths": card.get("allowed_paths"),
            "oracle": card.get("oracle"),
            "negative_case": card.get("negative_case"),
        },
        "attempt": attempt,
        "oracle_results": oracle_results,
        "git_diff": diff_text[:18000],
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
        "You are the External 3rd-Family Arbiter resolving a deadlock between Executor and Auditor.\n"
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
        "git_diff": diff_text[:14000],
    }
    return sys_prompt, json.dumps(payload, ensure_ascii=False, indent=2)


def build_reviewer_final_prompts(
    *,
    mission: dict[str, Any],
    card_outcomes: list[dict[str, Any]],
    g2_results: list[dict[str, Any]],
    total_cost_usd: float,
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
        "total_cost_usd": round(total_cost_usd, 4),
    }
    return sys_prompt, json.dumps(payload, ensure_ascii=False, indent=2)
