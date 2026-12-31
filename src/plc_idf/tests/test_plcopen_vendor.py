"""Offline declarations, draft edits and TC6 external-block round trips.

All names and signatures below are invented test data. The optional
MatIEC check uses a public stand-in with an explicitly specified result.
Neither the library catalog nor XML import ever executes vendor code.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import shutil
from threading import Barrier
from xml.etree import ElementTree as ET

import pytest

from plc_idf.edit_units import analyze_unit, apply_unit_edit
from plc_idf.ladder import NS
from plc_idf.ladder_import import parse_ld
from plc_idf.plcopen_ld import export_plcopen
from plc_idf.plcopen_pous import signature
from plc_idf.plcopen_vendor import (MAX_BYTES, SCHEMA, catalog_hash, load_vendor, parse_vendor,
                                    vendor_scope, vendor_signature, vendor_signatures)

Q = f"{{{NS}}}"
SCALE = {"name": "Demo.Scale", "kind": "function", "inputs": {"Gain": "INT", "X": "INT"},
         "result": "INT", "aliases": ["ScaleLocal"], "input_order": ["X", "Gain"]}
LATCH = {"name": "Demo.Latch", "kind": "functionBlock",
         "inputs": {"SetBit": "BOOL"}, "outputs": {"Done": "BOOL"}}
SEND = {"name": "Demo.Send", "kind": "procedure",
        "inputs": {"Start": "BOOL", "Count": "INT"}, "inouts": {"Count": "INT"},
        "outputs": {"Ack": "BOOL"}}
TICK = {"name": "Demo.Tick", "kind": "function", "result": "INT",
        "inputs": {"Count": "INT"}, "inouts": {"Count": "INT"}}
COPY = {"name": "Demo.Copy", "kind": "procedure",
        "inputs": {"Count": "INT"}, "inouts": {"Count": "INT"},
        "outputs": {"First": "INT", "Second": "INT"}}
SOURCE = """(* 20 ms memory-only test. No physical association or RETAIN.
Unitless input count X and output Y default to 0, flags to FALSE. *)
PROGRAM MAIN
VAR_INPUT X : INT; Run : BOOL; END_VAR
VAR_OUTPUT Y : INT; Ready : BOOL; Confirmed : BOOL; END_VAR
VAR Gate : Demo.Latch; END_VAR
Y := Demo.Scale(X, 2);
Gate(SetBit := Run, Done => Ready);
IF Ready THEN
    Demo.Send(Start := Run, Count := Y, Ack => Confirmed);
