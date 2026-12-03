#!/usr/bin/env python3
"""CLI entrypoint for the live FreeMarket City local orchestrator."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ORCH_DIR = Path(__file__).resolve().parent
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from engine import OrchestratorEngine  # noqa: E402
from openrouter import OpenRouterClient, load_env  # noqa: E402
from orchestrator import load_json, validate_models_config, validate_roles_config  # noqa: E402


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    ap = argparse.ArgumentParser(description="FreeMarket City live local orchestrator")
    ap.add_argument("--repo-root", type=Path, default=ORCH_DIR.parents[1], help="Target git repository root")
    ap.add_argument("--models", type=Path, default=ORCH_DIR / "models.json", help="Path to models.json")
    ap.add_argument("--roles", type=Path, default=ORCH_DIR / "roles.json", help="Path to roles.json")
    ap.add_argument(
        "--mission",
        type=Path,
        help="Manual override: run an explicit mission JSON manifest instead of Reviewer --plan-next",
    )
    ap.add_argument(
        "--plan-next",
        action="store_true",
        help="Standard Variant A workflow: Reviewer autonomously plans strictly 1 next mission and owns it end-to-end",
    )
    ap.add_argument(
        "--resume",
        type=Path,
        help="Resume an interrupted mission from its .artifacts/orchestrator/<ID>-state.json file",
    )
    ap.add_argument(
        "--completed",
        nargs="*",
        default=[],
        help="IDs of already-accepted missions (for --plan-next)",
    )
    ap.add_argument(
        "--mode",
        choices=("production", "sync-free"),
        default="production",
        help="production = models.json (:batch + sync+cache); sync-free = OpenRouter :free dry-run",
    )
    ap.add_argument(
        "--no-batch",
        action="store_true",
        help="Run Auditor/Reviewer in sync+cache instead of OpenRouter :batch (avoids queue wait on single-card audits)",
    )
    ap.add_argument("--budget-usd", type=float, default=None, help="Override run/phase budget cap in USD")
    ap.add_argument("--daily-cap-usd", type=float, default=None, help="Override UTC daily cap in USD (or DEV_DAILY_CAP_USD)")
    ap.add_argument("--list-free", action="store_true", help="Print currently available OpenRouter :free models")
    args = ap.parse_args()

    repo_root = args.repo_root.resolve()
    load_env(repo_root)

    models_cfg = load_json(args.models)
    roles_cfg = load_json(args.roles)
    errs = validate_models_config(models_cfg) + validate_roles_config(roles_cfg)
    if errs:
        for e in errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    daily_spend_path = repo_root / ".artifacts" / "orchestrator" / "daily-spend.json"
    client = OpenRouterClient(
        api_key=api_key,
        models_cfg=models_cfg,
        daily_spend_path=daily_spend_path,
    )

    if args.list_free:
        free_ids = client.fetch_free_models()
        print(f"Found {len(free_ids)} :free models:")
        for mid in free_ids:
            print(f"  - {mid}")
        return 0

    if not args.mission and not args.plan_next and not args.resume:
        ap.print_help()
        return 0

    if not api_key:
        print("ERROR: OPENROUTER_API_KEY is required in env or .env.local", file=sys.stderr)
        return 1

    mission = json.loads(args.mission.read_text(encoding="utf-8")) if args.mission else None
    resume_state = json.loads(args.resume.read_text(encoding="utf-8")) if args.resume else None
    engine = OrchestratorEngine(
        repo_root=repo_root,
        models_cfg=models_cfg,
        roles_cfg=roles_cfg,
        client=client,
        mode=args.mode,
        no_batch=args.no_batch,
        budget_cap_usd=args.budget_usd,
        daily_cap_usd=args.daily_cap_usd,
    )
    outcome = engine.run_single_mission(
        mission=mission,
        completed_missions=args.completed,
        resume_state=resume_state,
    )
    print(f"OUTCOME={outcome.status} MISSION={outcome.mission_id} COST=${outcome.cost_usd:.4f}")
    print(f"SUMMARY: {outcome.summary}")
    if outcome.report_path:
        print(f"REPORT: {outcome.report_path}")
    return outcome.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
