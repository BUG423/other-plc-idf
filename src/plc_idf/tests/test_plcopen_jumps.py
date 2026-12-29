"""Explicit PLCopen LD edges, local portable ST and real scan comparisons.

Tests use public synthetic in-memory signals only, no physical target.
"""
from __future__ import annotations

import hashlib
import json
from xml.etree import ElementTree as ET

import pytest

from plc_idf import cli
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.ladder import NS
from plc_idf.ladder_import import parse_ld
from plc_idf.plcopen_flow import Step, Term, Lift
from plc_idf.plcopen_jumps import explicit_body, has_jumps, lower_jumps, portable_source, validate_steps
from plc_idf.plcopen_ld import export_flow, export_plcopen
from plc_idf.plcopen_vendor import catalog_hash, load_vendor, vendor_signatures
from plc_idf.tests.test_scan_trace import CONFIG, _release

_Q = f"{{{NS}}}"
_HEADER = """(* 20 ms simulated controller. All values unitless, non-retained
and initially zero. LimitN is 0..15 for these tests. Skip bypasses the edge
block, so a following high input must still be seen as a rising edge. *)
PROGRAM MAIN
VAR_INPUT Skip, Fast, Trigger: BOOL; LimitN: INT; END_VAR
VAR_OUTPUT ResultN: INT; Pulse: BOOL; END_VAR
VAR LDPC: INT; Edge1: R_TRIG; END_VAR
"""
_SOURCE = _HEADER + """
ResultN := 0;
Pulse := FALSE;
IF Skip THEN JMP finish; END_IF;
Edge1(CLK := Trigger, Q => Pulse);
IF Fast THEN JMP quick; END_IF;
ResultN := 1;
GOTO again;
Quick:
ResultN := 2;
Again:
IF ResultN >= LimitN THEN JMP finish; END_IF;
ResultN := ResultN + 1;
IF Fast THEN JMP again; END_IF;
ResultN := ResultN + 1;
JMP again;
Finish:
""" + CONFIG
_BASELINE = _HEADER + """
ResultN := 0;
Pulse := FALSE;
IF NOT Skip THEN
    Edge1(CLK := Trigger, Q => Pulse);
    IF Fast THEN ResultN := 2; ELSE ResultN := 1; END_IF;
    WHILE ResultN < LimitN DO
        ResultN := ResultN + 1;
        IF NOT Fast THEN ResultN := ResultN + 1; END_IF;
    END_WHILE;
END_IF;
""" + CONFIG
_SIGNALS = {"inputs": {"Skip": "BOOL", "Fast": "BOOL", "Trigger": "BOOL", "LimitN": "INT"},
            "outputs": {"ResultN": "INT", "Pulse": "BOOL"}}


def test_explicit_jump_detection_ignores_headers_comments_and_numeric_case():
    regular = _HEADER + """
(* Label: GOTO start; *)
CASE LimitN OF
   0..3: ResultN := 2; // JMP Quick;
   4, 5: ResultN := 4;
END_CASE;
""" + CONFIG
    assert not has_jumps(regular) and portable_source(regular) == regular
    assert has_jumps(_SOURCE)
    assert has_jumps(_HEADER + "MyLabel: ResultN := 8;" + CONFIG)
    assert has_jumps(_HEADER + "goto target;" + CONFIG)
    assert not has_jumps("TYPE Box : STRUCT N: INT; END_STRUCT; END_TYPE\n" + regular)


def test_crossing_edges_and_multiple_back_edges_roundtrip_without_growth():
    graph, steps = lower_jumps(_SOURCE)
    assert graph["prefix"].startswith(_HEADER)
    assert [s.kind for s in steps].count("jump") == 6
    assert [s.name for s in steps if s.kind == "label"] == ["QUICK", "AGAIN", "FINISH"]
    with pytest.raises(ValueError, match="multiple back edges"):
        Lift(steps)
    body = explicit_body(steps)
    assert "IF FAST THEN JMP QUICK; END_IF;" in body and "GOTO" not in body
    assert lower_jumps(_HEADER + body + CONFIG)[1] == steps
    portable = portable_source(_SOURCE)
    assert "LDPC1 : INT := 0;" in portable
    assert "WHILE LDPC1 <> 0 DO" in portable and "CASE LDPC1 OF" in portable
    assert not has_jumps(portable)
    assert portable.startswith(_HEADER) and portable.endswith(CONFIG)


def test_native_generated_names_do_not_steal_explicit_targets():
    source = _HEADER + """
IF Skip THEN ResultN := 2; ELSE ResultN := 3; END_IF;
JMP iFeNd1;
ResultN := 100;
IfEnd1:
""" + CONFIG
    _, steps = lower_jumps(source)
    labels = [s.name for s in steps if s.kind == "label"]
    assert len(labels) == len(set(labels)) and labels[-1] == "IFEND1"
    assert steps[-3] == Step("jump", "IFEND1")


