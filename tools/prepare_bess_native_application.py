#!/usr/bin/env python3
"""Assemble a source-associated BESS Easy521 file-set candidate, offline.

Inputs are one existing project allocation, a successful native BESS build
report and either an explicit same-device baseline directory or an explicit
configuration directory. Output is a new private directory containing the
observed 18-file transfer set and immutable input snapshots. This is a new
profile; it neither relaxes nor impersonates the older fixed-probe packager.

The observed raw/compressed FOID formats are from firmware reports 28/30;
payload/UUID comparisons establish local consistency only. Opaque headers and
symbol metadata are inherited verbatim. Runtime ABI, feature selection, task
timing, device identity and acceptance remain unverified. No subprocess,
Windows program, network or device access, write retry or deployment exists.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

try:
    from tools import prepare_easy521_application as fixed
    from tools import inspect_easy521_live_application as live
    from tools import inspect_vendor_variables as variables
    from tools import bess_native_mailbox as mailbox
except ImportError:
    import prepare_easy521_application as fixed
    import inspect_easy521_live_application as live
    import inspect_vendor_variables as variables
    import bess_native_mailbox as mailbox

SCHEMA = "plcidf.bess.native-application-candidate.v1"
BUILD_SCHEMA = "plcidf.bess.native-build.v1"
PROJECT_FILES = ("变量表.gvt", "VarNameAndAddr.csv", "VarsInfo.vi", "Output.prg",
                 "Output.sdt", "Config.sdt", "Temp/userprog.foid",
                 "Temp/varsinfo.foid", "Temp/symbol.sym", "功能块实例.fbi")
MAX_RECORDS = 128
CONFIG_ORDER = fixed.CONFIG_ORDER
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def sha(data: bytes) -> str:
    """Return raw-byte SHA-256; no I/O or mutation."""
    return hashlib.sha256(data).hexdigest()


def _json(raw: bytes) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key: " + key)
            result[key] = value
        return result
    result = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=pairs)
    if not isinstance(result, dict):
        raise ValueError("build report must be a JSON object")
    return result


def inspect_interface(project: dict[str, bytes], application: dict[str, bytes],
                      *, index_policy: str = "exact") -> dict:
    """Check raw/compressed wrapper, allocation and ordinary-variable agreement.

    ``project`` supplies PROJECT_FILES bytes and ``application`` supplies
    userprog.foid/varsinfo.foid/symbol.sym bytes. Returns hashes/relationships,
    never vendor payloads or an invented task period. Rejects mismatched UUIDs,
    instructions, allocation, globals or entry names with ValueError. Explicit
    inherit-device-index permits only the recorded three-entry live map versus
    the project map's extra index25=3; it preserves live bytes and does not infer
    the indices' runtime meaning. No I/O.
    """
    gvt = variables.parse_gvt(project["变量表.gvt"])
    exported = variables.parse_address_csv(project["VarNameAndAddr.csv"])
    for item in gvt["records"]:
        other = exported.get(item["name"].casefold())
        if (other is None or other["address"] != item["address"]
                or other["width_bits"] != item["width_bits"]):
            raise ValueError("project CSV/GVT disagree: " + item["name"])

    def user(raw):
        fixed.inspect_foid(raw)
        try:
            records = live.records(raw, (0x100, 0x200, 0x201, 0x40000, 0x40100, 0x280))
        except ValueError:
            parsed = live.normalize_userprog(raw)
            return parsed["uuid"], parsed["sections"], "observed-compressed"
        return records[-1]["value"], [records[3]["value"], records[4]["value"]], "observed-raw"

    def allocation(raw):
        try:
            records = live.records(raw, (0x28000, 0x100, 0x200, 0x201,
                                         0x30000, 0x3000f, 0x30020))
        except ValueError:
            parsed = live.normalize_varsinfo(raw)
            return parsed["uuid"], parsed["raw"], "observed-compressed"
        fixed.inspect_foid(raw[records[1]["offset"]:])
        return records[0]["value"], records[4]["value"], "observed-raw"

    puuid, psections, _ = user(project["Temp/userprog.foid"])
    vuuid, payload, _ = allocation(project["Temp/varsinfo.foid"])
    uuid, sections, user_encoding = user(application["userprog.foid"])
    allocation_uuid, actual_allocation, variable_encoding = allocation(application["varsinfo.foid"])
    if (not re.fullmatch(rb"\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
                         rb"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}", uuid)
            or len({uuid, puuid, vuuid, allocation_uuid}) != 1):
        raise ValueError("project/application UUIDs differ or have an unsupported form")
    if (payload != project["VarsInfo.vi"] or actual_allocation != payload):
        raise ValueError("application/project allocation payload differs")
    if psections[0] != project["Output.prg"] or sections[0] != psections[0]:
        raise ValueError("application/project instructions differ")
    index = sections[1]
    if not index or len(index) % 4 or len(index) > 4096 * 4:
        raise ValueError("unsupported instruction-index payload")
    if index_policy not in {"exact", "inherit-device-index"}:
        raise ValueError("unsupported instruction-index policy")
    if index_policy == "exact":
        if index != psections[1]:
            raise ValueError("application/project entry indices differ")
    else:
        expected = [0xffffffff] * 28
        expected[16], expected[19], expected[24] = 0, 1, 2
        project_expected = list(expected)
        project_expected[25] = 3
        if (index != struct.pack("<28I", *expected)
                or psections[1] != struct.pack("<28I", *project_expected)):
            raise ValueError("inherit-device-index accepts only the recorded live/project index difference")
    symbol_segments = []
    for raw in (project["Temp/symbol.sym"], application["symbol.sym"]):
        # Stage2's existing DEV cache is one109-byte name table; the fresh
        # device snapshot contains two tables of that layout. Only the name
        # positions/lengths are interpreted; opaque metadata stays untouched.
        if len(raw) not in (109, 218):
            raise ValueError("unsupported MAIN/SBR_001 symbol table length")
        for offset in range(0, len(raw), 109):
            segment = raw[offset:offset + 109]
            if (segment[:4] != b"bmys" or segment[74:79] != b"MAIN\0"
                    or segment[85:93] != b"SBR_001\0"
                    or segment.count(b"bmys") != 1 or segment.count(b"MAIN\0") != 1
                    or segment.count(b"SBR_001\0") != 1):
                raise ValueError("unsupported MAIN/SBR_001 symbol interface")
        symbol_segments.append(len(raw) // 109)
    return {"project_uuid": uuid.decode("ascii"), "ordinary_globals": gvt["count"],
            "csv_gvt_addresses_and_widths_equal": True,
            "instruction_payload_equal": True, "allocation_payload_equal": True,
            "instruction_index_count": len(index) // 4,
            "index_policy": index_policy,
            "project_instruction_index_sha256": sha(psections[1]),
            "index_changed_byte_offsets": [i for i, (a, b) in enumerate(zip(psections[1], index)) if a != b],
            "opaque_index_semantics_verified": False,
            "instruction_index_source": "existing-userprog-tag-0x40100",
            "instruction_index_sha256": sha(index),
            "userprog_encoding": user_encoding, "varsinfo_encoding": variable_encoding,
            "task_period_ms": None, "retention_semantics": "unknown",
            "symbol_table_segments": {"project": symbol_segments[0], "application": symbol_segments[1]},
            "symbol_metadata_policy": "inherit-exact-bytes-device-enforcement-unverified"}


def prepare_application(*, project_dir, build_report, output_dir,
                        baseline_dir=None, config_dir=None, index_policy="exact") -> dict:
    """Create a new 18-file candidate with exact build/input associations.

    Paths select an existing project, successful BUILD_SCHEMA JSON, and absent
    output directory whose parent exists. ``baseline_dir`` is a flat application
    snapshot; alternatively ``config_dir`` explicitly supplies the 12 FOIDs and
    wrappers come from project/Temp. Exactly one is required. No same-device or
    same-build claim is inferred merely from selecting a directory.

    Raises ValueError/OSError on malformed, drifting, foreign, special-file or
    inconsistent inputs. Outputs use exclusive creation. A failure after output
    creation preserves partial evidence without a success manifest or retry.
    Returns candidate metadata, always with downloadable/runtime flags false.
    """
    if (baseline_dir is None) == (config_dir is None):
        raise ValueError("select exactly one explicit baseline_dir or config_dir")
    if index_policy not in {"exact", "inherit-device-index"}:
        raise ValueError("unsupported instruction-index policy")
    if index_policy != "exact" and baseline_dir is None:
        raise ValueError("inherit-device-index requires an explicit application baseline")
    project_root = Path(project_dir).absolute()
    configuration = Path(baseline_dir if baseline_dir is not None else config_dir).absolute()
    output = Path(output_dir).absolute()
    report_path = Path(build_report).absolute()
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError("output directory must be absent with an existing parent")
    if any(output.resolve().is_relative_to(p.resolve()) for p in (project_root, configuration)):
        raise ValueError("output must not overlap project/configuration inputs")
    accounting = {"read": 0}
    snapshots: dict[Path, bytes] = {}

    def read(path):
        path = Path(path).absolute()
        if path not in snapshots:
            if output.resolve() == path.resolve() or path.resolve().is_relative_to(output.resolve()):
                raise ValueError("output must not overlap any input")
            snapshots[path] = fixed._read(path, accounting)
        return snapshots[path]

    report_raw = read(report_path)
    report = _json(report_raw)
    if (report.get("schema") != BUILD_SCHEMA or report.get("ok") is not True
            or report.get("source_compiled") is not True):
        raise ValueError("requires a successful native BESS source-compilation report")
    if index_policy != "exact" and (report.get("entry_names") != ["MAIN", "SBR_001"]
                                     or report.get("uses_vendor_fb_index") is not False):
        raise ValueError("inherited indices require an explicit MAIN/SBR-only build declaration")

    def associated(items, label):
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_RECORDS:
            raise ValueError(label + " must be a bounded nonempty record list")
        result = {}
        for item in items:
            if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                    or not isinstance(item.get("sha256"), str) or not _DIGEST.fullmatch(item["sha256"])
                    or not isinstance(item.get("role"), str) or not item["role"]):
                raise ValueError("malformed " + label + " association")
            path = Path(item["path"]).absolute()
            if path in result:
                raise ValueError("duplicate path in " + label)
            size = item.get("size", item.get("bytes"))
            if (type(size) is not int or size < 0 or
                    ("size" in item and "bytes" in item and item["size"] != item["bytes"])):
                raise ValueError("invalid byte count in " + label)
            raw = read(path)
            if len(raw) != size or sha(raw) != item["sha256"]:
                raise ValueError(label + " file identity differs: " + str(path))
            result[path] = item
        return result

    inputs = associated(report.get("inputs"), "build inputs")
    sources = associated(report.get("source_chain"), "source chain")
    outputs = associated(report.get("outputs"), "build outputs")
    by_role = {item["role"]: path for path, item in outputs.items()}
    if len(by_role) != len(outputs) or set(by_role) != {"main-object", "stuserprog", "stprog"}:
        raise ValueError("build outputs must identify main-object, stuserprog and stprog exactly once")
    primary_source = report.get("source_sha256")
    if (not isinstance(primary_source, str) or not _DIGEST.fullmatch(primary_source)
            or primary_source not in {entry["sha256"] for entry in sources.values()}):
        raise ValueError("primary source SHA-256 is absent from the checked source chain")
    project = {}
    for name in PROJECT_FILES:
        path = project_root / name
        project[name] = read(path)
        if path not in inputs:
            raise ValueError("build report lacks matching project association: " + name)
    wrappers = {}
    for name in ("userprog.foid", "varsinfo.foid", "symbol.sym"):
        path = configuration / name if baseline_dir is not None else project_root / "Temp" / name
        wrappers[name] = read(path)
    interface = inspect_interface(project, wrappers, index_policy=index_policy)
    config = {name: read(configuration / name) for name in CONFIG_ORDER}
    config_inspections = {name: fixed.inspect_foid(raw) for name, raw in config.items()}
    for role, path in by_role.items():
        elf = fixed.parse_elf(read(path))
        if not all((elf["class_bits"] == 32, elf["endianness"] == "little",
                    elf["machine_id"] == 40, elf["type_id"] == 1,
                    elf["arm_eabi_version"] == 5)):
            raise ValueError("new outputs must be ELF32 little-endian ARM EABI5 relocatable objects")
        required = {"MAIN"} if role == "main-object" else {"MAIN", "SBR_001"}
        if not required.issubset(elf["defined_global_weak"]["names"]):
            raise ValueError("new ARM object lacks required entry names: " + role)

    binding_inputs = [path for path, item in inputs.items() if item["role"] == "mailbox-bindings-report"]
    if len(binding_inputs) != 1:
        raise ValueError("build must associate exactly one mailbox-bindings-report")
    binding_path = binding_inputs[0]
    binding_report = _json(read(binding_path))
    if (binding_report.get("schema") != "plcidf.bess-native-mailbox-bindings.v1"
            or binding_report.get("ok") is not True):
        raise ValueError("unsupported mailbox binding evidence report")
    bindings = binding_report.get("symbol_bindings")
    selected_d = (*range(100, 119), *range(200, 212))
    if not isinstance(bindings, list) or len(bindings) != len(selected_d):
        raise ValueError("mailbox must specify exactly the 31 experimental D bindings")
    adapter = binding_report.get("adapter")
    source_hashes = {item["sha256"] for item in sources.values()}
    if (not isinstance(adapter, dict) or not isinstance(adapter.get("path"), str)
            or Path(adapter["path"]).absolute() not in inputs
            or adapter.get("sha256") != inputs[Path(adapter["path"]).absolute()]["sha256"]
            or adapter["sha256"] not in source_hashes):
        raise ValueError("mailbox adapter is not associated with the checked compiled source chain")
    for role in ("stuserprog", "stprog"):
        symbols = mailbox.symbols(read(by_role[role]))
        for binding, d in zip(bindings, selected_d):
            wanted = {"name": f"D{d}", "d_number": d, "st_value": 0x00400000 + 16 * d,
                      "st_info": 0x18, "section_index": 0}
            if not isinstance(binding, dict) or any(binding.get(k) != v for k, v in wanted.items()):
                raise ValueError("mailbox binding evidence differs from the experimental D contract")
            actual = symbols.get(wanted["name"], {})
            if (actual.get("value"), actual.get("info"), actual.get("section_index")) != (
                    wanted["st_value"], wanted["st_info"], wanted["section_index"]):
                raise ValueError("linked ARM mailbox D binding differs: " + role + "/" + wanted["name"])

    output.mkdir()
    inputs_dir, files_dir = output / "inputs", output / "files"
    inputs_dir.mkdir()
    files_dir.mkdir()
    origins = []
    for index, (path, raw) in enumerate(snapshots.items()):
        dest = inputs_dir / (f"{index:03d}-" + path.name)
        with dest.open("xb") as stream:
            stream.write(raw)
        dest.chmod(0o444)
        origins.append({"source_path": str(path), "snapshot_path": str(dest),
                        "size": len(raw), "sha256": sha(raw)})
    payloads = [("project.hcpp", b"Empty", "vendor-supported-no-source-marker"),
                ("userprog.foid", wrappers["userprog.foid"], "unchanged-interface"),
                ("stprog.o", read(by_role["stprog"]), "new-native-linked-object"),
                ("stuserprog.o", read(by_role["stuserprog"]), "new-native-linked-object"),
                ("symbol.sym", wrappers["symbol.sym"], "unchanged-symbol-metadata"),
                ("varsinfo.foid", wrappers["varsinfo.foid"], "unchanged-allocation")]
    payloads.extend((name, config[name], "explicit-inherited-configuration") for name in CONFIG_ORDER)
    files = []
    for index, (name, raw, origin) in enumerate(payloads):
        path = files_dir / name
        with path.open("xb") as stream:
            stream.write(raw)
        path.chmod(0o444)
        files.append({"index": index, "remote_name": name, "path": str(path),
                      "size": len(raw), "sha256": sha(raw), "origin": origin})
    # Re-read originals and all created byte artifacts before publishing success.
    for path, raw in snapshots.items():
        if fixed._read(path, accounting) != raw:
            raise ValueError("input drift after candidate creation")
    for item in [*origins, *files]:
        path = Path(item.get("snapshot_path", item.get("path")))
        if sha(fixed._read(path, accounting)) != item["sha256"]:
            raise ValueError("candidate/snapshot drift after creation")
    source_identity = sorted(({"role": item["role"], "sha256": item["sha256"],
                               "size": len(snapshots[path])} for path, item in sources.items()),
                             key=lambda item: (item["role"], item["sha256"]))
    result = {"schema": SCHEMA, "ok": True, "status": "candidate-prepared",
              "created_at_utc": datetime.now(timezone.utc).isoformat(),
              "profile": "bess-native-existing-allocation-v1",
              "candidate_file_set_complete": True, "file_count": len(files),
              "files": files, "inputs": origins, "interface": interface,
              "source_sha256": primary_source, "build_sha256": sha(report_raw),
              "source_tree_sha256": sha(json.dumps(source_identity, sort_keys=True, separators=(",", ":")).encode()),
              "native_build_report": str(report_path),
              "native_build_association_checked": True,
              "native_mailbox_binding": {"report_path": str(binding_path),
                  "report_sha256": sha(read(binding_path)), "symbol_count": len(selected_d),
                  "adapter_sha256": adapter["sha256"], "final_object_symbols_checked": True,
                  "physical_D_aliasing_verified": False},
              "source_compilation_independently_verified": False,
              "configuration_inspections": config_inspections,
              "configuration_source": str(configuration),
              "configuration_source_kind": "explicit-application-snapshot" if baseline_dir is not None else "explicit-config-directory",
              "same_device_snapshot_authenticated": False,
              "source_recovery_archive": "vendor-Empty-marker",
              "device_identity": None, "deployment_id": None,
              "downloadable": False, "runtime_abi_verified": False,
              "device_feature_selection_verified": False,
              "device_accepted": False, "device_executed": False,
              "limitations": [
                  "File closure and report hashes are checked, not compiler or device authentication.",
                  "The userprog entry/allocation payloads are reused; task period and retention semantics remain unknown.",
                  "Opaque FOID and source/symbol metadata are inherited verbatim; target enforcement is unverified.",
                  "New MAIN ABI, persistent-state storage, runtime helpers and I/O binding require separate target evidence.",
                  "Selecting a directory does not establish one capture session, device identity or feature compatibility."],
              "tool_sha256": sha(Path(__file__).read_bytes())}
    with (output / "application-candidate.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    (output / "application-candidate.json").chmod(0o444)
    return result


def main(argv=None) -> int:
    """Parse local paths and print metadata; return 0 on preparation, 2 on error."""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project-dir", "build-report", "output-dir"):
        parser.add_argument("--" + name, required=True, type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--baseline-dir", type=Path)
    group.add_argument("--config-dir", type=Path)
    parser.add_argument("--index-policy", choices=("exact", "inherit-device-index"), default="exact")
    try:
        result = prepare_application(**vars(parser.parse_args(argv)))
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("BESS candidate preparation failed: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
