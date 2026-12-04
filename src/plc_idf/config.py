"""SDK/application discovery without manufacturer or site defaults.

PLC_IDF_PATH identifies an SDK checkout, analogous to IDF_PATH. Applications
are discovered by their own plcidf.json; build/runtime files stay with them.
"""
from __future__ import annotations
import os
from pathlib import Path
import tomllib

CONFIG_NAME = ".plcidf.toml"
ROOT_MARKER = Path("plcidf.json")
DEFAULTS = {"paths": {}, "build": {"directory": "build"}}

class Section:
    def __init__(self, data): self._data = data
    def __getattr__(self, key):
        try: return self._data[key]
        except KeyError: raise AttributeError(key) from None
    def __getitem__(self, key): return self._data[key]
    def __contains__(self, key): return key in self._data
    def get(self, key, default=None): return self._data.get(key, default)
    def to_dict(self): return dict(self._data)

class Config:
    def __init__(self, data, source=None):
        self._merged, self.source = data, source
        for name, section in data.items(): setattr(self, name, Section(section))
    def get(self, section, key, default=None): return self._merged.get(section, {}).get(key, default)

def sdk_root():
    """Locate an explicitly selected SDK or this installation's resource root."""
    given = os.environ.get("PLC_IDF_PATH")
    if given:
        root = Path(given).expanduser().resolve()
        if not (root / "pyproject.toml").is_file():
            raise ValueError("PLC_IDF_PATH must identify an SDK checkout")
        return root
    checkout = Path(__file__).resolve().parents[2]
    if (checkout / "pyproject.toml").is_file() and (checkout / "src/plc_idf").is_dir():
        return checkout
    return Path(__file__).parent / "_resources"

def find_project_root(explicit=None):
    """Find an application; never select the SDK as its writable fallback."""
    if explicit: return Path(explicit).expanduser().resolve()
    selected = os.environ.get("PLCIDF_ROOT") or os.environ.get("PY2PLC_ROOT")
    if selected: return Path(selected).expanduser().resolve()
    cwd = Path.cwd()
    for root in (cwd, *cwd.parents):
        if (root / ROOT_MARKER).is_file() or (root / CONFIG_NAME).is_file(): return root
    return cwd

def runtime_asset(project_root, relative):
    """Resolve public SDK assets from checkout or installed wheel resources."""
    for root in (Path(project_root), sdk_root(), Path(__file__).parent / "_resources"):
        candidate = root / relative
        if candidate.exists(): return candidate
    return Path(__file__).parent / "_resources" / relative

def find_config_file(project_root):
    selected = os.environ.get("PLCIDF_CONFIG") or os.environ.get("PY2PLC_CONFIG")
    if selected: return Path(selected) if Path(selected).is_file() else None
    path = Path(project_root) / CONFIG_NAME
    return path if path.is_file() else None

def load_config(config_path=None, project_root=None):
    """Load optional SDK options; target/device details belong to projects."""
    root = find_project_root(project_root)
    path = Path(config_path).expanduser().resolve() if config_path else find_config_file(root)
    data = {}
    if path:
        with path.open("rb") as source: data = tomllib.load(source)
    data.setdefault("paths", {})["project_root"] = str(root)
    data["paths"]["sdk_root"] = str(sdk_root())
    return Config(data, path)
