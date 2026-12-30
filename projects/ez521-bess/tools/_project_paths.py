"""Resolve private Python packages and the separate public SDK, without I/O.

configure() changes only this process's import search path. PLC_IDF_PATH takes
precedence over the bundled SDK and config/runtime.toml's local checkout fallback. No device access,
process execution, log creation or environment mutation occurs here.
"""
from pathlib import Path
import os
import sys
import tomllib

def configure() -> Path:
    """Return this project root after adding its packages and public SDK source."""
    root = Path(__file__).resolve().parents[1]
    sdk = os.environ.get("PLC_IDF_PATH")
    config = root / "config/runtime.toml"
    if not sdk and (root.parent.parent / 'src/plc_idf').is_dir():
        sdk = root.parent.parent
    if not sdk and config.is_file():
        sdk = tomllib.loads(config.read_text()).get("sdk", {}).get("local_path")
    if sdk and (Path(sdk) / "src/plc_idf").is_dir():
        path = str(Path(sdk).resolve() / "src")
        if path not in sys.path:
            sys.path.insert(0, path)
    for path in (root / "python", root):
        value = str(path)
        if value not in sys.path:
            sys.path.insert(0, value)
    return root
