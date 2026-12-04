"""Target-neutral application contracts and shared project diagnostics.

Built-in local projects use schema2; project-owned target components use schema3.
A contract check is neither compilation nor a device operation.
"""
from __future__ import annotations
from dataclasses import asdict, dataclass, field
import hashlib
from pathlib import Path
import re

MANIFEST = "plcidf.json"
NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*\Z")

@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    path: str
    line: int = 1
    column: int = 1
    severity: str = "error"

@dataclass
class ProjectCheck:
    root: str
    diagnostics: list[Diagnostic] = field(default_factory=list)
    source_hashes: dict[str, str] = field(default_factory=dict)
    manifest: dict | None = None

    @property
    def ok(self):
        return not any(item.severity == "error" for item in self.diagnostics)

    def as_dict(self):
        return {"schema_version": 3, "ok": self.ok, "root": self.root,
                "validation": "offline-project-contract-check", "compiled": False,
                "device_access": False, "source_hashes": self.source_hashes,
                "limitations": ["Compilation and target execution are separate operations"],
                "diagnostics": [asdict(item) for item in self.diagnostics]}

def create_project(path, *, name=None, cycle_ms=20):
    """Create the public local template, never a manufacturer project."""
    from .open_project import create_open_project
    return create_open_project(path, name=name, cycle_ms=cycle_ms)

def check_project(path):
    """Check a schema3 application without importing its adapter."""
    from .project_adapter import load_project
    given = Path(path).expanduser().resolve()
    root = given.parent if given.is_file() else given
    result = ProjectCheck(str(root))
    try:
        project = load_project(root)
        result.manifest = project["manifest"]
        for role in ("manifest_path", "source", "adapter"):
            value = Path(project[role])
            result.source_hashes[str(value.relative_to(root))] = hashlib.sha256(value.read_bytes()).hexdigest()
    except (OSError, ValueError, TypeError) as error:
        result.diagnostics.append(Diagnostic("E_PROJECT", str(error), MANIFEST))
    return result
