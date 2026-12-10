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
from openrouter import (  # noqa: E402
    DEFAULT_PROVIDER_NAME,
    apply_provider_env_overrides,
    InsufficientBalanceError,
    OpenRouterClient,
    load_env,
    provider_supports_mode,
)
from orchestrator import load_json, validate_models_config, validate_roles_config  # noqa: E402
from worktree import run_cmd  # noqa: E402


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
        help=(
            "production = models.json (sync+cache, batch when the provider supports it); "
            "sync-free = OpenRouter :free dry-run only (unavailable on pay-per-use providers)"
        ),
    )
    ap.add_argument(
        "--no-batch",
        action="store_true",
        help="Run Auditor/Reviewer in sync+cache instead of OpenRouter :batch (avoids queue wait on single-card audits)",
    )
    ap.add_argument("--budget-usd", type=float, default=None, help="Override run/phase budget cap in USD")
    ap.add_argument("--daily-cap-usd", type=float, default=None, help="Override UTC daily cap in USD (or DEV_DAILY_CAP_USD)")
    ap.add_argument("--list-free", action="store_true", help="Print currently available OpenRouter :free models")
    ap.add_argument(
        "--verify-models",
        action="store_true",
        help="Verify all models.json slugs and est_* prices against live OpenRouter /api/v1/models (D-2)",
    )
    ap.add_argument(
        "--open-pr",
        action="store_true",
        help="Push mission branch and open GitHub PR via `gh` after MISSION_ACCEPTED_WAIT_OWNER (D-13)",
    )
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

    # FMC-D-028: provider comes from models.json -> "provider" (name/base_url/api_key_env);
    # LLM_PROVIDER / LLM_BASE_URL / LLM_API_KEY override it for a single run.
    models_cfg, provider_name, provider_base_url, provider_key_env = apply_provider_env_overrides(
        models_cfg, dict(os.environ)
    )
    api_key = os.environ.get("LLM_API_KEY", "").strip() or os.environ.get(provider_key_env, "").strip()
    daily_spend_path = repo_root / ".artifacts" / "orchestrator" / "daily-spend.json"
    client = OpenRouterClient(
        api_key=api_key,
        models_cfg=models_cfg,
        daily_spend_path=daily_spend_path,
        base_url=provider_base_url,
        api_key_env=provider_key_env,
    )

    if not provider_supports_mode(models_cfg, args.mode):
        print(
            f"ERROR: --mode {args.mode} requires provider '{DEFAULT_PROVIDER_NAME}' (a ':free' API tier); "
            f"active provider is '{provider_name}'. Use deterministic mocks "
            f"(python3 tools/orchestrator/test_engine.py) or a capped production smoke run instead.",
            file=sys.stderr,
        )
        return 1

    if args.list_free:
        if provider_name != DEFAULT_PROVIDER_NAME:
            print(
                f"ERROR: --list-free only works on '{DEFAULT_PROVIDER_NAME}'; "
                f"active provider '{provider_name}' has no free tier",
                file=sys.stderr,
            )
            return 1
        free_ids = client.fetch_free_models()
        print(f"Found {len(free_ids)} :free models:")
        for mid in free_ids:
            print(f"  - {mid}")
        return 0

    if args.verify_models:
        if provider_name != DEFAULT_PROVIDER_NAME:
            print(
                f"NOTE: provider '{provider_name}' catalog may expose a different pricing shape than "
                "OpenRouter; treat drift/not-found as a hint to re-check ids by hand (FMC-D-028).",
                file=sys.stderr,
            )
        issues, rows = client.verify_models_against_live()
        for r in rows:
            est_str = f"cfg=${r['est_in']}/${r['est_out']}" if r["est_in"] is not None else "cfg=fallback"
            print(
                f"  {r['slug']:42s} live=${r['live_in']:.4f}/${r['live_out']:.4f}  {est_str}  ctx={r['ctx']}"
            )
        if issues:
            for iss in issues:
                print(f"ERROR: {iss}", file=sys.stderr)
            return 1
        print(f"verify-models: PASS ({len(rows)} model entries within tolerance)")
        return 0

    if not args.mission and not args.plan_next and not args.resume:
        ap.print_help()
        return 0

    if not api_key:
        print(
            f"ERROR: {provider_key_env} is required in env or .env.local (provider='{provider_name}'; "
            f"LLM_API_KEY overrides it)",
            file=sys.stderr,
        )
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
    try:
        outcome = engine.run_single_mission(
            mission=mission,
            completed_missions=args.completed,
            resume_state=resume_state,
        )
    except InsufficientBalanceError as exc:
        print(f"BLOCKED_WAIT_OWNER: provider balance exhausted (HTTP 402): {exc}", file=sys.stderr)
        print(f"SPENT=${client.ledger.total_cost_usd:.4f}", file=sys.stderr)
        return 2
    print(f"OUTCOME={outcome.status} MISSION={outcome.mission_id} COST=${outcome.cost_usd:.4f}")
    print(f"SUMMARY: {outcome.summary}")
    if outcome.report_path:
        print(f"REPORT: {outcome.report_path}")
    if args.open_pr and outcome.exit_code == 0:
        rc_br, br_out = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo_root)
        branch = br_out.strip()
        if rc_br == 0 and branch not in {"main", "master", "HEAD"}:
            rc_p, out_p = run_cmd(["git", "push", "-u", "origin", branch], repo_root, timeout_sec=120)
            if rc_p == 0:
                rc_pr, out_pr = run_cmd(
                    [
                        "gh",
                        "pr",
                        "create",
                        "--base",
                        "main",
                        "--head",
                        branch,
                        "--title",
                        f"feat({outcome.mission_id}): mission {outcome.mission_id} ready for Owner review",
                        "--body",
                        outcome.summary,
                    ],
                    repo_root,
                    timeout_sec=120,
                )
                print(f"PR_CREATE rc={rc_pr}: {out_pr}")
            else:
                print(f"WARN: git push failed: {out_p}", file=sys.stderr)
    return outcome.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