END_IF;
END_PROGRAM"""


def _json(*entries):
    return json.dumps({"schema": SCHEMA, "instructions": list(entries)})


def _catalog(*entries):
    return parse_vendor(_json(*entries))


def test_local_catalog_order_aliases_and_fingerprint(tmp_path):
    path = tmp_path / "plcopen-vendor.json"
    path.write_text(_json(SCALE, LATCH, SEND), encoding="utf-8-sig")
    catalog = load_vendor(path)
    assert list(catalog) == ["DEMO.SCALE", "SCALELOCAL", "DEMO.LATCH", "DEMO.SEND"]
    assert list(catalog["SCALELOCAL"].inputs) == ["X", "GAIN"]
    assert catalog["DEMO.SEND"].inouts == {"COUNT": "INT"}
    assert catalog_hash(catalog) == catalog_hash(_catalog(SEND, LATCH, SCALE))
    changed = _catalog(dict(SCALE, input_order=["Gain","X"]), LATCH, SEND)
    assert catalog_hash(changed) != catalog_hash(catalog)
    link = tmp_path / "symlink.json"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        load_vendor(link)
    path.write_bytes(b" " * (MAX_BYTES + 1))
    with pytest.raises(ValueError):
        load_vendor(path)


@pytest.mark.parametrize("patch", [
    {"name":"ADD"}, {"name":"ADD_UINT"}, {"name":"TON"}, {"name":"WHILE"},
    {"name":"Lib..Scale"}, {"name":"Lib.X(); RETURN"}, {"name":"X\x00"},
    {"inputs":{}}, {"inputs":{"X":"STRING"}}, {"inputs":{"A":"INT","a":"BOOL"}},
    {"inputs":{"X":"INT","Gain":"BOOL"}, "inouts":{"X":"BOOL"}},
    {"inouts":{"Z":"INT"}}, {"outputs":{"X":"INT"}}, {"outputs":{"Flag":"BOOL"}},
    {"inputs":{"X":"INT","OUT":"INT"}, "input_order":["X","OUT"]},
    {"input_order":["X"]}, {"input_order":["X","X"]}, {"input_order":["X","Y"]},
    {"kind":"functionBlock"}, {"kind":"procedure"}, {"kind":None},
    {"aliases":["demo.scale"]}, {"aliases":["A","a"]}, {"aliases":"alias"},
    {"library":"../path"}, {"command":"do not execute"}, {"result":"INT; EXIT"},
])
def test_catalog_rejects_shadowing_code_and_ambiguous_declarations(patch):
    with pytest.raises(ValueError):
        _catalog(dict(SCALE, **patch))


def test_bad_json_and_duplicate_names_do_not_register_data():
    for text in ("", "{}", "null", "[1]", _json(), _json(SCALE, SCALE),
                 _json(SCALE).replace('"X": "INT"', '"X": "BOOL", "X": "INT"'),
                 _json(SCALE).replace(SCHEMA, SCHEMA + ".other"), "[" * 3000):
        with pytest.raises(ValueError):
            parse_vendor(text)
    assert not vendor_signatures()


def test_project_scopes_restore_and_do_not_leak_between_requests():
    sync = Barrier(2)
    def worker(typ):
        catalog = _catalog(dict(SCALE, result=typ))
        with vendor_scope(catalog):
            sync.wait(timeout=3)
            assert signature("demo.scale").result == typ
            catalog["SCALELOCAL"].inputs.clear()
            assert vendor_signature("ScaleLocal").inputs["X"] == "INT"
            with pytest.raises(ValueError), vendor_scope(None):
                assert signature("Demo.Scale") is None
                raise ValueError("failed exchange")
            assert signature("demo.scale").result == typ
        assert not vendor_signatures()
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(worker, ("INT", "DINT")))
    assert signature("Demo.Scale") is None


def test_external_function_call_edit_uses_declared_formal_order():
    source = "PROGRAM MAIN VAR X, Y, Z : INT; END_VAR Y := Demo.Scale(X, 2); END_PROGRAM"
    with vendor_scope(_catalog(SCALE)):
        graph = analyze_unit(source)
        call, = graph["networks"][0]["calls"]
        assert [p.get("formal") for p in call["ports"]] == ["X", "GAIN"]
        assert all(p["type"] == "INT" for p in call["ports"])
        edit = {"op":"port", "network":0, "call":0, "port":1,
                "value":"Z", "source_sha256":graph["source_sha256"]}
        changed = apply_unit_edit(source, edit)
        assert changed == source.replace("X, 2", "X, Z")
        with pytest.raises(ValueError):
            apply_unit_edit(source, dict(edit, value="FALSE"))
        xml = export_plcopen(changed)["xml"]
        assert "Y := DEMO.SCALE(X, Z);" in parse_ld(xml)["source"]
    with pytest.raises(ValueError):
        parse_ld(xml)
    with pytest.raises(ValueError):
        export_plcopen(source)


def test_external_blocks_keep_real_names_and_independent_io_connections():
    with vendor_scope(_catalog(SCALE,LATCH,SEND)):
        exported = export_plcopen(SOURCE)
        ld = ET.fromstring(exported["xml"]).find(f".//{Q}LD")
        blocks = {n.get("typeName"):n for n in ld.findall(Q+"block")}
        assert {"DEMO.SCALE","DEMO.LATCH","DEMO.SEND"} <= blocks.keys()
        assert blocks["DEMO.LATCH"].get("instanceName") == "GATE"
        assert "instanceName" not in blocks["DEMO.SEND"].attrib
        links = blocks["DEMO.SEND"].find(Q+"inOutVariables")
        assert [p.get("formalParameter") for p in links] == ["COUNT"]
        assert not ld.findall(f".//{Q}ST") and "addData" not in exported["xml"]
        rebuilt = parse_ld(exported["xml"])["source"]
        for token in ("IF READY THEN", "GATE(SETBIT := RUN, DONE => READY);",
                      "DEMO.SEND(", "COUNT := Y", "ACK => CONFIRMED", "Y := DEMO.SCALE(X, 2);"):
            assert token in rebuilt
        assert parse_ld(export_plcopen(rebuilt)["xml"])["source"] == rebuilt
        edited = exported["xml"].replace("<expression>2</expression>","<expression>3</expression>")
        assert "DEMO.SCALE(X, 3)" in parse_ld(edited)["source"]
        with pytest.raises(ValueError):
            parse_ld(exported["xml"].replace('formalParameter="GAIN"', 'formalParameter="INCORRECT"'))
        with pytest.raises(ValueError):
            export_plcopen(SOURCE.replace("Count := Y", "Count := X"))
        with pytest.raises(ValueError):
            export_plcopen(SOURCE.replace("Count := Y", "Count := Y + 1"))


def test_procedure_edit_preserves_reference_direction_and_watch_binding():
    with vendor_scope(_catalog(SCALE, LATCH, SEND)):
        graph = analyze_unit(SOURCE)
        call = graph["networks"][2]
        assert call["procedure"] and call["inouts"] == {"COUNT": "Y"}
        assert call["observed"] == {"START": "RUN", "COUNT": "Y", "ACK": "CONFIRMED"}
        edit = {"op": "pin", "network": 2, "pin": "ACK", "value": "Ready",
                "source_sha256": graph["source_sha256"]}
        changed = apply_unit_edit(SOURCE, edit)
        assert changed == SOURCE.replace("Ack => Confirmed", "Ack => Ready")
        assert analyze_unit(changed)["networks"][2]["observed"]["ACK"] == "READY"
        assert "ACK => READY" in parse_ld(export_plcopen(changed)["xml"])["source"]
        for bad in ("X", "Y + 1", "Ready"):
            with pytest.raises(ValueError):
                apply_unit_edit(SOURCE, dict(edit, pin="COUNT", value=bad))


def _draft(statement):
    return ("PROGRAM MAIN VAR_INPUT R : INT; END_VAR "
            "VAR X, Y, I : INT; A, B : ARRAY [0..5] OF INT; END_VAR "
            + statement + " END_PROGRAM")


def _change(source, op, value, **old):
    model = analyze_unit(source)
    return apply_unit_edit(source, {"network": 0, "call": 0, "source_sha256": model["source_sha256"],
                                    "op": op, "value": value, **old})


def test_declared_rename_must_bind_arguments_and_parent_result():
    check = dict(SCALE, name="Demo.Check", result="BOOL", aliases=[])
    mutable = dict(SCALE, name="Demo.Mutable", aliases=["MutLocal"], inouts={"X": "INT"})
    with vendor_scope(_catalog(SCALE, TICK, COPY, LATCH, check, mutable)):
        source = _draft("Y := Demo.Scale(X, 1);")
        alias = _change(source, "instruction_name", "ScaleLocal")
        assert "Y := SCALELOCAL(X, 1);" in parse_ld(export_plcopen(alias)["xml"])["source"]
        for name in ("Demo.Tick", "Demo.Copy", "Demo.Latch", "Demo.Check", "Unknown.New", "Demo.Mutable"):
            with pytest.raises(ValueError):
                _change(source, "instruction_name", name)
        write = _draft("Y := Demo.Mutable(X, (* preserve *) 1);")
        assert _change(write, "instruction_name", "MutLocal") == write.replace("Demo.Mutable", "MutLocal")
        with pytest.raises(ValueError):
            _change(write, "instruction_name", "Demo.Scale")
        nested = _draft("Y := Demo.Scale(Demo.Scale(X, 1), 2);")
        with pytest.raises(ValueError):
            _change(nested, "instruction_name", "Demo.Check", call=1)
        for malformed in ("Y := Demo.Tick(X, 1);", "Y := Demo.Tick(Other := X);",
                          "Y := Demo.Copy(X);", "Demo.Copy(First => Y);"):
            with pytest.raises(ValueError):
                _change(_draft(malformed), "port", "I", port=0)


def test_nested_input_edit_cannot_bypass_enclosing_call_bindings():
    copy = dict(COPY, inputs={"Value": "INT", "Count": "INT"})
    with vendor_scope(_catalog(copy, SCALE, TICK)):
        source = _draft("Demo.Copy(Value := Demo.Scale(Y, 1), Count := X, First => Y);")
        for port, value in ((2, "X"), (1, "Y"), (0, "Demo.Tick(Y)")):
            with pytest.raises(ValueError):
                _change(source, "port", value, port=port)
        inner = _change(source, "port", "3", call=1, port=1)
        outer = _change(inner, "port", "I", port=2)
        assert "DEMO.COPY(VALUE := DEMO.SCALE(Y, 3), COUNT := X, FIRST => I);" in (
            parse_ld(export_plcopen(outer)["xml"])["source"])


def test_outputs_share_no_slot_or_address_dependency_with_reference_bindings():
    with vendor_scope(_catalog(COPY, TICK)):
        source = _draft("Demo.Copy(Count := A[0], First => X, Second => Y);")
        function = _draft("X := Demo.Tick(A[0]);")
        xml = export_plcopen(source)["xml"]
        fn_xml = export_plcopen(function)["xml"]
        for value in ("Y", "A[+00]", "A[I]", "A[MAX(I, 1)]", "R"):
            with pytest.raises(ValueError):
                _change(source, "pin", value, pin="First")
            with pytest.raises(ValueError):
                export_plcopen(source.replace("First => X", "First => " + value))
            with pytest.raises(ValueError):
                parse_ld(xml.replace("<expression>X</expression>", f"<expression>{value}</expression>"))
        for value in ("A[0]", "A[I]", "A[MAX(I, 1)]", "B[A[0]]"):
            with pytest.raises(ValueError):
                _change(function, "instruction_target", value)
            with pytest.raises(ValueError):
                export_plcopen(function.replace("X :=", value + " :="))
            with pytest.raises(ValueError):
                parse_ld(fn_xml.replace("<expression>X</expression>", f"<expression>{value}</expression>"))
        with pytest.raises(ValueError):
            export_plcopen(_draft("A[I] := Demo.Tick(I);"))
        for value in ("A[1]", "B[I]", "B[A[1]]"):
            edited = _change(function, "instruction_target", value)
            assert value + " := DEMO.TICK(A[0]);" in parse_ld(export_plcopen(edited)["xml"])["source"]


def test_vendor_cli_requires_explicit_catalog_and_xml(tmp_path, capsys):
    from plc_idf import cli

    path = tmp_path / "plcopen-vendor.json"
    path.write_text(_json(SCALE, LATCH, SEND), encoding="utf-8")
    source = tmp_path / "main.st"
    source.write_text(SOURCE, encoding="utf-8")
    dest = tmp_path / "ld"
    args = ["ladder", "export", str(source), "--output-dir", str(dest), "--json"]
    options = ["--vendor", str(path)]
    assert cli.main(args + ["--plcopen"]) == 2
    assert cli.main(args + ["--structured"] + options) == 2
    assert not (dest / "program.ld.json").exists()
    capsys.readouterr()
    assert cli.main(args + ["--plcopen"] + options) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["reimport_checked"] and not report["device_access"]
    assert report["vendor_catalog_sha256"] == catalog_hash(load_vendor(path))
    assert report["vendor_execution_verified"] is False
    model = json.loads((dest / "ladder.json").read_text(encoding="utf-8"))
    assert model["vendor_catalog_sha256"] == report["vendor_catalog_sha256"]
    assert model["vendor_execution_verified"] is False
    assert not vendor_signatures()
    restored = tmp_path / "restored.st"
    base = ["ladder", "import", str(dest / "program.ld.xml"), "--json"]
    assert cli.main(base + ["--new-project", str(tmp_path / "new")] + options) == 2
    assert not (tmp_path / "new").exists()
    args = base + ["--output", str(restored)]
    assert cli.main(args) == 2
    assert not restored.exists()
    capsys.readouterr()
    assert cli.main(args + options) == 0
    imported = json.loads(capsys.readouterr().out)
    assert imported["vendor_catalog_sha256"] == report["vendor_catalog_sha256"]
    assert imported["vendor_execution_verified"] is False
    assert "DEMO.SEND(" in restored.read_text(encoding="utf-8")
    assert not vendor_signatures()


def test_editor_project_catalog_st_ld_and_xml_edits_are_draft_only(tmp_path):
    from plc_idf.editor import Document
    from plc_idf.open_project import create_open_project

    root = tmp_path / "counter"
    manifest = create_open_project(root, template="counter").manifest
    entry = {"name": "Demo.Sum", "kind": "function", "result": "DINT",
             "inputs": {"X": "DINT", "Delta": "DINT"}}
    (root / "plcopen-vendor.json").write_text(_json(entry), encoding="utf-8")
    doc = Document(root, manifest)
    before = doc.initial["source"]
    source = before.replace("COUNTER + 1", "Demo.Sum(COUNTER, 1)")
    model = doc.dispatch({"action": "analyze", "source": source})["model"]
    call, = model["networks"][0]["calls"]
    assert [pin["formal"] for pin in call["ports"]] == ["X", "DELTA"]
    edit = {"op": "port", "network": 0, "call": 0, "port": 1, "value": "3",
            "source_sha256": model["source_sha256"]}
    draft = doc.dispatch({"action": "change", "source": source, "edit": edit})["source"]
    assert draft == source.replace("COUNTER, 1", "COUNTER, 3")
    result = doc.dispatch({"action": "export_ld", "source": draft})
    assert result["vendor_catalog_sha256"] == catalog_hash(_catalog(entry))
    assert result["vendor_execution_verified"] is False
    xml = result["xml"]
    edited = xml.replace("<expression>3</expression>", "<expression>4</expression>")
    rebuilt = doc.dispatch({"action": "import", "xml": edited})["source"]
    assert "DEMO.SUM(COUNTER, 4)" in rebuilt
    assert doc.read()["source"] == before and not vendor_signatures()


def test_editor_rejects_changed_added_or_removed_project_catalog(tmp_path):
    from plc_idf.editor import Conflict, Document
    from plc_idf.open_project import create_open_project

    root = tmp_path / "counter"
    manifest = create_open_project(root, template="counter").manifest
    path = root / "plcopen-vendor.json"
    old = Document(root, manifest)
    path.write_text(_json(SCALE), encoding="utf-8")
    with pytest.raises(Conflict):
        old.read()
    doc = Document(root, manifest)
    before = doc.initial["source"]
    # Whitespace only leaves the same binding. Changing argument order,
    # even for two identical types, changes the meaning of positional calls.
    path.write_text(_json(SCALE) + "\n", encoding="utf-8")
    assert doc.read()["source"] == before
    path.write_text(_json(dict(SCALE, input_order=["Gain", "X"])), encoding="utf-8")
    with pytest.raises(Conflict):
        doc.dispatch({"action": "analyze", "source": before})
    with pytest.raises(Conflict):
        doc.save(before + "\n", doc.initial["revision"])
    assert doc.path.read_text(encoding="utf-8") == before
    path.unlink()
    with pytest.raises(Conflict):
        doc.export_xml(before)
    assert not vendor_signatures()


def test_watch_project_resolves_only_mapped_external_observation_points(tmp_path):
    from plc_idf.watch import _project

    path = tmp_path / "plcopen-vendor.json"
    path.write_text(_json(SCALE, LATCH, SEND), encoding="utf-8")
    (tmp_path / "main.st").write_text(SOURCE, encoding="utf-8")
    manifest = {"schema_version": 3, "name": "demo", "target": {"id": "offline"},
                "source": "main.st", "task": {"cycle_ms": 20}}
    graph = _project(tmp_path, manifest, "offline")
    assert graph["vendor_catalog_sha256"] == catalog_hash(load_vendor(path))
    assert graph["vendor_execution_verified"] is False
    assert graph["signals"] == {"inputs": {}, "outputs": {}}
    assert graph["declared"]["GATE.SETBIT"] == graph["declared"]["GATE.DONE"] == "BOOL"
    observed = graph["networks"][2]["observed"]
    assert observed == {"START": "RUN", "COUNT": "Y", "ACK": "CONFIRMED"}
    assert {k: graph["declared"][v] for k, v in observed.items()} == graph["networks"][2]["pin_types"]
    assert not any(name.startswith("DEMO.") for name in graph["declared"])
    assert not vendor_signatures()


def test_official_xsd_for_invented_external_prototypes(repo_root, tmp_path):
    import subprocess
    import sys
    if not (repo_root / ".plcidf/TC6_XML_V201.xsd").is_file() or not shutil.which("xmllint"):
        pytest.skip("requires local official TC6 schema and xmllint")
    with vendor_scope(_catalog(SCALE,LATCH,SEND)):
        path = tmp_path / "vendor.xml"
        path.write_text(export_plcopen(SOURCE)["xml"], encoding="utf-8")
    result = subprocess.run([sys.executable, repo_root/"tools/check_plcopen_xsd.py", path],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_alias_roundtrip_runs_with_explicit_local_stand_in(tmp_path, real_toolchain):
    """Only the test's own ST function supplies arithmetic, never the catalog."""
    from plc_idf.backends.open_linux import OpenLinuxBackend

    source = """(* 20 ms, unitless counts, both default to zero. No RETAIN or hardware. *)
PROGRAM MAIN
VAR_INPUT X : INT; END_VAR
VAR_OUTPUT Y : INT; END_VAR
Y := ScaleLocal(X, 3);
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""
    stand_in = """FUNCTION ScaleLocal : INT