def test_xml_fallback_uses_transfer_order_and_rejects_dead_retargeting():
    xml = export_plcopen(_SOURCE)["xml"]
    root = ET.fromstring(xml)
    ld = root.find(f".//{_Q}LD")
    assert len(ld.findall(_Q + "jump")) == 6
    assert not root.findall(f".//{_Q}ST")
    assert not root.findall(f".//{_Q}addData")
    # Use spellings eligible for Lift, forcing the multiple-back-edge
    # fallback to be tested independently of user label preservation.
    renames = {"QUICK": "IFNEXT2", "AGAIN": "WHILEHEAD3", "FINISH": "LOOPEND4"}
    for node in ld:
        if "label" in node.attrib:
            node.set("label", renames[node.get("label")])
    ld[:] = reversed(ld[:])
    restored = parse_ld(ET.tostring(root, encoding="unicode"))["source"]
    assert restored.count("JMP WHILEHEAD3;") == 3 and "IFNEXT2:" in restored
    assert parse_ld(export_flow(restored)["xml"])["source"] == restored
    # Changing the only break within the accumulator to its own header
    # leaves a reachable region with no exit. Reject the modified XML.
    next(node for node in ld if node.get("label") == "LOOPEND4"
         and node.tag == _Q + "jump").set("label", "WHILEHEAD3")
    with pytest.raises(ValueError, match="cycle"):
        parse_ld(ET.tostring(root, encoding="unicode"))


@pytest.mark.parametrize("body", [
    "JMP missing;",
    "Here: ResultN := 1; HERE: ResultN := 2;",
    "Bad__: ResultN := 1;",
    "REAL: ResultN := 1;",
    "JMP: ResultN := 1;",
    "Here: JMP here;",
    "FirstLabel: JMP other; Other: JMP firstLabel;",
    "Here: ResultN := 1; IF TRUE THEN JMP Here; END_IF;",
    "IF Skip THEN Here: JMP Here; END_IF;",
    "IF Skip THEN JMP End1; END_IF; JMP End2; End2: JMP End2; End1:",
    "IF Skip THEN JMP NextOne END_IF; NextOne:",
    "IF Skip THEN JMP NextOne; END_IF; NextOne: VendorOp(ResultN);",
])
def test_malformed_or_closed_transfers_are_rejected(body):
    with pytest.raises(ValueError):
        lower_jumps(_HEADER + body + CONFIG)


def test_counted_loop_allows_early_exit_but_not_initializer_bypass():
    source = _HEADER + """
FOR LDPC := 1 TO LimitN DO
    IF Skip THEN JMP Finish; END_IF;
    ResultN := LDPC;
END_FOR;
Finish:
""" + CONFIG
    _, steps = lower_jumps(source)
    head = next(s.name for s in steps if s.kind == "label" and s.name.startswith("FORHEAD"))
    assert "LDPC1 := 0;" in portable_source(source)
    with pytest.raises(ValueError, match="initialization"):
        validate_steps([Step("jump", head), *steps])
    with pytest.raises(ValueError, match="initialization"):
        explicit_body([*steps, Step("jump", head, Term("SKIP"))])


def test_reject_invalid_labels_even_when_their_code_is_not_executed():
    for steps in (
        [Step("return"), Step("jump", "MISSING")],
        [Step("label", "X"), Step("label", "x")],
        [Step("label", "JMP")],
        [Step("label", "FIRST"), Step("jump", "FIRST", Term("TRUE"))],
    ):
        with pytest.raises(ValueError):
            explicit_body(steps)


def test_real_local_portable_dispatch_keeps_one_scan_and_skipped_edge(real_toolchain, tmp_path):
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    frames = [{"Skip": skip, "Fast": fast, "Trigger": trigger, "LimitN": n}
              for skip, fast, trigger, n in [
                  (True, False, True, 8), (False, True, True, 8),
                  (False, False, True, 8), (False, True, False, 1),
                  (False, False, True, 15), (True, False, True, 0)]]

    def run(text):
        _, path = _release(backend, tmp_path, text, _SIGNALS, trace=False)
        replay = backend.replay(path, frames, timeout_s=5)
        assert replay["ok"], replay
        return [s["values"] for s in replay["samples"]]

    baseline = run(_BASELINE)
    assert [v["ResultN"] for v in baseline] == [0, 8, 9, 2, 15, 0]
    assert [v["Pulse"] for v in baseline] == [False, True, False, False, True, False]
    restored = parse_ld(export_flow(_SOURCE)["xml"])["source"]
    assert run(portable_source(restored)) == baseline


