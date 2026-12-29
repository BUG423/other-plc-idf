"""Typed MAIN call insertion in drafts and independently reloaded TC6 LD.

All sources and prototype names are public test fixtures. Vendor entries are
metadata only. The optional MatIEC test executes local user POUs in a new
memory project. Nothing is written to an existing project or controller.
"""
import hashlib
import json
from xml.etree import ElementTree as ET

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.edit_calls import call_palette, insert_call
from plc_idf.editor import Conflict, Document
from plc_idf.ladder import NS
from plc_idf.ladder_import import parse_ld
from plc_idf.open_project import create_open_project
from plc_idf.plcopen_vendor import vendor_scope, vendor_signatures
from plc_idf.tests.test_plcopen_inout import MUTABLE, SIGNALS
from plc_idf.tests.test_plcopen_vendor import COPY, LATCH, SCALE, SEND, TICK, _catalog, _json

Q = f"{{{NS}}}"
ORIGINAL = "Total := Advance(Amount, Running, Visits);\nWorker(Value := Running, After => Snapshot);"
BASE = MUTABLE.replace(ORIGINAL, "Snapshot := 0;\nSpare := 9;")
EMPTY = MUTABLE.replace(ORIGINAL + "\n", "")
LOOP = MUTABLE.replace(ORIGINAL, "FOR Spare := 1 TO 3 DO\n    Snapshot := Spare;\nEND_FOR;")
REFERENCE = {"name": "ADVANCE", "inputs": {"SEEN": "Visits", "ACC": "Running", "DELTA": "Amount"},
             "result": "Total"}
BLOCK = {"name": "WORKER", "inputs": {"VALUE": "Running"}, "outputs": {"AFTER": "Snapshot"}}
SCALE_CALL = {"name": "DEMO.SCALE", "inputs": {"GAIN": "2", "X": "Amount"}, "result": "Total"}
FIRST = "TOTAL := ADVANCE(Amount, RUNNING, VISITS);"
SECOND = "WORKER(VALUE := RUNNING, AFTER => SNAPSHOT);"


def _request(source, network=0, **args):
    return {"network": network, "source_sha256": hashlib.sha256(source.encode()).hexdigest(), **args}


