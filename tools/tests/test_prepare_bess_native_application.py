"""Synthetic BESS file-set contracts; no proprietary fixtures or device I/O."""
import copy
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from tools import prepare_bess_native_application as app
from tools.tests.test_prepare_easy521_application import synthetic_interface, synthetic_object, envelope, record

PREAMBLE = b"Synthetic-BESS-project-no-vendor-data".ljust(app.variables.PREAMBLE_BYTES, b"\0")


def gvt():
    def string(value):
        raw = value.encode("ascii")
        return bytes([len(raw)]) + raw
    return (PREAMBLE + struct.pack("<III", 1, 32, 32)
            + string("g_Value") + string("0") + b"\1\1\0\0"
            + struct.pack("<I", 0x02100010) + string("test REAL")
            + b"\xff\xfe\xff\0" + bytes(8))


def bound_object():
    """Synthesize only ELF metadata for MAIN/SBR plus the fixed D operands."""
    d_numbers = (*range(100, 119), *range(200, 212))
    shnames = b"\0.shstrtab\0.strtab\0.symtab\0.text\0"
    strings = bytearray(b"\0")
    symbols = bytearray(16)
    for name, value, info, section in [("MAIN", 1, 0x12, 4), ("SBR_001", 3, 0x12, 4),
            *((f"D{d}", 0x400000 + d * 16, 0x18, 0) for d in d_numbers)]:
        offset = len(strings)
        strings.extend(name.encode() + b"\0")
        symbols.extend(struct.pack("<IIIBBH", offset, value, 0, info, 0, section))
    data, headers = bytearray(52), [bytes(40)]
    for i, (name, payload, kind) in enumerate(((".shstrtab", shnames, 3),
            (".strtab", strings, 3), (".symtab", symbols, 2), (".text", b"\x70\x47" * 2, 1)), 1):
        while len(data) % 4:
            data.append(0)
        offset = len(data)
        data.extend(payload)
        headers.append(struct.pack("<10I", shnames.index(name.encode()), kind,
                      6 if i == 4 else 0, 0, offset, len(payload), 2 if i == 3 else 0,
                      1 if i == 3 else 0, 4, 16 if i == 3 else 0))
    while len(data) % 4:
        data.append(0)
    offset = len(data)
    data.extend(b"".join(headers))
    data[:16] = b"\x7fELF\1\1\1" + bytes(9)
    struct.pack_into("<HHIIIIIHHHHHH", data, 16, 1, 40, 1, 0, 0, offset,
                     0x05000000, 52, 0, 0, 40, 5, 1)
    return bytes(data)


class CandidateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.config = self.root / "config"
        self.baseline = self.root / "baseline"
        self.config.mkdir()
        self.baseline.mkdir()
        self.files = synthetic_interface()
        self.files["变量表.gvt"] = gvt()
        self.files["VarNameAndAddr.csv"] = "g_Value\t0X2100010\ttest REAL\t32\n".encode("utf-16")
        self.files["功能块实例.fbi"] = b"synthetic instance evidence"
        symbol = bytearray(109)
        symbol[:4], symbol[74:79], symbol[85:93] = b"bmys", b"MAIN\0", b"SBR_001\0"
        self.files["Temp/symbol.sym"] = bytes(symbol)
        for name in app.PROJECT_FILES:
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.files[name])
        for name in app.CONFIG_ORDER:
            raw = envelope(("synthetic " + name).encode())
            (self.config / name).write_bytes(raw)
            (self.baseline / name).write_bytes(raw)
        for name in ("userprog.foid", "varsinfo.foid", "symbol.sym"):
            (self.baseline / name).write_bytes(self.files["Temp/" + name])
        self.source = self.root / "controller.st"
        self.source.write_text("(* Synthetic source association only; not compiled in this unit test. *)\n")
        self.objects = {}
        for role in ("main-object", "stuserprog", "stprog"):
            path = self.root / (role + ".o")
            path.write_bytes(synthetic_object() if role == "main-object" else bound_object())
            self.objects[role] = path
        self.adapter = self.root / "mailbox.c"
        self.adapter.write_text("/* Synthetic adapter association; no code execution. */\n")
        self.bindings_path = self.root / "bindings.json"
        d_numbers = (*range(100, 119), *range(200, 212))
        self.bindings = {"schema": "plcidf.bess-native-mailbox-bindings.v1", "ok": True,
            "adapter": {"path": str(self.adapter), "sha256": app.sha(self.adapter.read_bytes())},
            "symbol_bindings": [{"name": f"D{d}", "d_number": d, "st_value": 0x400000 + 16 * d,
                                 "st_info": 0x18, "section_index": 0} for d in d_numbers]}
        self.bindings_path.write_text(json.dumps(self.bindings))
        self.report_path = self.root / "build-report.json"
        self.report = {"schema": app.BUILD_SCHEMA, "ok": True, "source_compiled": True,
                       "source_sha256": app.sha(self.source.read_bytes()),
                       "inputs": [self.record(self.project / name, name) for name in app.PROJECT_FILES]
                                 + [self.record(self.adapter, "adapter-c"),
                                    self.record(self.bindings_path, "mailbox-bindings-report")],
                       "source_chain": [self.record(self.source, "controller-source"),
                                        self.record(self.adapter, "adapter-c")],
                       "outputs": [self.record(path, role) for role, path in self.objects.items()]}
        self.save()
        self.output = self.root / "candidate"
        scope = patch.object(app.variables, "PREAMBLE_SHA256", hashlib.sha256(PREAMBLE).hexdigest())
        scope.start()
        self.addCleanup(scope.stop)

    @staticmethod
    def record(path, role):
        raw = path.read_bytes()
        return {"role": role, "path": str(path), "size": len(raw), "sha256": app.sha(raw)}

    def save(self):
        self.report_path.write_text(json.dumps(self.report))

    def prepare(self, **extra):
        args = dict(project_dir=self.project, config_dir=self.config,
                    build_report=self.report_path, output_dir=self.output)
        args.update(extra)
        return app.prepare_application(**args)

    def refresh(self, path):
        for group in ("inputs", "source_chain", "outputs"):
            for item in self.report[group]:
                if Path(item["path"]) == path:
                    item.update(self.record(path, item["role"]))
        self.save()

    def test_checked_18_file_candidate_preserves_scope_and_source_chain(self):
        result = self.prepare()
        self.assertEqual(result["file_count"], 18)
        self.assertEqual([item["remote_name"] for item in result["files"]][:6],
                         ["project.hcpp", "userprog.foid", "stprog.o", "stuserprog.o", "symbol.sym", "varsinfo.foid"])
        self.assertEqual((self.output / "files/project.hcpp").read_bytes(), b"Empty")
        self.assertEqual(result["source_sha256"], app.sha(self.source.read_bytes()))
        self.assertEqual(result["build_sha256"], app.sha(self.report_path.read_bytes()))
        self.assertEqual(result["interface"]["instruction_index_source"], "existing-userprog-tag-0x40100")
        for key in ("downloadable", "runtime_abi_verified", "device_accepted", "device_executed",
                    "device_feature_selection_verified", "same_device_snapshot_authenticated"):
            self.assertFalse(result[key])
        self.assertIsNone(result["interface"]["task_period_ms"])
        self.assertEqual(json.loads((self.output / "application-candidate.json").read_text()), result)

    def test_compressed_device_wrappers_are_checked_then_inherited_verbatim(self):
        user = self.baseline / "userprog.foid"
        variable = self.baseline / "varsinfo.foid"
        user.write_bytes(app.live.compress_existing_userprog(user.read_bytes()))
        variable.write_bytes(app.live.compress_existing_varsinfo(variable.read_bytes()))
        result = self.prepare(config_dir=None, baseline_dir=self.baseline)
        self.assertEqual(result["interface"]["varsinfo_encoding"], "observed-compressed")
        for name in ("userprog.foid", "varsinfo.foid"):
            self.assertEqual((self.output / "files" / name).read_bytes(), (self.baseline / name).read_bytes())

    def test_uuid_instruction_allocation_and_symbol_drift_are_rejected(self):
        for name in ("userprog.foid", "varsinfo.foid", "symbol.sym"):
            path = self.baseline / name
            original = path.read_bytes()
            if name == "symbol.sym":
                bad = original.replace(b"MAIN", b"FAIL")
            elif name == "userprog.foid":
                bad = original.replace(b"instruction", b"Instruction")
            else:
                bad = original.replace(b"allocation", b"Allocation")
            path.write_bytes(bad)
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.prepare(config_dir=None, baseline_dir=self.baseline)
            self.assertFalse(self.output.exists())
            path.write_bytes(original)
        path = self.baseline / "varsinfo.foid"
        path.write_bytes(path.read_bytes().replace(b"01234567", b"11234567", 1))
        with self.assertRaisesRegex(ValueError, "UUID"):
            self.prepare(config_dir=None, baseline_dir=self.baseline)

    def test_report_cannot_adopt_changed_source_or_objects(self):
        for path in (self.source, self.objects["stprog"]):
            original = path.read_bytes()
            path.write_bytes(original + b"changed")
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "identity differs"):
                self.prepare()
            self.assertFalse(self.output.exists())
            path.write_bytes(original)

    def test_compilation_failure_and_mismatched_primary_source_are_rejected(self):
        original = copy.deepcopy(self.report)
        for key, value in (("ok", False), ("source_compiled", False), ("schema", "old-probe-schema"),
                           ("source_sha256", "0" * 64)):
            self.report = copy.deepcopy(original)
            self.report[key] = value
            self.save()
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.prepare()
        self.assertFalse(self.output.exists())

    def test_missing_duplicate_and_malformed_project_associations_fail(self):
        original = copy.deepcopy(self.report)
        for records in (original["inputs"][1:], original["inputs"] + original["inputs"][:1],
                        [{"path": 3}], {}):
            self.report = copy.deepcopy(original)
            self.report["inputs"] = records
            self.save()
            with self.subTest(records=records), self.assertRaises(ValueError):
                self.prepare()

    def test_csv_gvt_disagreement_is_not_masked_by_valid_report_hashes(self):
        path = self.project / "VarNameAndAddr.csv"
        path.write_bytes("g_Value\t0X2100990\ttest REAL\t32\n".encode("utf-16"))
        self.refresh(path)
        with self.assertRaisesRegex(ValueError, "CSV/GVT"):
            self.prepare()

    def test_foreign_architecture_and_missing_entry_rejected_after_hash_check(self):
        path = self.objects["stprog"]
        original = path.read_bytes()
        for raw in (original.replace(b"MAIN", b"FAIL"), original[:18] + b"\x03\0" + original[20:]):
            path.write_bytes(raw)
            self.refresh(path)
            with self.subTest(raw=raw[:24]), self.assertRaises(ValueError):
                self.prepare()
            self.assertFalse(self.output.exists())

    def test_missing_or_foreign_configuration_is_rejected(self):
        path = self.config / "syscfg.foid"
        original = path.read_bytes()
        path.unlink()
        with self.assertRaises(OSError):
            self.prepare()
        path.write_bytes(b"not a configuration envelope")
        with self.assertRaises(ValueError):
            self.prepare()
        path.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.prepare(baseline_dir=self.baseline)

    def test_symlink_fifo_existing_and_nested_outputs_are_refused(self):
        self.source.unlink()
        self.source.symlink_to(self.report_path)
        with self.assertRaises(ValueError):
            self.prepare()
        self.source.unlink()
        os.mkfifo(self.source)
        with self.assertRaises(ValueError):
            self.prepare()
        self.output.mkdir()
        (self.output / "keep").write_text("keep")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual((self.output / "keep").read_text(), "keep")
        with self.assertRaisesRegex(ValueError, "overlap"):
            self.prepare(output_dir=self.project / "candidate")

    def test_input_drift_after_output_preserves_partial_evidence(self):
        read = app.fixed._read
        changed = False
        def mutate(path, accounting):
            nonlocal changed
            if self.output.exists() and not changed:
                changed = True
                self.source.write_bytes(b"changed after publication began")
            return read(path, accounting)
        with patch.object(app.fixed, "_read", mutate), self.assertRaisesRegex(ValueError, "input drift"):
            self.prepare()
        self.assertTrue((self.output / "files/stprog.o").exists())
        self.assertFalse((self.output / "application-candidate.json").exists())

    def test_duplicate_json_keys_and_read_budget_are_rejected(self):
        self.report_path.write_text('{"schema":1,"schema":2}')
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            self.prepare()
        self.save()
        with patch.object(app.fixed, "MAX_TOTAL_BYTES", 32), self.assertRaises(ValueError):
            self.prepare()

    def test_explicit_observed_device_index_inheritance_preserves_bytes(self):
        path = self.project / "Temp/userprog.foid"
        original = app.live.records(path.read_bytes(), (0x100, 0x200, 0x201, 0x40000, 0x40100, 0x280))
        values = [0xffffffff] * 28
        values[16], values[19], values[24] = 0, 1, 2
        def wrapper(items):
            return path.read_bytes()[:64] + record(0x40000, original[3]["value"]) + record(0x40100,
                struct.pack("<28I", *items)) + record(0x280, original[-1]["value"])
        live_bytes = wrapper(values)
        values[25] = 3
        path.write_bytes(wrapper(values))
        (self.baseline / "userprog.foid").write_bytes(live_bytes)
        self.report.update(entry_names=["MAIN", "SBR_001"], uses_vendor_fb_index=False)
        self.refresh(path)
        with self.assertRaisesRegex(ValueError, "indices"):
            self.prepare(config_dir=None, baseline_dir=self.baseline)
        result = self.prepare(config_dir=None, baseline_dir=self.baseline, index_policy="inherit-device-index")
        self.assertEqual(result["interface"]["index_changed_byte_offsets"], [100, 101, 102, 103])
        self.assertFalse(result["interface"]["opaque_index_semantics_verified"])
        self.assertEqual((self.output / "files/userprog.foid").read_bytes(), live_bytes)

    def test_inheritance_needs_exact_observed_maps_and_main_declaration(self):
        with self.assertRaisesRegex(ValueError, "MAIN/SBR-only"):
            self.prepare(config_dir=None, baseline_dir=self.baseline, index_policy="inherit-device-index")
        self.report.update(entry_names=["MAIN", "SBR_001"], uses_vendor_fb_index=False)
        self.save()
        with self.assertRaisesRegex(ValueError, "recorded live/project"):
            self.prepare(config_dir=None, baseline_dir=self.baseline, index_policy="inherit-device-index")
        with self.assertRaisesRegex(ValueError, "requires an explicit application baseline"):
            self.prepare(index_policy="inherit-device-index")

    def test_mailbox_evidence_and_final_binding_cannot_diverge(self):
        self.bindings["symbol_bindings"][0]["st_value"] += 16
        self.bindings_path.write_text(json.dumps(self.bindings))
        self.refresh(self.bindings_path)
        with self.assertRaisesRegex(ValueError, "binding evidence"):
            self.prepare()
        self.bindings["symbol_bindings"][0]["st_value"] -= 16
        self.bindings_path.write_text(json.dumps(self.bindings))
        self.refresh(self.bindings_path)
        path = self.objects["stprog"]
        raw = bytearray(path.read_bytes())
        d100 = app.mailbox.symbols(raw)["D100"]
        struct.pack_into("<I", raw, d100["symbol_file_offset"] + 4, d100["value"] + 16)
        path.write_bytes(raw)
        self.refresh(path)
        with self.assertRaisesRegex(ValueError, "linked ARM mailbox D binding"):
            self.prepare()


if __name__ == "__main__":
    unittest.main()