VAR_INPUT X, Gain : INT; END_VAR
ScaleLocal := X * Gain;
END_FUNCTION

"""
    with vendor_scope(_catalog(SCALE)):
        xml = export_plcopen(source)["xml"]
        assert 'typeName="SCALELOCAL"' in xml and 'pouType="function"' not in xml
        restored = parse_ld(xml)["source"]
        edited = parse_ld(xml.replace("<expression>3</expression>", "<expression>4</expression>"))["source"]
    backend = OpenLinuxBackend(real_toolchain, tmp_path/"state")
    frames = [{"X": n} for n in (-3,0,1,17)]
    signals = {"inputs":{"X":"INT"}, "outputs":{"Y":"INT"}}
    results = []
    for name, program in (("original",source), ("restored",restored), ("changed",edited)):
        path = tmp_path / (name + ".st")
        path.write_text(stand_in + program, encoding="utf-8")
        build = backend.build(path,tmp_path/name,signals=signals)
        assert build["ok"], build
        release = backend.deploy(build["manifest_path"],execute=True)
        record = backend.replay(release["manifest_path"],frames,timeout_s=5)
        assert record["ok"], record
        results.append([sample["values"]["Y"] for sample in record["samples"]])
    assert results[0] == results[1] == [-9,0,3,51]
    assert results[2] == [-12,0,4,68]


SUM = {"name": "Demo.Sum", "kind": "function", "inputs": {}, "result": "INT",
       "variadic": {"prefix": "Val", "type": "INT", "min": 2, "max": 5}}


def test_variable_arity_roundtrip_and_edits():
    from plc_idf.fbd_flow import from_ld, import_graph
    from .test_edit_calls import _request, call_palette, insert_call

    source = SOURCE.replace("Demo.Scale(X, 2)", "Demo.Sum(X, 2)").replace(
        "END_PROGRAM", "Y := Demo.Sum(Val3:=2, Val1:=X, Val2:=Y); END_PROGRAM")
    status = {"name": "Demo.Status", "kind": "procedure", "inputs": {}, "outputs": {"Online": "BOOL"}}
    with vendor_scope(_catalog(SUM, LATCH, SEND, status)):
        items = {it["name"]: it for it in call_palette(source, _request(source))["items"]}
        assert items["DEMO.SUM"]["min_inputs"] == 2
        assert not items["DEMO.STATUS"]["inputs"]
        more = insert_call(source, _request(source, name="DEMO.STATUS", inputs={}, outputs={"ONLINE":"Ready"}))
        args = {f"VAL{i}": str(i) for i in range(1, 6)}
        edited = insert_call(more, _request(more, name="DEMO.SUM", inputs=args, result="Y"))
        ld = export_plcopen(edited)["xml"]
        fbd = from_ld(ld)
        st = import_graph(fbd)["source"]
        assert st == parse_ld(ld)["source"]
        assert "DEMO.STATUS(ONLINE => READY)" in st
        for call in ("DEMO.SUM(1, 2, 3, 4, 5)", "DEMO.SUM(X, Y, 2)", "DEMO.SUM(X, 2)"):
            assert call in st
        with pytest.raises(ValueError):
            insert_call(source, _request(source, name="DEMO.SUM", inputs={"VAL1":"X","VAL3":"2"}, result="Y"))
        for bad in ("X", "X,1,2,3,4,5", "Val1:=X,Val3:=2", "X, Run"):
            with pytest.raises(ValueError):
                export_plcopen(source.replace("Demo.Sum(X, 2)", f"Demo.Sum({bad})"))
        with pytest.raises(ValueError):
            import_graph(fbd.replace('formalParameter="VAL2"', 'formalParameter="VAL5"', 1))
    with vendor_scope(_catalog(dict(SUM, variadic={**SUM["variadic"], "min":1}), LATCH, SEND, status)):
        with pytest.raises(ValueError, match="catalog mismatch"):
            import_graph(fbd)


def test_optional_arguments_preserve_writable_identity():
    from plc_idf.fbd_flow import from_ld, import_graph
    tick = dict(TICK, inputs={"Count":"INT","Delta":"INT"}, min_inputs=1)
    with vendor_scope(_catalog(tick)):
        xml = from_ld(export_plcopen("PROGRAM MAIN VAR n,x: INT; END_VAR "
                                      "x:=Demo.Tick(n); x:=Demo.Tick(n,2); END_PROGRAM")["xml"])
        assert xml.count("<inOutVariable ") == 2
        assert "DEMO.TICK(N, 2)" in import_graph(xml)["source"]
    for bad in (dict(tick, min_inputs=True), dict(tick, input_order=["Delta", "Count"]),
                dict(SUM, min_inputs=1), dict(SUM, variadic={**SUM["variadic"],"max":65}),
                dict(SUM, inputs={"Val2":"INT"}), dict(SEND, min_inputs=1)):
        with pytest.raises(ValueError):
            _catalog(bad)


def test_nullary_vendor_reads_stay_calls():
    from plc_idf.fbd_flow import from_ld, import_graph
    from .test_edit_calls import _request, call_palette, insert_call

    status = dict(name="Demo.Cpu", kind="function", inputs={}, min_inputs=0, result="INT")
    source = "PROGRAM MAIN VAR x: INT; END_VAR x := Demo.Cpu() + 1; END_PROGRAM"
    with vendor_scope(_catalog(status)):
        assert call_palette(source, _request(source))["items"][0]["min_inputs"] == 0
        edited = insert_call(source, _request(source, name="DEMO.CPU", inputs={}, result="x"))
        ld = export_plcopen(edited)["xml"]
        fbd = from_ld(ld)
        assert ld.count('typeName="DEMO.CPU"') == fbd.count('typeName="DEMO.CPU"') == 2
        assert import_graph(fbd)["source"].count("DEMO.CPU()") == 2
        with pytest.raises(ValueError):
            export_plcopen(source.replace("Cpu()", "Cpu(1)"))