def test_real_nonlocal_exit_adjacent_labels_and_scan_entry(real_toolchain, tmp_path):
    # A jump leaves both loops at once. The ordinary loop exit and an early
    # RETURN are separate paths. Every frame must start at the first action.
    source = _HEADER + """
ResultN := 0;
Pulse := FALSE;
IF Skip THEN RETURN; END_IF;
FOR LDPC := 1 TO 3 DO
    WHILE ResultN < LDPC * 2 DO
        ResultN := ResultN + 1;
        IF Trigger AND (ResultN >= LimitN) THEN JMP Completed; END_IF;
    END_WHILE;
END_FOR;
IF Fast THEN JMP Adjacent; END_IF;
RETURN;
Completed:
Adjacent:
Pulse := TRUE;
""" + CONFIG
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    frames = [{"Skip": skip, "Fast": fast, "Trigger": trigger, "LimitN": 3}
              for skip, fast, trigger in [
                  (False, False, True), (False, False, False),
                  (False, True, False), (True, True, True), (False, False, True)]]
    xml = export_flow(source)["xml"]
    portable = portable_source(parse_ld(xml)["source"])
    _, path = _release(backend, tmp_path, portable, _SIGNALS, trace=False)
    replay = backend.replay(path, frames, timeout_s=5)
    assert replay["ok"], replay
    values = [s["values"] for s in replay["samples"]]
    assert [(v["ResultN"], v["Pulse"]) for v in values] == [
        (3, True), (6, False), (6, True), (0, False), (3, True)]


def test_cli_portable_is_explicit_for_local_projects(tmp_path, capsys):
    xml = tmp_path / "program.ld.xml"
    original = export_flow(_SOURCE)["xml"]
    xml.write_text(original)
    output = tmp_path / "typed.st"
    project = tmp_path / "local"
    args = ["ladder", "import", str(xml), "--json"]
    assert cli.main(args + ["--output", str(output)]) == 0
    capsys.readouterr()
    assert has_jumps(output.read_text())
    assert cli.main(args + ["--new-project", str(project)]) == 2
    assert "--portable" in capsys.readouterr().out and not project.exists()
    assert cli.main(args + ["--new-project", str(project), "--portable"]) == 0
    report = json.loads(capsys.readouterr().out)
    generated = project / "main.st"
    assert report["portable"] and report["jumps_translated"]
    assert not report["explicit_jumps"] and report["dispatch_variable"] == "LDPC1"
    assert report["locals"]["LDPC1"] == "INT"
    assert not report["compiled"] and not report["device_access"]
    assert report["source_sha256"] == hashlib.sha256(generated.read_bytes()).hexdigest()
    assert generated.read_text() == portable_source(output.read_text())
    assert not has_jumps(generated.read_text()) and xml.read_text() == original
    assert cli.main(args + ["--output", str(output), "--portable"]) != 0
    assert has_jumps(output.read_text())


def test_cli_catalog_hash_checked_and_scoped_to_one_xml_conversion(tmp_path, capsys):
    # Invented declarations supply only the function shape, never its code.
    catalog = tmp_path / "prototype.json"
    catalog.write_text(json.dumps({"schema": "plcidf.vendor.v1", "instructions": [
        {"name": "Demo.NextCount", "kind": "function", "result": "INT", "inputs": {"N": "INT"}}
    ]}))
    source = tmp_path / "external.st"
    source.write_text(_SOURCE.replace("ResultN + 1", "Demo.NextCount(ResultN)"))
    folder = tmp_path / "exchange"
    export = ["ladder", "export", str(source), "--output-dir", str(folder), "--json"]
    vendor = ["--vendor", str(catalog)]
    for mode in ([], ["--typed"], ["--structured"]):
        assert cli.main(export + mode + vendor) == 2 and not folder.exists()
    capsys.readouterr()
    assert cli.main(export + ["--plcopen"] + vendor) == 0
    sent = json.loads(capsys.readouterr().out)
    assert not vendor_signatures()
    read = ["ladder", "import", str(folder / "program.ld.xml"), "--json"]
    project = tmp_path / "project"
    assert cli.main(read + ["--new-project", str(project), "--portable"] + vendor) == 2
    assert not project.exists()
    output = tmp_path / "copy.st"
    assert cli.main(read + ["--output", str(output)]) == 2 and not output.exists()
    capsys.readouterr()
    assert cli.main(read + ["--output", str(output), "--portable"] + vendor) == 0
    received = json.loads(capsys.readouterr().out)
    assert "DEMO.NEXTCOUNT(RESULTN)" in output.read_text()
    for item in (sent, received):
        assert item["vendor_catalog_sha256"] == catalog_hash(load_vendor(catalog))
        assert not item["vendor_execution_verified"] and not item["device_access"]
    assert not vendor_signatures()


