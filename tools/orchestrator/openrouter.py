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


def extract_json_payload(raw: str) -> dict[str, Any]:
    """Extract a JSON object from raw model output (supports ```json fences)."""
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", raw)
    text = m.group(1) if m else raw.strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Fallback: locate outermost {...}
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


@dataclass
class LLMResult:
    content: str
    model: str
    mode: str  # "sync" | "batch" | "mock"
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0


@dataclass
class UsageLedger:
    total_cost_usd: float = 0.0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_cached_tokens: int = 0
    calls: list[dict[str, Any]] = field(default_factory=list)

    def record(self, role: str, card_id: str, res: LLMResult) -> None:
        self.total_cost_usd = round(self.total_cost_usd + res.cost_usd, 6)
        self.total_prompt_tokens += res.prompt_tokens
        self.total_completion_tokens += res.completion_tokens
        self.total_cached_tokens += res.cached_tokens
        self.calls.append(
            {
                "role": role,
                "card_id": card_id,
                "model": res.model,
                "mode": res.mode,
                "cost_usd": round(res.cost_usd, 6),
                "prompt_tokens": res.prompt_tokens,
                "completion_tokens": res.completion_tokens,
                "cached_tokens": res.cached_tokens,
            }
        )


class OpenRouterClient:
    """OpenRouter REST client with sync retries, prompt cache, vision, and Batch API."""

    BASE_URL = "https://openrouter.ai/api/v1"

    def __init__(
        self,
        api_key: str,
        models_cfg: dict[str, Any],
        referer: str = "https://github.com/Creative36711/free-market-city",
        app_title: str = "free-market-city-orchestrator",
        batch_poll_interval_sec: int = 20,
        batch_max_wait_sec: int = 24 * 3600,
    ) -> None:
        self.api_key = api_key.strip()
        self.models_cfg = models_cfg
        self.referer = referer
        self.app_title = app_title
        self.batch_poll_interval_sec = batch_poll_interval_sec
        self.batch_max_wait_sec = batch_max_wait_sec
        self._batch_capable_cache: set[str] | None = None
        self.ledger = UsageLedger()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": self.referer,
            "X-Title": self.app_title,
        }

    def fetch_models(self) -> list[dict[str, Any]]:
        req = urllib.request.Request(
            f"{self.BASE_URL}/models",
            headers={"User-Agent": self.app_title},
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8")).get("data", [])

    def get_batch_capable_models(self) -> set[str]:
        if self._batch_capable_cache is not None:
            return self._batch_capable_cache
        try:
            models = self.fetch_models()
            capable = {
                m["id"][: -len(":batch")]
                for m in models
                if str(m.get("id", "")).endswith(":batch")
            }
            self._batch_capable_cache = capable
        except Exception:
            self._batch_capable_cache = set()
        return self._batch_capable_cache

    def fetch_free_models(self) -> list[str]:
        models = self.fetch_models()
        return sorted(
            m["id"]
            for m in models
            if str(m.get("id", "")).endswith(":free")
            and not str(m.get("id", "")).startswith("~")
        )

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
        batch_policy = self.models_cfg.get("batch_policy", {})
        if model in set(batch_policy.get("never_batch_models", [])):
            return False
        allowed_roles = set(batch_policy.get("use_batch_for", []))
        effective_role = "auditor_text" if role_kind == "auditor" and not has_local_images else role_kind
        if role_kind not in allowed_roles and effective_role not in allowed_roles:
            return False
        capable = self.get_batch_capable_models()
        return (not capable) or (model in capable)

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
        temperature: float = 0.1,
        timeout_sec: int = 120,
    ) -> LLMResult:
        if not self.api_key:
            raise RuntimeError("OPENROUTER_API_KEY is empty")
        last_err = "No candidate models"
        for model in models:
            use_cache_ctrl = model.startswith("anthropic/") or model.startswith("google/")
            messages = self._build_messages(
                system_prompt, user_prompt, image_paths=image_paths, enable_cache_control=use_cache_ctrl
            )
            payload_obj: dict[str, Any] = {
                "model": model,
                "temperature": temperature,
                "messages": messages,
            }
            if reasoning_effort:
                payload_obj["reasoning"] = {"effort": reasoning_effort}
            body = json.dumps(payload_obj).encode("utf-8")

            for attempt, delay in enumerate((0, 4), 1):
                if delay:
                    time.sleep(delay)
                req = urllib.request.Request(
                    f"{self.BASE_URL}/chat/completions",
                    data=body,
                    headers=self._headers(),
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    content = data["choices"][0]["message"]["content"]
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
                    if e.code == 400 and use_cache_ctrl:
                        # Retry once without cache_control wrapper
                        use_cache_ctrl = False
                        payload_obj["messages"] = self._build_messages(
                            system_prompt, user_prompt, image_paths=image_paths, enable_cache_control=False
                        )
                        body = json.dumps(payload_obj).encode("utf-8")
                        continue
                    if e.code in (404, 429, 500, 502, 503):
                        continue
                    raise RuntimeError(last_err) from e
                except (TimeoutError, urllib.error.URLError, OSError) as e:
                    last_err = f"{model} network/timeout ({attempt}): {e}"
                    break
        raise RuntimeError(f"All sync candidate models failed: {last_err}")

    def call_batch_single(
        self,
        *,
        role: str,
        card_id: str,
        models: list[str],
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> LLMResult:
        """Submit a 1-item (or small) OpenRouter Batch job and poll until completion."""
        if not self.api_key:
            raise RuntimeError("OPENROUTER_API_KEY is empty")
        custom_id = f"{role}-{card_id}-{int(time.time())}"
        last_err = "No batch model succeeded"

        for model in models:
            messages = self._build_messages(
                system_prompt, user_prompt, image_paths=None, enable_cache_control=False
            )
            submit_body = json.dumps(
                {
                    "endpoint": "/v1/chat/completions",
                    "model": model,
                    "requests": [
                        {
                            "custom_id": custom_id,
                            "body": {
                                "temperature": temperature,
                                "messages": messages,
                            },
                        }
                    ],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{self.BASE_URL}/batches",
                data=submit_body,
                headers=self._headers(),
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    job = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                txt = e.read().decode("utf-8", "replace")
                last_err = f"{model} batch submit HTTP {e.code}: {txt[:300]}"
                if e.code in (400, 404, 429, 500, 502, 503):
                    continue
                raise RuntimeError(last_err) from e
            except (TimeoutError, urllib.error.URLError, OSError) as e:
                last_err = f"{model} batch submit network error: {e}"
                continue

            batch_id = job.get("id") or (job.get("data") or {}).get("id")
            if not batch_id:
                last_err = f"{model} batch submit missing id: {job}"
                continue

            deadline = time.time() + self.batch_max_wait_sec
            while time.time() < deadline:
                poll_req = urllib.request.Request(
                    f"{self.BASE_URL}/batches/{batch_id}",
                    headers=self._headers(),
                )
                with urllib.request.urlopen(poll_req, timeout=30) as p_resp:
                    status_obj = json.loads(p_resp.read().decode("utf-8"))
                data_obj = status_obj.get("data", status_obj)
                st = str(data_obj.get("status", "")).lower()
                if st == "completed":
                    results = data_obj.get("results") or []
                    if not results:
                        # Fallback paginated endpoint
                        res_req = urllib.request.Request(
                            f"{self.BASE_URL}/batches/{batch_id}/results",
                            headers=self._headers(),
                        )
                        with urllib.request.urlopen(res_req, timeout=30) as r_resp:
                            results = json.loads(r_resp.read().decode("utf-8")).get("data", [])
                    first = results[0] if results else {}
                    body_resp = (first.get("response") or {}).get("body") or first.get("body") or {}
                    content = body_resp["choices"][0]["message"]["content"]
                    batch_usage = data_obj.get("usage") or body_resp.get("usage") or {}
                    cost = float(batch_usage.get("cost") or 0.0)
                    pt = int(batch_usage.get("prompt_tokens") or 0)
                    ct = int(batch_usage.get("completion_tokens") or 0)
                    res = LLMResult(
                        content=content,
                        model=model,
                        mode="batch",
                        cost_usd=cost,
                        prompt_tokens=pt,
                        completion_tokens=ct,
                    )
                    self.ledger.record(role, card_id, res)
                    return res
                if st in {"failed", "expired", "cancelled"}:
                    last_err = f"{model} batch {batch_id} ended with status={st}"
                    break
                time.sleep(self.batch_poll_interval_sec)
        raise RuntimeError(f"Batch execution failed ({last_err})")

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
        has_imgs = bool(image_paths)
        if self.should_use_batch(role_kind, models[0], has_imgs, prefer_batch):
            try:
                return self.call_batch_single(
                    role=role,
                    card_id=card_id,
                    models=models,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                )
            except Exception:
                # Graceful fallback to sync if batch endpoint rejects or times out
                pass
        return self.call_sync(
            role=role,
            card_id=card_id,
            models=models,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            image_paths=image_paths,
            reasoning_effort=reasoning_effort,
        )
