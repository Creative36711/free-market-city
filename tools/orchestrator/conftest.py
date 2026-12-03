"""Pytest fixtures for FreeMarket City orchestrator test suite."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ORCH_DIR = Path(__file__).resolve().parent
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from orchestrator import load_json  # noqa: E402


@pytest.fixture
def models_cfg() -> dict:
    return load_json(ORCH_DIR / "models.json")


@pytest.fixture
def roles_cfg() -> dict:
    return load_json(ORCH_DIR / "roles.json")
