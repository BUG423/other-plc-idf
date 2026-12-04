"""Shared fixtures for public SDK tests; no device identities or host probes."""
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


@pytest.fixture
def repo_root():
    return REPO_ROOT


@pytest.fixture
def clean_env(monkeypatch):
    """Keep discovery tests independent of application and SDK selection."""
    for name in ("PLCIDF_CONFIG", "PLCIDF_ROOT", "PY2PLC_CONFIG", "PY2PLC_ROOT", "PLC_IDF_PATH"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch
