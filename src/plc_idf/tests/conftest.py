"""Shared fixtures for public SDK tests.

`installed_toolchain` is the single place that decides which MatIEC compiler the
real-compilation tests use: `PLCIDF_OPEN_LINUX_TOOLCHAIN` when set, otherwise
the cache directory that `plcidf toolchain --install` writes. Tests skip when no
compiler is installed, so a static checkout still runs the contract tests. Only
the local filesystem is inspected; no device identity, PLC connection or vendor
software is involved.
"""
import os
import platform
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

# Where `plcidf toolchain --install` puts the pinned compiler by default.
DEFAULT_TOOLCHAIN = Path.home() / ".cache" / "plcidf" / "matiec"


def installed_toolchain():
    """Return a verified MatIEC toolchain directory for this host, or None.

    Returns None when the host has no local scan runtime (not Linux/macOS) or
    when no `toolchain.json` is present, so callers skip instead of failing.
    """
    if platform.system() not in ("Linux", "Darwin"):
        return None
    root = Path(os.environ.get("PLCIDF_OPEN_LINUX_TOOLCHAIN") or DEFAULT_TOOLCHAIN)
    return root if (root / "toolchain.json").is_file() else None


@pytest.fixture(scope="module")
def real_toolchain():
    """Verified MatIEC toolchain for real compilation, or a skip."""
    root = installed_toolchain()
    if root is None:
        pytest.skip("no MatIEC toolchain for this host; run: plcidf toolchain --install --json")
    return root


@pytest.fixture
def repo_root():
    return REPO_ROOT


@pytest.fixture
def clean_env(monkeypatch):
    """Keep discovery tests independent of application and SDK selection."""
    for name in ("PLCIDF_CONFIG", "PLCIDF_ROOT", "PY2PLC_CONFIG", "PY2PLC_ROOT", "PLC_IDF_PATH"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch
