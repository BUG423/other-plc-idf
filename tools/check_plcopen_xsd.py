#!/usr/bin/env python3
"""Offline TC6 2.01 XSD regression check, independent of the PLC-IDF runtime.

Pass an original local PLCopen XSD and, optionally, UTF-8 XML files. Default
checks cover the Boolean, extended, typed and control-flow emitters, including
POUs, references, jumps and illustrative external signatures. The checker calls
xmllint with networking disabled. No SDK installation, device or PLC execution
is involved. See docs/usage/PLCOPEN_XSD.md for the pinned schema source.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCHEMA = ROOT / ".plcidf/TC6_XML_V201.xsd"
SCHEMA_SHA256 = "591b92ba65018a77c32ab9e606abf27bd810cb1f7761d972a85689531c51e20f"


def _examples():
    sys.path.insert(0, str(ROOT / "src"))
    from plc_idf.ladder import export_ladder
    from plc_idf.plcopen_ld import export_flow

    base = ROOT / "examples/open_linux"
    boolean = (base / "boolean_ladder/main.st").read_text(encoding="utf-8")
    motor = (base / "motor/main.st").read_text(encoding="utf-8")
    storage = """PROGRAM Batch
        VAR_INPUT First, Second, Clear : BOOL; END_VAR
        VAR_OUTPUT Latched : BOOL; END_VAR
        IF First XOR Second THEN Latched := TRUE; END_IF;
        IF Clear THEN Latched := FALSE; END_IF;
        END_PROGRAM"""
    numeric = """PROGRAM Level
        VAR_INPUT Measured : INT; END_VAR
        VAR_OUTPUT Limited : INT; High : BOOL; END_VAR
        Limited := LIMIT(0, Measured + 1, 50);
        High := Limited >= 25;
        END_PROGRAM"""
    for label, source, options in (
        ("boolean", boolean, {}), ("extended", storage, {"extended": True}),
        ("typed-blocks", motor, {"typed": True}), ("typed-numbers", numeric, {"typed": True}),
    ):
        yield label, export_ladder(source, **options)["xml"].encode("utf-8")
    structured = (base / "structured/main.st").read_text(encoding="utf-8")
    yield "structured-flow", export_flow(structured)["xml"].encode("utf-8")
    helpers = """FUNCTION Twice : INT
        VAR_INPUT Amount : INT; END_VAR
        Twice := Amount * 2;
        END_FUNCTION
        FUNCTION_BLOCK Worker
        VAR_INPUT Amount : INT; END_VAR
        VAR_OUTPUT Total : INT; END_VAR
        Total := Twice(Amount);
        END_FUNCTION_BLOCK
        PROGRAM MAIN
        VAR_INPUT Amount : INT; END_VAR
        VAR_OUTPUT Total : INT; END_VAR
        VAR First : Worker; END_VAR
        First(Amount := Amount, Total => Total);
        END_PROGRAM"""
    yield "multi-pou", export_flow(helpers)["xml"].encode("utf-8")
    yield from _advanced_examples()


def _advanced_examples():
    """Exercise TC6 call and control-flow shapes using only synthetic input."""
    from plc_idf.edit_calls import insert_call
    from plc_idf.edit_units import analyze_unit
    from plc_idf.plcopen_ld import export_flow
    from plc_idf.plcopen_tail import portable_recursion
    from plc_idf.plcopen_vendor import SCHEMA, parse_vendor, vendor_scope

    # Offline examples for a 20 ms task. Counts are small unitless integers
    # (0..8). All values start at zero or FALSE without retention or I/O.
    recursion = """FUNCTION IsEven : BOOL
        VAR_INPUT N : INT; END_VAR
        IF N <= 0 THEN IsEven := TRUE; ELSE IsEven := IsOdd(N - 1); END_IF;
        END_FUNCTION
        FUNCTION IsOdd : BOOL
        VAR_INPUT N : INT; END_VAR
        IF N <= 0 THEN IsOdd := FALSE; ELSE IsOdd := IsEven(N - 1); END_IF;
        END_FUNCTION
        PROGRAM MAIN
        VAR_INPUT Count : INT; END_VAR
        VAR_OUTPUT Even : BOOL; END_VAR
        Even := IsEven(Count);
        END_PROGRAM"""
    references = """FUNCTION_BLOCK Advance
        VAR_INPUT StepN : INT; END_VAR
        VAR_IN_OUT Value : INT; END_VAR
        Value := Value + StepN;
        END_FUNCTION_BLOCK
        PROGRAM MAIN
        VAR_INPUT Count : INT; END_VAR
        VAR_OUTPUT ResultN : INT; END_VAR
        VAR Worker : Advance; END_VAR
        ResultN := Count;
        Worker(StepN := 1, Value := ResultN);
        END_PROGRAM"""
    jumps = """PROGRAM MAIN
        VAR_INPUT Skip, Fast : BOOL; END_VAR
        VAR_OUTPUT ResultN : INT; END_VAR
        ResultN := 0;
        IF Skip THEN JMP Finish; END_IF;
        IF Fast THEN JMP Quick; END_IF;
        Again:
        ResultN := ResultN + 1;
        IF ResultN >= 5 THEN JMP Finish; END_IF;
        Quick:
        ResultN := ResultN + 1;
        JMP Again;
        Finish:
        END_PROGRAM"""
    for label, source in (("recursive-functions", recursion), ("var-in-out", references),
                          ("cross-jumps", jumps)):
        yield label, export_flow(source)["xml"].encode("utf-8")

    recurrence = """FUNCTION Product : DINT
        VAR_INPUT N : DINT; END_VAR
        IF N <= 1 THEN Product := 1; ELSE Product := N * Product(N - 1); END_IF;
        END_FUNCTION
        PROGRAM MAIN
        VAR_INPUT Count : DINT; END_VAR
        VAR_OUTPUT Total : DINT; END_VAR
        Total := Product(Count);
        END_PROGRAM"""
    yield "recurrence", export_flow(recurrence)["xml"].encode("utf-8")
    yield "recurrence-loops", export_flow(portable_recursion(recurrence))["xml"].encode("utf-8")
    inserted = insert_call(references, {
        "source_sha256": analyze_unit(references)["source_sha256"], "network": 1,
        "name": "WORKER", "inputs": {"STEPN": "2", "VALUE": "ResultN"},
    })
    yield "inserted-call", export_flow(inserted)["xml"].encode("utf-8")

    # No vendor library is read. Only type/instance names and connections
    # enter the XML. End the scope before yielding to the schema checker.
    catalog = {"schema": SCHEMA, "instructions": [
        {"name": "Demo.Scale", "kind": "function", "inputs": {"X": "INT"}, "result": "INT"},
        {"name": "Demo.Gate", "kind": "functionBlock",
         "inputs": {"Start": "BOOL"}, "outputs": {"Done": "BOOL"}},
        {"name": "Demo.Record", "kind": "procedure", "inputs": {"Count": "INT"},
         "inouts": {"Count": "INT"}},
    ]}
    external = """PROGRAM MAIN
        VAR_INPUT SampleN : INT; Run : BOOL; END_VAR
        VAR_OUTPUT ResultN : INT; Ready : BOOL; END_VAR
        VAR Worker : Demo.Gate; END_VAR
        ResultN := Demo.Scale(SampleN);
        Worker(Start := Run, Done => Ready);
        IF Ready THEN Demo.Record(Count := ResultN); END_IF;
        END_PROGRAM"""
    with vendor_scope(parse_vendor(json.dumps(catalog))):
        xml = export_flow(external)["xml"]
    yield "vendor-prototypes", xml.encode("utf-8")


def _validate(tool, schema, label, data):
    if (not 0 < len(data) <= 8 * 1024 * 1024 or b"\0" in data
            or re.search(br"<!\s*(DOCTYPE|ENTITY)", data, re.I)):
        raise ValueError(f"{label}: invalid size, NUL or DTD")
    data.decode("utf-8-sig")
    result = subprocess.run([tool, "--nonet", "--noout", "--schema", str(schema), "-"],
                            input=data, capture_output=True, timeout=30)
    if result.returncode:
        raise ValueError(f"{label}: {result.stderr[:2000].decode('utf-8', 'replace')}")


def main(argv=None) -> int:
    """Validate file arguments, or SDK examples when none are supplied.

    Prints one JSON summary on success. A missing tool, unexpected schema,
    timeout or invalid document terminates with a nonzero CLI status.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("xml", type=Path, nargs="*")
    args = parser.parse_args(argv)
    try:
        tool = shutil.which("xmllint")
        if not tool:
            raise ValueError("xmllint is required for the optional XSD check")
        schema = args.schema.resolve(strict=True)
        if hashlib.sha256(schema.read_bytes()).hexdigest() != SCHEMA_SHA256:
            raise ValueError("use the unmodified TC6 2.01 XSD described in docs/usage/PLCOPEN_XSD.md")
        checked = []
        sources = ((str(p), p.read_bytes()) for p in args.xml) if args.xml else _examples()
        for label, data in sources:
            _validate(tool, schema, label, data)
            checked.append(label)
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        parser.error(str(error))
    print(json.dumps({"ok": True, "schema_sha256": SCHEMA_SHA256, "checked": checked,
                      "vendor_import_verified": False, "device_access": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