def _document(tmp_path, *catalog):
    root = tmp_path / "calls"
    manifest = create_open_project(root).manifest
    manifest.update(signals=SIGNALS, observables=SIGNALS["outputs"])
    (root / "plcidf.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "main.st").write_text(BASE, encoding="utf-8")
    if catalog:
        (root / "plcopen-vendor.json").write_text(_json(*catalog), encoding="utf-8")
    return Document(root, manifest)


def _dispatch(doc, source, params=None, network=0, **extra):
    return doc.dispatch({"source": source, "action": "insert_call" if params is not None else "call_palette",
                         "edit": _request(source, network, **(params or {})), **extra})


def _drafts(doc):
    first = _dispatch(doc, BASE, REFERENCE)
    assert first["source"] == BASE.replace("Snapshot := 0;", "Snapshot := 0;\n" + FIRST)
    inserted = _dispatch(doc, first["source"], BLOCK, network=1)
    assert inserted["source"] == first["source"].replace(FIRST, FIRST + "\n" + SECOND)
    restored = doc.dispatch({"action": "import", "xml": inserted["xml"]})
    assert restored["inputs"] == SIGNALS["inputs"] and restored["outputs"] == SIGNALS["outputs"]
    assert doc.read() == doc.initial
    return inserted, restored["source"]


def test_available_instances_declared_argument_order_and_independent_reload(tmp_path):
    doc = _document(tmp_path)
    palette = _dispatch(doc, BASE)
    assert json.loads(json.dumps(palette)) == palette
    items = {c["name"]: c for c in palette["items"]}
    assert set(items) == {"ADVANCE", "WORKER"}
    assert list(items["ADVANCE"]["inputs"]) == ["DELTA", "ACC", "SEEN"]
    assert items["ADVANCE"]["inouts"] == {"ACC": "INT", "SEEN": "INT"}
    assert items["ADVANCE"]["result"] == "INT" and items["ADVANCE"]["outputs"] == {}
    assert items["WORKER"] == {"kind": "block", "name": "WORKER", "type": "DOUBLER",
                               "external": False, "inputs": {"VALUE": "INT"}, "inouts": {"VALUE": "INT"},
                               "outputs": {"AFTER": "INT"}, "result": None}
    assert set(palette["writable"]) == {"TOTAL", "RUNNING", "VISITS", "SNAPSHOT", "SPARE", "BIT"}
    inserted, restored = _drafts(doc)
    assert inserted["model"]["source_sha256"] == _request(inserted["source"])["source_sha256"]
    assert inserted["model"]["networks"][2]["inouts"] == {"VALUE": "RUNNING"}
    assert "TOTAL := ADVANCE(AMOUNT, RUNNING, VISITS);" in restored and SECOND in restored
    root = ET.fromstring(inserted["xml"])
    ld = root.findall(f".//{Q}pou")[-1].find(f"{Q}body/{Q}LD")
    a, b = ld.findall(Q + "block")
    assert a.get("typeName") == "ADVANCE" and "instanceName" not in a.attrib
    assert b.get("instanceName") == "WORKER" and b.get("typeName") == "DOUBLER"
    assert [p.get("formalParameter") for p in a.find(Q + "inOutVariables")] == ["ACC", "SEEN"]


def test_first_network_and_crlf_preserve_draft_only():
    text = EMPTY.replace("\n", "\r\n")
    result = insert_call(text, _request(text, -1, **REFERENCE))
    assert result == text.replace("END_PROGRAM", FIRST + "\r\nEND_PROGRAM")
    with pytest.raises(ValueError):
        call_palette(text, _request(text, 0))


def test_motor_manifest_inputs_are_protected_even_when_declared_as_local(tmp_path):
    root = tmp_path / "motor"
    doc = Document(root, create_open_project(root, template="motor").manifest)
    source = doc.initial["source"]
    palette = _dispatch(doc, source)
    assert {c["name"] for c in palette["items"]} == {"START_EDGE", "STARTUP_DELAY"}
    assert not set(doc.manifest["signals"]["inputs"]) & set(palette["writable"])
    edge = {"name": "START_EDGE", "inputs": {"CLK": "START AND PERMISSIVE"}, "outputs": {"Q": "requested"}}
    good = _dispatch(doc, source, edge)
    assert "START_EDGE(CLK := START AND PERMISSIVE, Q => REQUESTED);" in good["source"]
    assert 'instanceName="START_EDGE"' in good["xml"]
    for target in ("sTaRt", "STOP", "PERMISSIVE", "FAULT", "startup_delay.Q"):
        with pytest.raises(ValueError):
            _dispatch(doc, source, dict(edge, outputs={"Q": target}))
    assert doc.read() == doc.initial


def test_external_catalog_resolves_instance_procedure_and_function_without_execution(tmp_path):
    doc = _document(tmp_path, LATCH, SCALE, SEND, TICK)
    source = BASE.replace("Bit : BOOL;", "Bit, Ack : BOOL; Gate : Demo.Latch;")
    items = {item["name"]: item for item in _dispatch(doc, source)["items"]}
    assert items["GATE"]["type"] == "DEMO.LATCH" and items["GATE"]["kind"] == "block"
    assert "DEMO.LATCH" not in items
    assert items["DEMO.SEND"]["kind"] == "procedure" and items["DEMO.SEND"]["inouts"] == {"COUNT": "INT"}
    assert items["SCALELOCAL"]["external"] and list(items["DEMO.SCALE"]["inputs"]) == ["X", "GAIN"]
    for n, params in enumerate((SCALE_CALL,
                                {"name": "GATE", "inputs": {"SETBIT": "Amount > 0"}, "outputs": {"DONE": "Bit"}},
                                {"name": "DEMO.SEND", "inputs": {"COUNT": "Total", "START": "Bit"},
                                 "outputs": {"ACK": "Ack"}})):
        response = _dispatch(doc, source, params, network=n)
        source = response["source"]
        assert response["vendor_execution_verified"] is False
        assert response["vendor_catalog_sha256"] == doc.catalog_id
        assert not vendor_signatures()
    assert "TOTAL := DEMO.SCALE(Amount, 2);" in source
    assert "DEMO.SEND(START := Bit, COUNT := TOTAL, ACK => ACK);" in source
    xml = response["xml"]
    restored = doc.dispatch({"action": "import", "xml": xml})["source"]
    assert "TOTAL := DEMO.SCALE(AMOUNT, 2);" in restored and "COUNT := TOTAL" in restored
    with pytest.raises(ValueError):
        parse_ld(xml)
    assert doc.read() == doc.initial and not vendor_signatures()
    (doc.root / "plcopen-vendor.json").write_text(_json(LATCH, SEND), encoding="utf-8")
    for params in (None, SCALE_CALL):
        with pytest.raises(Conflict):
            _dispatch(doc, source, params)


@pytest.mark.parametrize("action", ["call_palette", "insert_call"])
def test_document_rejects_stale_unit_and_missing_selection_without_disk_side_effects(tmp_path, action):
    doc = _document(tmp_path)
    payload = {"action": action, "source": BASE, "edit": _request(BASE, **REFERENCE)}
    for change in ({"source": BASE + " "}, {"edit": None}, {"edit": []}, {"edit": {}},
                   {"unit": "@ADVANCE"}, {"unit": "WORKER"}, {"unit": 0}):
        with pytest.raises(ValueError):
            doc.dispatch({**payload, **change})
    for pos in (True, False, None, -1, 2, 1.0, "0", []):
        with pytest.raises(ValueError):
            doc.dispatch(dict(payload, edit=dict(payload["edit"], network=pos)))
    assert doc.read() == doc.initial


@pytest.mark.parametrize("source", [
    "", "  ", BASE + "\0", BASE.replace("END_PROGRAM", ""),
    BASE.replace("Spare : INT;", "Spare : INT; spare : INT;"), "(*" + "a" * 131072 + "*)" + BASE,
    "VAR Worker : TON; END_VAR Worker(IN := TRUE, PT := T#1s);",
    "PROGRAM Other VAR Test : BOOL; END_VAR Test := TRUE; END_PROGRAM\n" + BASE,
    BASE + "\nEND_PROGRAM", BASE + "\nPROGRAM Other",
])
def test_invalid_sources_fail_at_the_selection_boundary(source):
    for op in (call_palette, insert_call):
        with pytest.raises(ValueError):
            op(source, _request(source, 0 if source.strip() else -1, **REFERENCE))


def test_exactly_one_named_program_and_resource_binding_remain_unchanged():
    text = BASE.replace("MAIN", "UnitTest")
    draft = insert_call(text, _request(text, **BLOCK))
    assert draft == text.replace("Snapshot := 0;", "Snapshot := 0;\n" + SECOND)
    assert "PROGRAM instance0 WITH scan : UnitTest;" in draft
    with pytest.raises(ValueError):
        insert_call(draft, _request(text, **REFERENCE))


@pytest.mark.parametrize("suffix", [" (* trailing comment *)", " // comment", "\nRETURN;"])
def test_insertion_cannot_detach_trailing_comments_or_follow_a_return(suffix):
    source = BASE.replace("Spare := 9;", "Spare := 9;" + suffix)
    network = 2 if "RETURN" in suffix else 1
    for action in (call_palette, insert_call):
        with pytest.raises(ValueError):
            action(source, _request(source, network, **BLOCK))


def test_protected_reference_and_constants_are_never_offered_as_destinations():
    src = BASE.replace("Snapshot := 0;", "VAR CONSTANT Bias : INT := 3; END_VAR\nSnapshot := 0;")
    selected = _request(src)
    protected = ["rUnNiNg"]
    options = call_palette(src, selected, protected=protected)
    assert not {"BIAS", "RUNNING", "AMOUNT"} & set(options["writable"])
    for bad in (BLOCK, REFERENCE, dict(BLOCK, inputs={"VALUE": "Bias"}), dict(REFERENCE, result="Bias")):
        with pytest.raises(ValueError):
            insert_call(src, {**selected, **bad}, protected=protected)
    args = dict(REFERENCE, inputs={"DELTA": "Running + Bias", "ACC": "Spare", "SEEN": "Visits"})
    assert "ADVANCE(Running + Bias, SPARE, VISITS)" in insert_call(src, {**selected, **args}, protected=protected)


def test_external_functions_cannot_hide_writes_in_another_argument():
    with vendor_scope(_catalog(TICK, SCALE)):
        for bad in ("Demo.Tick(Running)", "1 + Demo.Tick(Spare)", "MAX(1, Demo.Tick(Running))"):
            args = dict(SCALE_CALL, inputs={"GAIN": "2", "X": bad})
            with pytest.raises(ValueError):
                insert_call(LOOP, _request(LOOP, **args))
        args = dict(SCALE_CALL, inputs={"GAIN": "2", "X": "MAX(1, Amount)"})
        assert "DEMO.SCALE(MAX(1, Amount), 2)" in insert_call(LOOP, _request(LOOP, **args))


@pytest.mark.parametrize("decl, name", [
    ("VAR_INPUT Worker : Doubler; END_VAR VAR", "WORKER"),
    ("VAR CONSTANT Worker : Doubler; END_VAR VAR", "WORKER"),
    ("VAR Worker : ARRAY[1..2] OF Doubler;", "WORKER[1]"),
])
def test_instance_must_be_writable_local_and_supported_in_tc6(decl, name):
    source = BASE.replace("VAR Worker : Doubler;", decl)
    assert name not in {item["name"] for item in call_palette(source, _request(source))["items"]}
    with pytest.raises(ValueError):
        insert_call(source, _request(source, **dict(BLOCK, name=name)))


@pytest.mark.parametrize("value", [
    None, False, "", "TRUE", "Bit", "unknown", "70000", "Amount +", "Amount, Running", "Amount (* comment *)",
    "1); Spare := 2; Advance(0", "1; RETURN", "0 // suffix", "VAR", "Amount\x00", "{pragma}", "'text'",
    "Advance(Amount, Running, Visits)", "Advance(Amount, Spare, Snapshot)", "1" * 2049,
])
def test_input_is_one_typed_expression_with_no_nested_writes_or_injection(value):
    args = dict(REFERENCE, inputs=dict(REFERENCE["inputs"], DELTA=value))
    with pytest.raises(ValueError):
        insert_call(BASE, _request(BASE, **args))


@pytest.mark.parametrize("args", [
    dict(REFERENCE, name="DOUBLER"), dict(REFERENCE, name="NoInstance"),
    dict(REFERENCE, name="ADVANCE(); RETURN;"), dict(REFERENCE, name=None),
    dict(REFERENCE, inputs={}), dict(REFERENCE, inputs=[]), dict(REFERENCE, inputs={"DELTA": "1"}),
    dict(REFERENCE, inputs=dict(REFERENCE["inputs"], ADDITIONAL="2")), dict(REFERENCE, outputs={"OUT": "Visits"}),
    dict(REFERENCE, result=None), dict(REFERENCE, result="Amount"), dict(REFERENCE, result="Bit"),
    dict(REFERENCE, result="Running"), dict(REFERENCE, result="Spare; EXIT"), dict(REFERENCE, result="1"),
    dict(BLOCK, outputs={"AFTER": "running"}), dict(BLOCK, outputs={"Missing": "Visits"}),
    dict(BLOCK, outputs={"AFTER": "Amount"}), dict(BLOCK, outputs={"AFTER": "Bit"}),
    dict(BLOCK, result="Spare"), dict(BLOCK, outputs=[]),
    *[dict(REFERENCE, inputs=dict(REFERENCE["inputs"], SEEN=value))
      for value in ("Amount", "Bit", "rUnNiNg", "1", "Visits + 1", "Visits (* keep *)", "Total")],
])
def test_unknown_or_aliased_destinations_and_invalid_signature_fail(args):
    with pytest.raises(ValueError):
        insert_call(BASE, _request(BASE, **args))


def test_references_and_outputs_are_distinct_static_slots():
    src = BASE.replace("Spare : INT;", "Spare : INT; Slots : ARRAY[1..2] OF INT;")
    with vendor_scope(_catalog(COPY)):
        procedure = {"name": "DEMO.COPY", "inputs": {"COUNT": "Slots[1]"},
                     "outputs": {"FIRST": "Spare", "SECOND": "Slots[2]"}}
        assert "DEMO.COPY(COUNT := SLOTS[1], FIRST => SPARE, SECOND => SLOTS[2]);" in insert_call(
            src, _request(src, **procedure))
        for bad in ("Slots[ 01 ]", "Slots[+1]", "Spare", "slots[Spare]", "Slots[0]", "Slots[3]", "Amount"):
            invalid = dict(procedure, outputs={"FIRST": "Spare", "SECOND": bad})
            with pytest.raises(ValueError):
                insert_call(src, _request(src, **invalid))


def test_loop_counter_can_be_read_but_never_selected_for_a_write():
    selected = _request(LOOP)
    assert "SPARE" not in call_palette(LOOP, selected)["writable"]
    args = dict(REFERENCE, inputs=dict(REFERENCE["inputs"], DELTA="Spare"))
    changed = insert_call(LOOP, {**selected, **args})
    assert changed == LOOP.replace("Snapshot := Spare;", "Snapshot := Spare;\n    " + FIRST.replace("Amount", "Spare"))
    for invalid in (dict(REFERENCE, result="Spare"), dict(BLOCK, inputs={"VALUE": "Spare"}),
                    dict(BLOCK, outputs={"AFTER": "Spare"}),
                    dict(REFERENCE, inputs=dict(REFERENCE["inputs"], DELTA="Advance(Amount, Spare, Snapshot)"))):
        with pytest.raises(ValueError):
            insert_call(LOOP, {**selected, **invalid})


def test_inserted_calls_and_reloaded_tc6_match_each_matiec_scan(tmp_path, real_toolchain):
    doc = _document(tmp_path)
    data, restored = _drafts(doc)
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    frames = [{"Amount": amount} for amount in (2, -1, 0, 3, -2)]

    def replay(code):
        path = tmp_path / "memory.st"
        path.write_text(code, encoding="utf-8")
        built = backend.build(path, tmp_path / "build", signals=SIGNALS)
        assert built["ok"], built.get("diagnostics", str(built))[-1600:]
        release = backend.deploy(built["manifest_path"], execute=True)
        result = backend.replay(release["manifest_path"], frames)
        assert result["ok"] and len(result["samples"]) == len(frames)
        return [s["values"] for s in result["samples"]]

    values = replay(data["source"])
    assert replay(restored) == values
    assert [v["Total"] for v in values] == [2, 3, 6, 15, 28]
    assert [v["Running"] for v in values] == [4, 6, 12, 30, 56]
    assert all(v["Snapshot"] == v["Running"] and v["Visits"] == i for i, v in enumerate(values, 1))
    assert doc.read() == doc.initial
