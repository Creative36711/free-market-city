#!/usr/bin/env python3
"""OpenRouter Sync + Prompt Cache + Vision + Batch API client (pure Python stdlib)."""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def load_env(repo_root: Path) -> None:
    """Load KEY=VALUE from .env.local / .env without overwriting existing env vars."""
    for name in (".env.local", ".env"):
        p = repo_root / name
        if not p.exists():
            continue
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


DEFAULT_PROVIDER_NAME = "openrouter"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_API_KEY_ENV = "OPENROUTER_API_KEY"


def resolve_provider_runtime(models_cfg: dict[str, Any]) -> tuple[str, str, str]:
    """Return (provider_name, base_url, api_key_env) for the active LLM provider (FMC-D-028).

    The provider lives in models.json -> 'provider'. Missing block means OpenRouter, so an
    older models.json keeps working unchanged.
    """
    prov = models_cfg.get("provider") or {}
    name = str(prov.get("name") or DEFAULT_PROVIDER_NAME).strip() or DEFAULT_PROVIDER_NAME
    base_url = str(prov.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/") or DEFAULT_BASE_URL
    key_env = str(prov.get("api_key_env") or DEFAULT_API_KEY_ENV).strip() or DEFAULT_API_KEY_ENV
    return name, base_url, key_env


def apply_provider_env_overrides(
    models_cfg: dict[str, Any], env: dict[str, str]
) -> tuple[dict[str, Any], str, str, str]:
    """Return (effective_cfg, provider_name, base_url, api_key_env) with env overrides applied.

    LLM_PROVIDER / LLM_BASE_URL allow a one-run provider switch without touching models.json.
    The Batch API wiring in this client is OpenRouter-specific, so an env switch to any other
    provider stays sync-only unless the block keeps batch_supported decided by name.
    """
    prov = dict(models_cfg.get("provider") or {})
    env_provider = (env.get("LLM_PROVIDER") or "").strip()
    env_base = (env.get("LLM_BASE_URL") or "").strip()
    if env_provider:
        prov["name"] = env_provider
        prov["batch_supported"] = env_provider == DEFAULT_PROVIDER_NAME
        if env_provider == DEFAULT_PROVIDER_NAME:
            prov["api_key_env"] = DEFAULT_API_KEY_ENV
    if env_base:
        prov["base_url"] = env_base
    effective = {**models_cfg, "provider": prov} if prov else models_cfg
    name, base_url, key_env = resolve_provider_runtime(effective)
    return effective, name, base_url, key_env


def provider_supports_mode(models_cfg: dict[str, Any], mode: str) -> bool:
    """'sync-free' mode needs a provider that actually serves a ':free' API tier (OpenRouter only).

    NanoGPT has list-price billing with no free tier, so the mode would silently 404.
    """
    if mode != "sync-free":
        return True
    name, _, _ = resolve_provider_runtime(models_cfg)
    return name == DEFAULT_PROVIDER_NAME


def extract_json_payload(raw: str) -> dict[str, Any]:
    """Extract a JSON object from raw model output (supports ```json fences)."""
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", raw)
    text = m.group(1) if m else raw.strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start == -1 or end <= start:
            raise
        data = json.loads(raw[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("Model response JSON must be an object")
    return data


def _encode_image_part(img_path: Path) -> dict[str, Any]:
    ext = img_path.suffix.lower().lstrip(".") or "png"
    if ext == "jpg":
        ext = "jpeg"
    b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/{ext};base64,{b64}"}}


def estimate_tokens(text: str) -> int:
    """Conservative token estimator (~3 chars per token for code/JSON/Russian mix)."""
    return max(1, len(text) // 3)


def truncate_for_context(text: str, max_tokens: int) -> str:
    """Keep text comfortably inside max_context_tokens budget."""
    budget_chars = max(4000, int(max_tokens * 0.65) * 3)
    if len(text) <= budget_chars:
        return text
    head = budget_chars // 2
    tail = budget_chars - head
    return text[:head] + "\n...[truncated to respect max_context_tokens]...\n" + text[-tail:]


class InsufficientBalanceError(RuntimeError):
    """HTTP 402 from the provider: no credit left. Never retried, never downgraded (FMC-D-028)."""


class BatchSubmitRejectedError(RuntimeError):
    """Raised ONLY when POST /api/v1/batches failed BEFORE a batch_id was created (safe to fallback to sync)."""


class BatchAcceptedExecutionError(RuntimeError):
    """Raised AFTER a batch_id was accepted by OpenRouter (do NOT silently re-run in sync to prevent double billing)."""

    def __init__(self, batch_id: str, message: str) -> None:
        super().__init__(message)
        self.batch_id = batch_id


@dataclass
class LLMResult:
    content: str
    model: str
    mode: str  # "sync" | "batch" | "mock"
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    batch_id: str | None = None


@dataclass
class UsageLedger:
    total_cost_usd: float = 0.0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_cached_tokens: int = 0
    calls: list[dict[str, Any]] = field(default_factory=list)
    daily_spend_path: Path | None = None

    def _today_utc(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def load_daily_spend(self) -> float:
        if not self.daily_spend_path or not self.daily_spend_path.exists():
            return 0.0
        try:
            data = json.loads(self.daily_spend_path.read_text(encoding="utf-8"))
            return float(data.get(self._today_utc(), 0.0))
        except Exception:
            return 0.0

    def _add_daily_spend(self, delta_usd: float) -> None:
        if not self.daily_spend_path or delta_usd <= 0:
            return
        self.daily_spend_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.daily_spend_path.with_suffix(".lock")
        lock_fh = lock_path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt  # type: ignore[import-not-found]

                lock_fh.seek(0)
                msvcrt.locking(lock_fh.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl  # type: ignore[import-not-found]

                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            data: dict[str, float] = {}
            if self.daily_spend_path.exists():
                try:
                    data = json.loads(self.daily_spend_path.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            day = self._today_utc()
            data[day] = round(float(data.get(day, 0.0)) + delta_usd, 6)
            tmp_path = self.daily_spend_path.with_suffix(f".tmp.{os.getpid()}")
            tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.daily_spend_path)
        finally:
            try:
                if os.name == "nt":
                    import msvcrt  # type: ignore[import-not-found]

                    lock_fh.seek(0)
                    msvcrt.locking(lock_fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl  # type: ignore[import-not-found]

                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            lock_fh.close()

    def record(self, role: str, card_id: str, res: LLMResult) -> None:
        self.total_cost_usd = round(self.total_cost_usd + res.cost_usd, 6)
        self.total_prompt_tokens += res.prompt_tokens
        self.total_completion_tokens += res.completion_tokens
        self.total_cached_tokens += res.cached_tokens
        self._add_daily_spend(res.cost_usd)
        self.calls.append(
            {
                "role": role,
                "card_id": card_id,
                "model": res.model,
                "mode": res.mode,
                "batch_id": res.batch_id,
                "cost_usd": round(res.cost_usd, 6),
                "prompt_tokens": res.prompt_tokens,
                "completion_tokens": res.completion_tokens,
                "cached_tokens": res.cached_tokens,
            }
        )


class OpenRouterClient:
    """LLM REST client (OpenAI-compatible) with sync retries, prompt cache, vision, and Batch API."""

    BASE_URL = DEFAULT_BASE_URL

    def __init__(
        self,
        api_key: str,
        models_cfg: dict[str, Any],
        referer: str = "https://github.com/Creative36711/free-market-city",
        app_title: str = "free-market-city-orchestrator",
        batch_poll_interval_sec: int = 20,
        batch_max_wait_sec: int = 24 * 3600,
        daily_spend_path: Path | None = None,
        base_url: str | None = None,
        api_key_env: str = DEFAULT_API_KEY_ENV,
    ) -> None:
        self.api_key = api_key.strip()
        self.models_cfg = models_cfg
        self.base_url = (base_url or self.BASE_URL).rstrip("/")
        self.provider_name, _, _ = resolve_provider_runtime(models_cfg)
        self.api_key_env = api_key_env
        self.provider_batch_supported = bool(
            (models_cfg.get("provider") or {}).get("batch_supported", True)
        )
        self.referer = referer
        self.app_title = app_title
        self.batch_poll_interval_sec = batch_poll_interval_sec
        self.batch_max_wait_sec = batch_max_wait_sec
        self._batch_capable_cache: set[str] | None = None
        self.ledger = UsageLedger(daily_spend_path=daily_spend_path)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": self.referer,
            "X-Title": self.app_title,
        }

    def fetch_models(self) -> list[dict[str, Any]]:
        req = urllib.request.Request(
            f"{self.base_url}/models",
            headers={"User-Agent": self.app_title},
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8")).get("data", [])

    def get_batch_capable_models(self) -> set[str]:
        if self._batch_capable_cache is not None:
            return self._batch_capable_cache
        for attempt in range(2):
            try:
                models = self.fetch_models()
                capable = {
                    m["id"][: -len(":batch")]
                    for m in models
                    if str(m.get("id", "")).endswith(":batch")
                }
                self._batch_capable_cache = capable
                return capable
            except Exception:
                if attempt == 0:
                    time.sleep(2)
        return set()

    def fetch_free_models(self) -> list[str]:
        models = self.fetch_models()
        return sorted(
            m["id"]
            for m in models
            if str(m.get("id", "")).endswith(":free")
            and not str(m.get("id", "")).startswith("~")
        )

    def verify_models_against_live(self, tolerance_pct: float = 20.0) -> tuple[list[str], list[dict[str, Any]]]:
        """Verify all models.json slugs and est_* prices against live GET /api/v1/models (D-2)."""
        live = {str(m.get("id", "")): m for m in self.fetch_models()}
        tiers = self.models_cfg.get("dev_tiers", {})
        checks: list[tuple[str, str, bool, float | None, float | None]] = []

        for tier_name in ("cheap", "standard", "critical", "reviewer"):
            t = tiers.get(tier_name) or {}
            is_batch = bool(t.get("prefer_batch_50pct"))
            if t.get("primary"):
                checks.append(
                    (
                        f"dev_tiers.{tier_name}.primary",
                        str(t["primary"]),
                        is_batch,
                        t.get("est_input_per_1m_usd"),
                        t.get("est_output_per_1m_usd"),
                    )
                )
            for fk in ("fallback", "secondary_fallback", "escalation_ceiling"):
                if t.get(fk):
                    checks.append((f"dev_tiers.{tier_name}.{fk}", str(t[fk]), False, None, None))

        # FMC-D-027 external phase-end auditor
        pa = tiers.get("phase_auditor") or {}
        if pa.get("primary"):
            checks.append(
                (
                    "dev_tiers.phase_auditor.primary",
                    str(pa["primary"]),
                    bool(pa.get("prefer_batch_50pct")),
                    pa.get("est_batch_input_per_1m_usd"),
                    pa.get("est_batch_output_per_1m_usd"),
                )
            )
        if pa.get("fallback"):
            checks.append(("dev_tiers.phase_auditor.fallback", str(pa["fallback"]), False, None, None))

        for rk, rule in (tiers.get("audit_cross_family") or {}).items():
            is_batch = bool(rule.get("prefer_batch_50pct"))
            if rule.get("primary"):
                checks.append(
                    (
                        f"audit_cross_family.{rk}.primary",
                        str(rule["primary"]),
                        is_batch,
                        rule.get("est_input_per_1m_usd"),
                        rule.get("est_output_per_1m_usd"),
                    )
                )
            for fk in ("routine_primary", "fallback"):
                if rule.get(fk):
                    checks.append((f"audit_cross_family.{rk}.{fk}", str(rule[fk]), False, None, None))

        arb = tiers.get("arbiter") or {}
        for c in arb.get("candidates", []):
            checks.append(
                (
                    "arbiter.candidate",
                    str(c["model"]),
                    bool(arb.get("prefer_batch_50pct")),
                    c.get("est_batch_input_per_1m_usd"),
                    c.get("est_batch_output_per_1m_usd"),
                )
            )
        for c in arb.get("heavy_escalation", []):
            checks.append(
                (
                    "arbiter.heavy",
                    str(c["model"]),
                    bool(arb.get("prefer_batch_50pct")),
                    c.get("est_batch_input_per_1m_usd"),
                    c.get("est_batch_output_per_1m_usd"),
                )
            )

        ai_w = (self.models_cfg.get("game_runtime") or {}).get("ai_worker_openrouter") or {}
        for gk in ("primary", "fallback"):
            if ai_w.get(gk):
                checks.append((f"game_runtime.ai_worker.{gk}", str(ai_w[gk]), False, None, None))

        issues: list[str] = []
        rows: list[dict[str, Any]] = []
        for label, slug, expect_batch, est_in, est_out in checks:
            lookup_id = f"{slug}:batch" if expect_batch and f"{slug}:batch" in live else slug
            m = live.get(lookup_id)
            if not m:
                issues.append(f"{label}: model {slug!r} not found in live /api/v1/models")
                continue
            pr = m.get("pricing") or {}
            live_in = round(float(pr.get("prompt") or 0.0) * 1_000_000, 6)
            live_out = round(float(pr.get("completion") or 0.0) * 1_000_000, 6)
            rows.append(
                {
                    "label": label,
                    "slug": lookup_id,
                    "est_in": est_in,
                    "live_in": live_in,
                    "est_out": est_out,
                    "live_out": live_out,
                    "ctx": m.get("context_length"),
                }
            )
            for name, est_v, live_v in (("input", est_in, live_in), ("output", est_out, live_out)):
                if est_v is None:
                    continue
                if live_v == 0 and est_v == 0:
                    continue
                denom = max(live_v, 1e-9)
                diff_pct = abs(float(est_v) - live_v) / denom * 100.0
                if diff_pct > tolerance_pct:
                    issues.append(
                        f"{label} ({lookup_id}) {name} drift {diff_pct:.1f}% > {tolerance_pct}%: config=${est_v} vs live=${live_v}"
                    )
        return issues, rows

    def should_use_batch(
        self,
        role_kind: str,
        model: str,
        has_local_images: bool,
        prefer_batch: bool,
    ) -> bool:
        if not prefer_batch or has_local_images:
            return False
        if model.endswith(":free"):
            return False
        # FMC-D-028: fail-closed when the active provider has no wired Batch API (e.g. NanoGPT)
        if not self.provider_batch_supported:
            return False
        batch_policy = self.models_cfg.get("batch_policy", {})
        if model in set(batch_policy.get("never_batch_models", [])):
            return False
        allowed_roles = set(batch_policy.get("use_batch_for", []))
        effective_role = "auditor_text" if role_kind == "auditor" and not has_local_images else role_kind
        if role_kind not in allowed_roles and effective_role not in allowed_roles:
            return False
        capable = self.get_batch_capable_models()
        # Fail-closed: if OpenRouter catalog fetch failed (capable is empty), fall back safely to sync
        return model in capable

    @staticmethod
    def _supports_temperature(model: str) -> bool:
        # Claude 5.5 reasoning/adaptive models reject or ignore sampling temperature
        return not model.startswith("anthropic/claude-")

    @staticmethod
    def _build_messages(
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path] | None = None,
        enable_cache_control: bool = True,
    ) -> list[dict[str, Any]]:
        if enable_cache_control:
            sys_msg: dict[str, Any] = {
                "role": "system",
                "content": [
                    {
                        "type": "text",
                        "text": system_prompt,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
            }
        else:
            sys_msg = {"role": "system", "content": system_prompt}

        if image_paths:
            parts: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
            for p in image_paths:
                if p.exists():
                    parts.append(_encode_image_part(p))
            user_msg: dict[str, Any] = {"role": "user", "content": parts}
        else:
            user_msg = {"role": "user", "content": user_prompt}
        return [sys_msg, user_msg]

    @staticmethod
    def _parse_usage(data: dict[str, Any]) -> tuple[float, int, int, int]:
        u = data.get("usage") or {}
        cost = float(u.get("cost") or 0.0)
        pt = int(u.get("prompt_tokens") or 0)
        ct = int(u.get("completion_tokens") or 0)
        details = u.get("prompt_tokens_details") or {}
        cached = int(details.get("cached_tokens") or 0)
        return cost, pt, ct, cached

    @staticmethod
    def _extract_choice_content(body_resp: dict[str, Any], model: str) -> str:
        choice = (body_resp.get("choices") or [{}])[0]
        finish_reason = str(choice.get("finish_reason") or "").lower()
        if finish_reason == "length":
            raise RuntimeError(
                f"{model} output truncated (finish_reason=length); split card into smaller files or raise max_tokens"
            )
        return str((choice.get("message") or {}).get("content") or "")

    @staticmethod
    def _provider_prefs(model: str, use_cache_ctrl: bool) -> dict[str, Any] | None:
        # Keep Prompt Cache warm by preferring first-party Anthropic endpoint across turns
        if use_cache_ctrl and model.startswith("anthropic/"):
            return {"order": ["Anthropic"], "allow_fallbacks": True}
        return None

    def call_sync(
        self,
        *,
        role: str,
        card_id: str,
        models: list[str],
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path] | None = None,
        reasoning_effort: str | None = None,
        temperature: float | None = 0.1,
        max_tokens: int = 16384,
        timeout_sec: int = 300,
    ) -> LLMResult:
        if not self.api_key:
            raise RuntimeError(f"{self.api_key_env} is empty")
        last_err = "No candidate models"
        for model in models:
            use_cache_ctrl = model.startswith("anthropic/") or model.startswith("google/")
            messages = self._build_messages(
                system_prompt, user_prompt, image_paths=image_paths, enable_cache_control=use_cache_ctrl
            )
            payload_obj: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "max_tokens": max_tokens,
            }
            prov = self._provider_prefs(model, use_cache_ctrl)
            if prov:
                payload_obj["provider"] = prov
            if temperature is not None and self._supports_temperature(model):
                payload_obj["temperature"] = temperature
            if reasoning_effort:
                payload_obj["reasoning"] = {"effort": reasoning_effort}
            body = json.dumps(payload_obj).encode("utf-8")

            for attempt, delay in enumerate((0, 3, 8), 1):
                if delay:
                    time.sleep(delay)
                req = urllib.request.Request(
                    f"{self.base_url}/chat/completions",
                    data=body,
                    headers=self._headers(),
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    content = self._extract_choice_content(data, model)
                    cost, pt, ct, cached = self._parse_usage(data)
                    res = LLMResult(
                        content=content,
                        model=model,
                        mode="sync",
                        cost_usd=cost,
                        prompt_tokens=pt,
                        completion_tokens=ct,
                        cached_tokens=cached,
                    )
                    self.ledger.record(role, card_id, res)
                    return res
                except urllib.error.HTTPError as e:
                    txt = e.read().decode("utf-8", "replace")
                    last_err = f"{model} HTTP {e.code}: {txt[:300]}"
                    if e.code == 402:
                        # FMC-D-028: out of credit -> Owner decision, never a silent model downgrade
                        raise InsufficientBalanceError(
                            f"{self.provider_name} HTTP 402 (insufficient balance): {txt[:300]}"
                        ) from e
                    if e.code == 400 and use_cache_ctrl:
                        use_cache_ctrl = False
                        payload_obj.pop("provider", None)
                        payload_obj["messages"] = self._build_messages(
                            system_prompt, user_prompt, image_paths=image_paths, enable_cache_control=False
                        )
                        body = json.dumps(payload_obj).encode("utf-8")
                        continue
                    if e.code == 429:
                        ra = e.headers.get("Retry-After") if e.headers else None
                        try:
                            wait_s = min(60.0, max(2.0, float(ra))) if ra else float(3 * attempt)
                        except ValueError:
                            wait_s = float(3 * attempt)
                        time.sleep(wait_s)
                        continue
                    if e.code in (404, 500, 502, 503):
                        continue
                    raise RuntimeError(last_err) from e
                except (TimeoutError, urllib.error.URLError, OSError) as e:
                    last_err = f"{model} network/timeout ({attempt}): {e}"
                    break
        raise RuntimeError(f"All sync candidate models failed: {last_err}")

    def poll_existing_batch(
        self,
        *,
        batch_id: str,
        role: str,
        card_id: str,
        model: str,
    ) -> LLMResult:
        """Poll an already-accepted OpenRouter batch_id with transient network tolerance."""
        deadline = time.time() + self.batch_max_wait_sec
        consecutive_net_errs = 0
        while time.time() < deadline:
            poll_req = urllib.request.Request(
                f"{self.base_url}/batches/{batch_id}",
                headers=self._headers(),
            )
            try:
                with urllib.request.urlopen(poll_req, timeout=30) as p_resp:
                    status_obj = json.loads(p_resp.read().decode("utf-8"))
                consecutive_net_errs = 0
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503) and consecutive_net_errs < 10:
                    consecutive_net_errs += 1
                    time.sleep(self.batch_poll_interval_sec)
                    continue
                raise BatchAcceptedExecutionError(
                    str(batch_id), f"{model} batch {batch_id} poll HTTP {e.code}"
                ) from e
            except (TimeoutError, urllib.error.URLError, OSError) as e:
                if consecutive_net_errs < 10:
                    consecutive_net_errs += 1
                    time.sleep(self.batch_poll_interval_sec)
                    continue
                raise BatchAcceptedExecutionError(
                    str(batch_id), f"{model} batch {batch_id} poll network failed: {e}"
                ) from e

            data_obj = status_obj.get("data", status_obj)
            st = str(data_obj.get("status", "")).lower()
            if st == "completed":
                results = data_obj.get("results") or []
                if not results:
                    res_req = urllib.request.Request(
                        f"{self.base_url}/batches/{batch_id}/results",
                        headers=self._headers(),
                    )
                    with urllib.request.urlopen(res_req, timeout=30) as r_resp:
                        results = json.loads(r_resp.read().decode("utf-8")).get("data", [])
                first = results[0] if results else {}
                body_resp = (first.get("response") or {}).get("body") or first.get("body") or {}
                try:
                    content = self._extract_choice_content(body_resp, model)
                except RuntimeError as exc:
                    raise BatchAcceptedExecutionError(str(batch_id), str(exc)) from exc
                batch_usage = data_obj.get("usage") or body_resp.get("usage") or {}
                cost = float(batch_usage.get("cost") or 0.0)
                pt = int(batch_usage.get("prompt_tokens") or 0)
                ct = int(batch_usage.get("completion_tokens") or 0)
                details = batch_usage.get("prompt_tokens_details") or {}
                cached = int(details.get("cached_tokens") or 0)
                res = LLMResult(
                    content=content,
                    model=model,
                    mode="batch",
                    cost_usd=cost,
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cached_tokens=cached,
                    batch_id=str(batch_id),
                )
                self.ledger.record(role, card_id, res)
                return res
            if st in {"failed", "expired", "cancelled"}:
                raise BatchAcceptedExecutionError(
                    str(batch_id), f"{model} batch {batch_id} ended with status={st}"
                )
            time.sleep(self.batch_poll_interval_sec)

        raise BatchAcceptedExecutionError(
            str(batch_id),
            f"{model} batch {batch_id} still pending past wait window ({self.batch_max_wait_sec}s)",
        )

    def call_batch_single(
        self,
        *,
        role: str,
        card_id: str,
        models: list[str],
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = 0.1,
        max_tokens: int = 8192,
        on_batch_created: Any = None,
    ) -> LLMResult:
        """Submit a Batch job and poll until completion. Raises BatchSubmitRejectedError before batch_id exists."""
        if not self.api_key:
            raise RuntimeError(f"{self.api_key_env} is empty")
        custom_id = f"{role}-{card_id}-{int(time.time())}"
        last_submit_err = "No batch model accepted submit"

        for model in models:
            # Batch jobs have >=5-min/hour latency while ephemeral cache TTL is 5m; avoid +25% cache_write fee (D-8)
            messages = self._build_messages(
                system_prompt, user_prompt, image_paths=None, enable_cache_control=False
            )
            req_body: dict[str, Any] = {"messages": messages, "max_tokens": max_tokens}
            if temperature is not None and self._supports_temperature(model):
                req_body["temperature"] = temperature
            submit_payload: dict[str, Any] = {
                "endpoint": "/v1/chat/completions",
                "model": model,
                "requests": [{"custom_id": custom_id, "body": req_body}],
            }
            submit_body = json.dumps(submit_payload).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base_url}/batches",
                data=submit_body,
                headers=self._headers(),
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    job = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                txt = e.read().decode("utf-8", "replace")
                last_submit_err = f"{model} batch submit HTTP {e.code}: {txt[:300]}"
                if e.code == 402:
                    raise InsufficientBalanceError(
                        f"{self.provider_name} batch submit HTTP 402 (insufficient balance): {txt[:300]}"
                    ) from e
                if e.code in (400, 404, 429, 500, 502, 503):
                    continue
                raise BatchSubmitRejectedError(last_submit_err) from e
            except (TimeoutError, urllib.error.URLError, OSError) as e:
                last_submit_err = f"{model} batch submit network error: {e}"
                continue

            batch_id = job.get("id") or (job.get("data") or {}).get("id")
            if not batch_id:
                last_submit_err = f"{model} batch submit missing id: {job}"
                continue

            if on_batch_created is not None:
                on_batch_created(str(batch_id), model)

            # Once batch_id is accepted, NEVER silently fall back to sync (avoids double billing)
            return self.poll_existing_batch(
                batch_id=str(batch_id), role=role, card_id=card_id, model=model
            )

        raise BatchSubmitRejectedError(last_submit_err)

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
        eff_max_tokens = max_tokens or (16384 if role_kind == "executor" else 8192)
        has_imgs = bool(image_paths)
        if self.should_use_batch(role_kind, models[0], has_imgs, prefer_batch):
            try:
                return self.call_batch_single(
                    role=role,
                    card_id=card_id,
                    models=models,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    max_tokens=eff_max_tokens,
                    on_batch_created=on_batch_created,
                )
            except BatchSubmitRejectedError as exc:
                # Safe fallback: no batch_id was created, log explicitly and run sync
                print(
                    f"[openrouter] batch submit rejected before queue ({exc}); falling back to sync",
                    flush=True,
                )
        return self.call_sync(
            role=role,
            card_id=card_id,
            models=models,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            image_paths=image_paths,
            reasoning_effort=reasoning_effort,
            max_tokens=eff_max_tokens,
            timeout_sec=timeout_sec,
        )