def test_cli_structured_graph_rejects_xml_only_switches(tmp_path):
    from plc_idf.structured_ld import export_graph
    path, out = tmp_path / "program.ld.json", tmp_path / "out.st"
    path.write_text(json.dumps(export_graph(_SOURCE)))
    args = ["ladder", "import", str(path), "--output", str(out), "--json"]
    assert cli.main(args + ["--portable"]) == 2
    assert cli.main(args + ["--vendor", str(path)]) == 2
    assert not out.exists()


def test_editor_renames_only_label_references_and_checks_destinations():
    from plc_idf.edit_model import analyze, apply_edit
    from plc_idf.structured_ld import export_graph, import_graph

    source = _SOURCE.replace("JMP again;", "JMP (* Again: *) again;").replace(
        "LDPC: INT;", "LDPC, Again: INT;")
    model = analyze(source)
    edit = {"op": "rename_label", "network": 9, "value": "NextPass",
            "source_sha256": model["source_sha256"]}
    changed = apply_edit(source, edit)
    assert "LDPC, Again: INT;" in changed and "(* Again: *)" in changed
    assert changed.count("NextPass") == 4 and "GOTO NextPass;" in changed
    assert changed.count("JMP (* Again: *) NextPass;") == 2
    assert import_graph(export_graph(changed)) == changed
    rows = analyze(changed)["networks"]
    for i in (6, 12, 14):
        assert rows[i]["target"] == "NEXTPASS" and rows[i]["destination"] == 9
    with pytest.raises(ValueError):
        apply_edit(changed, edit)
    for op, i, value in (("redirect", 2, "Missing"), ("redirect", 0, "Again"),
                         ("redirect", 10, "Again"),  # closes the accumulator's only exit
                         ("rename_label", 9, "Finish"), ("rename_label", 9, "JMP"),
                         ("delete", 9, "")):
        with pytest.raises(ValueError):
            apply_edit(source, {"op": op, "network": i, "value": value})


def test_editor_insert_redirect_guard_and_portable_are_reeditable_offline(tmp_path, capsys):
    from plc_idf.editor import Document
    from plc_idf.open_project import check_open_project

    # Start with a valid local project. Every change below remains a draft.
    xml = tmp_path / "input.xml"
    xml.write_text(export_flow(_SOURCE)["xml"])
    root = tmp_path / "project"
    assert cli.main(["ladder", "import", str(xml), "--new-project", str(root), "--portable", "--json"]) == 0
    capsys.readouterr()
    doc = Document(root, check_open_project(root).manifest)
    before = doc.read()
    restored = doc.dispatch({"action": "import", "xml": xml.read_text()})["source"]

    def change(text, network, op, value):
        request = {"op": op, "network": network, "value": value,
                   "source_sha256": hashlib.sha256(text.encode()).hexdigest()}
        response = doc.dispatch({"action": "change", "source": text, "edit": request})
        assert response["model"]["source_sha256"] == hashlib.sha256(response["source"].encode()).hexdigest()
        return response["source"]

    draft = change(restored, 9, "rename_label", "RetrySlot")
    draft = change(draft, 12, "redirect", "Finish")
    draft = change(draft, 12, "guard", "Fast AND Trigger")
    draft = change(draft, 1, "insert", "Prepared:")
    draft = change(draft, 0, "insert", "IF Skip THEN JMP Prepared; END_IF;")
    assert "IF Fast AND Trigger THEN JMP Finish; END_IF;" in draft
    assert "IF Skip THEN JMP Prepared; END_IF;" in draft
    assert "RetrySlot:" in draft and draft.count("JMP RetrySlot;") == 2
    for n in range(2):
        drawing = doc.dispatch({"action": "export_ld", "source": draft})["xml"]
        restored = doc.dispatch({"action": "import", "xml": drawing})["source"]
        graph = doc.dispatch({"action": "analyze", "source": restored})["model"]
        rows = graph["networks"]
        assert rows[1]["kind"] == "goto" and rows[1]["destination"] == 3
        assert rows[3]["kind"] == "label" and rows[3]["target"] == "PREPARED"
        assert rows[14]["guard"].strip("() ") == "FAST AND TRIGGER"
        draft = change(restored, 1, "guard", "Trigger" if n == 0 else "Skip")
    converted = doc.dispatch({"action": "portable", "source": draft})
    assert converted["source"] == portable_source(draft)
    assert not has_jumps(converted["source"])
    assert converted["model"]["types"]["LDPC1"] == "INT"
    assert not any(n["kind"] in ("label", "goto") for n in converted["model"]["networks"])
    assert doc.read() == before
