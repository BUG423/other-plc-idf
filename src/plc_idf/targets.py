"""Versioned target capabilities, separate from device instances and transports.

Static capabilities describe code paths, never the state of a connected PLC.
Device-specific compilers and transports belong to application adapters.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TargetProfile:
    id: str
    name: str
    dialect: str
    compiler_backend: str
    runtime_backend: str
    host_platform: str
    transport_kinds: tuple[str, ...]
    operations: tuple[str, ...]
    limitations: tuple[str, ...]

    def require(self, operation: str) -> None:
        if operation not in self.operations:
            raise ValueError(f"target {self.id!r} does not support {operation!r}")

    def as_dict(self) -> dict:
        return {
            "schema": "plcidf.target-profile.v2", "id": self.id, "name": self.name,
            "compile_target": {"dialect": self.dialect,
                               "compiler_backend": self.compiler_backend},
            "runtime_backend": self.runtime_backend, "host_platform": self.host_platform,
            "transport_kinds": list(self.transport_kinds),
            "operations": list(self.operations), "limitations": list(self.limitations),
            "capability_evidence": "implementation-description; verify each operation",
            "device_instance": None, "hardware_checked": False,
        }


_PROFILES = {
    "open-linux": TargetProfile(
        "open-linux", "Local Linux or macOS / MatIEC scan runtime", "MatIEC IEC ST subset",
        # "matiec-gcc" is a versioned compile-target id, not a compiler pin:
        # the concrete compiler (gcc on Linux, Apple clang on macOS) is recorded
        # in each build manifest so existing project manifests keep validating.
        "matiec-gcc", "plcidf-local-scan", "Linux or macOS", ("local-filesystem",),
        ("new", "check", "build", "clean", "flash", "run", "stop", "monitor", "watch", "edit", "doctor",
         "verify", "dev", "deploy"),
        ("Local runtime only; no physical I/O provider or remote device deployment",
         "Functional scan execution does not validate hard real-time deadlines",
         "Local executables (ELF on Linux, Mach-O on macOS) are not device firmware",
         "A bundle is bound to the host OS and architecture that built it")),
    "project-adapter": TargetProfile(
        "project-adapter", "Application-owned target component", "Project-defined ST",
        "project-adapter", "project-adapter", "Adapter-defined", ("adapter-defined",),
        ("check", "build", "flash", "run", "stop", "monitor", "doctor"),
        ("Target compiler, download and monitor implementation belong to the application",
         "Declared capabilities are not device verification")),
}


def get_profile(name: str) -> TargetProfile:
    try:
        return _PROFILES[name]
    except (KeyError, TypeError):
        raise ValueError(f"unknown target profile: {name!r}") from None


def list_profiles() -> list[dict]:
    return [profile.as_dict() for profile in _PROFILES.values()]


def project_capabilities(manifest: dict) -> dict:
    """Describe a checked project manifest without loading code or probing I/O.

    Return the target ID, declared operations and prerequisites for the default
    deployment plan. A scaffold exposes inert routes. No declaration proves
    that a compiler, device, transport or current sample is available.
    """
    local = manifest["schema_version"] == 2
    target = manifest["profile_id"] if local else manifest["target"]["id"]
    operations = list(get_profile(target).operations if local else manifest["target"]["operations"])
    steps = ["build", "flash", "run"]
    missing = [op for op in steps if op not in operations]
    return {"name": manifest["name"], "target": target,
            "profile": "open-linux" if local else "project-adapter",
            "scaffold": not local and manifest["target"].get("scaffold") is True,
            "operations": operations, "deploy_steps": steps, "missing_steps": missing,
            "can_preview_deploy": not missing, "monitor_declared": "monitor" in operations,
            "default_dev_mode": "live" if local else "offline", "hardware_checked": False}


@dataclass(frozen=True)
class BuildRequestV2:
    """Target-neutral build inputs; no attached device or Windows path required."""

    source: Path
    build_dir: Path
    profile_id: str

    def validate(self) -> TargetProfile:
        profile = get_profile(self.profile_id)
        profile.require("build")
        if not self.source.is_file():
            raise FileNotFoundError(self.source)
        if self.source.is_relative_to(self.build_dir):
            raise ValueError("build output directory must not contain its source input")
        return profile


def local_runtime_locator(state_dir: str | Path) -> dict:
    """Declare a transport location, without fabricating observed device identity."""
    return {
        "schema": "plcidf.device-locator.v2", "profile_id": "open-linux",
        "transport": {"kind": "local-filesystem",
                      "state_dir": str(Path(state_dir).expanduser().resolve())},
        "instance_id": None, "identity_verification": "not-observed",
    }
