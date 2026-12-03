#!/usr/bin/env python3
"""
FreeMarket City · Deterministic Local Orchestrator ($0, pure Python stdlib).

Implements Phase 0 process guarantees (FMC-D-001..003):
- Validates model tier config (`models.json`)
- Validates mission manifests (`criteria` coverage, acyclic `depends_on`,
  non-overlapping parallel `allowed_paths`, risk-based tier escalation,
  cross-family auditor routing)
- Computes task readiness (`Ready` vs `Held/Blocked`)
- Renders an offline standalone HTML status board
"""

from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MODELS_PATH = Path(__file__).resolve().parent / "models.json"
MISSIONS_DIR = ROOT / "docs" / "missions"


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def validate_models_config(cfg: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    required_tiers = {"cheap", "standard", "critical", "planner", "audit_cross_family", "acceptance"}
    tiers = cfg.get("dev_tiers")
    if not isinstance(tiers, dict):
        return ["models.json: missing 'dev_tiers' object"]
    missing = required_tiers - set(tiers.keys())
    if missing:
        errors.append(f"models.json: missing dev_tiers keys: {sorted(missing)}")
    if not isinstance(cfg.get("risk_path_triggers"), list) or not cfg["risk_path_triggers"]:
        errors.append("models.json: 'risk_path_triggers' must be a non-empty list")
    game_rt = cfg.get("game_runtime", {})
    if "chat_translation_groq" not in game_rt or "ai_worker_openrouter" not in game_rt:
        errors.append("models.json: missing game_runtime sections")
    return errors


def _paths_overlap(a: str, b: str) -> bool:
    """Conservatively check whether two repo path prefixes can collide."""
    pa = a.rstrip("/")
    pb = b.rstrip("/")
    if pa == pb:
        return True
    return pa.startswith(pb + "/") or pb.startswith(pa + "/")


def resolve_card_routing(card: dict[str, Any], models_cfg: dict[str, Any]) -> dict[str, str]:
    """Select minimum model tier, gate, and cross-family auditor deterministically."""
    tier_order = {"cheap": 0, "standard": 1, "critical": 2}
    tier = card.get("tier", "standard")
    if tier not in tier_order:
        tier = "standard"
    gate = card.get("gate", "G1")
    auditor_role = card.get("auditor_role", "Integration & Migration Auditor")

    for trig in models_cfg.get("risk_path_triggers", []):
        pat = trig["pattern"]
        if any(pat in p for p in card.get("allowed_paths", [])):
            if tier_order[trig["min_tier"]] > tier_order[tier]:
                tier = trig["min_tier"]
            if trig.get("required_gate") == "G2":
                gate = "G2"
            auditor_role = trig.get("auditor", auditor_role)

    if card.get("risk") in {"economy", "security", "data-migration"}:
        tier = "critical"
        gate = "G2"

    dev_tiers = models_cfg["dev_tiers"]
    exec_cfg = dev_tiers[tier]
    exec_family = exec_cfg.get("family", "openai")
    audit_map = dev_tiers["audit_cross_family"]
    if exec_family == "anthropic":
        audit_cfg = audit_map["when_executor_family_in_anthropic"]
    else:
        audit_cfg = audit_map["when_executor_family_in_openai_or_deepseek"]

    return {
        "tier": tier,
        "executor_model": exec_cfg["primary"],
        "executor_family": exec_family,
        "auditor_model": audit_cfg["primary"],
        "auditor_family": audit_cfg["family"],
        "auditor_role": auditor_role,
        "gate": gate,
    }


def validate_mission(mission: dict[str, Any], models_cfg: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """Validate mission contract invariants and compute ready/held card states."""
    errors: list[str] = []
    criteria = set(mission.get("criteria", {}).keys())
    if not criteria:
        errors.append("mission has no criteria (c1..cn)")

    cards = mission.get("cards", [])
    if not cards:
        errors.append("mission has no cards")
        return errors, []

    by_id: dict[str, dict[str, Any]] = {}
    covered: set[str] = set()
    for card in cards:
        cid = card.get("id")
        if not cid:
            errors.append("card missing 'id'")
            continue
        if cid in by_id:
            errors.append(f"duplicate card id '{cid}'")
        by_id[cid] = card
        for c in card.get("covers", []):
            if c not in criteria:
                errors.append(f"card '{cid}' references unknown criterion '{c}'")
            covered.add(c)

    uncovered = criteria - covered
    if uncovered:
        errors.append(f"uncovered criteria before start: {sorted(uncovered)}")

    # Cycle detection in depends_on
    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs(node_id: str) -> None:
        if node_id in visited:
            return
        if node_id in visiting:
            errors.append(f"dependency cycle involving '{node_id}'")
            return
        visiting.add(node_id)
        for dep in by_id[node_id].get("depends_on", []):
            if dep not in by_id:
                errors.append(f"card '{node_id}' depends on unknown card '{dep}'")
            else:
                dfs(dep)
        visiting.remove(node_id)
        visited.add(node_id)

    for cid in by_id:
        dfs(cid)

    enriched: list[dict[str, Any]] = []
    ready_cards: list[dict[str, Any]] = []
    for card in cards:
        cid = card["id"]
        status = card.get("status", "Queued")
        deps = card.get("depends_on", [])
        unmet = [d for d in deps if d in by_id and by_id[d].get("status") != "Done"]
        computed_state = status
        if status in {"Queued", "Ready", "Held"}:
            if unmet or card.get("open_question"):
                computed_state = "Held"
            else:
                computed_state = "Ready"
        routing = resolve_card_routing(card, models_cfg)
        if routing["executor_family"] == routing["auditor_family"]:
            errors.append(f"card '{cid}' violates cross-family audit rule")
        item = {**card, "computed_state": computed_state, "unmet_deps": unmet, **routing}
        enriched.append(item)
        if computed_state in {"Ready", "In Progress"} and card.get("kind", "executor") != "audit":
            ready_cards.append(item)

    # Check scope overlap among concurrently runnable/active executor cards
    for i in range(len(ready_cards)):
        for j in range(i + 1, len(ready_cards)):
            c1, c2 = ready_cards[i], ready_cards[j]
            for p1 in c1.get("allowed_paths", []):
                for p2 in c2.get("allowed_paths", []):
                    if _paths_overlap(p1, p2):
                        errors.append(
                            f"parallel scope overlap between '{c1['id']}' ({p1}) and '{c2['id']}' ({p2})"
                        )

    return errors, enriched


def render_html_board(missions_data: list[tuple[str, list[dict[str, Any]]]]) -> str:
    rows = []
    for mission_id, cards in missions_data:
        for c in cards:
            rows.append(
                "<tr>"
                f"<td>{html.escape(mission_id)}</td>"
                f"<td><strong>{html.escape(c['id'])}</strong></td>"
                f"<td>{html.escape(c['computed_state'])}</td>"
                f"<td>{html.escape(', '.join(c.get('covers', [])))}</td>"
                f"<td>{html.escape(c['tier'])} ({html.escape(c['executor_model'])})</td>"
                f"<td>{html.escape(c['auditor_model'])}</td>"
                f"<td>{html.escape(c['gate'])}</td>"
                "</tr>"
            )
    body = "\n".join(rows) if rows else "<tr><td colspan='7'>No active missions yet (Phase 0).</td></tr>"
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>FreeMarket City · Orchestrator Board</title>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 24px; background: #11161d; color: #e6edf3; }}
    h1 {{ font-size: 20px; margin-bottom: 12px; }}
    table {{ border-collapse: collapse; width: 100%; font-size: 14px; }}
    th, td {{ border: 1px solid #30363d; padding: 8px 10px; text-align: left; }}
    th {{ background: #161b22; }}
  </style>
</head>
<body>
  <h1>FreeMarket City · Local Orchestrator Board</h1>
  <table>
    <thead>
      <tr>
        <th>Mission</th><th>Card</th><th>State</th><th>Criteria</th>
        <th>Executor Tier</th><th>Cross-Family Auditor</th><th>Gate</th>
      </tr>
    </thead>
    <tbody>
      {body}
    </tbody>
  </table>
</body>
</html>
"""


def run_self_test(models_cfg: dict[str, Any]) -> int:
    sample_ok = {
        "id": "M-SELFTEST-OK",
        "criteria": {"c1": "DB ledger", "c2": "UI canvas"},
        "cards": [
            {
                "id": "K1",
                "covers": ["c1"],
                "depends_on": [],
                "allowed_paths": ["packages/db/migrations/"],
                "status": "Queued",
            },
            {
                "id": "K2",
                "covers": ["c2"],
                "depends_on": [],
                "allowed_paths": ["apps/web/src/"],
                "status": "Queued",
            },
        ],
    }
    errs, enriched = validate_mission(sample_ok, models_cfg)
    assert not errs, f"Unexpected errors in valid sample: {errs}"
    by_id = {c["id"]: c for c in enriched}
    assert by_id["K1"]["tier"] == "critical", "packages/db/ must escalate to critical"
    assert by_id["K1"]["gate"] == "G2", "packages/db/ must require G2"
    assert by_id["K1"]["auditor_family"] != by_id["K1"]["executor_family"]
    assert by_id["K2"]["computed_state"] == "Ready"

    sample_bad = {
        "id": "M-SELFTEST-BAD",
        "criteria": {"c1": "A", "c2": "B"},
        "cards": [
            {
                "id": "K1",
                "covers": ["c1"],
                "depends_on": [],
                "allowed_paths": ["packages/domain/"],
                "status": "Queued",
            },
            {
                "id": "K2",
                "covers": ["c1"],  # leaves c2 uncovered + overlaps scope
                "depends_on": [],
                "allowed_paths": ["packages/domain/ledger.ts"],
                "status": "Queued",
            },
        ],
    }
    bad_errs, _ = validate_mission(sample_bad, models_cfg)
    assert any("uncovered criteria" in e for e in bad_errs), f"Expected uncovered criteria error, got {bad_errs}"
    assert any("parallel scope overlap" in e for e in bad_errs), f"Expected overlap error, got {bad_errs}"
    print("self-test: PASS (routing, risk escalation, coverage gate, overlap detection)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FreeMarket City local deterministic orchestrator")
    parser.add_argument("--check", action="store_true", help="Validate models.json and any mission manifests")
    parser.add_argument("--self-test", action="store_true", help="Run built-in orchestrator invariant tests")
    parser.add_argument("--validate-mission", type=Path, help="Validate a single mission JSON manifest")
    parser.add_argument("--render-board", type=Path, help="Write standalone HTML status board to path")
    args = parser.parse_args()

    models_cfg = load_json(MODELS_PATH)
    cfg_errors = validate_models_config(models_cfg)
    if cfg_errors:
        for e in cfg_errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    if args.self_test:
        return run_self_test(models_cfg)

    missions_data: list[tuple[str, list[dict[str, Any]]]] = []
    if args.validate_mission:
        mission = load_json(args.validate_mission)
        errs, enriched = validate_mission(mission, models_cfg)
        if errs:
            for e in errs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1
        missions_data.append((mission.get("id", args.validate_mission.stem), enriched))
        print(f"mission '{args.validate_mission}': PASS ({len(enriched)} cards)")

    if args.check:
        rc = run_self_test(models_cfg)
        if rc != 0:
            return rc
        if MISSIONS_DIR.exists():
            for path in sorted(MISSIONS_DIR.glob("*.json")):
                mission = load_json(path)
                errs, enriched = validate_mission(mission, models_cfg)
                if errs:
                    for e in errs:
                        print(f"ERROR ({path.name}): {e}", file=sys.stderr)
                    return 1
                missions_data.append((mission.get("id", path.stem), enriched))
        print(f"orchestrator check: PASS (models.json valid, {len(missions_data)} mission manifests checked)")

    if args.render_board:
        args.render_board.parent.mkdir(parents=True, exist_ok=True)
        args.render_board.write_text(render_html_board(missions_data), encoding="utf-8")
        print(f"board written: {args.render_board}")

    if not (args.check or args.self_test or args.validate_mission or args.render_board):
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
