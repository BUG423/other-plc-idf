"""Instance-specific views and shared FB edits, with no device operations."""

import hashlib
import json

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.edit_model import analyze, apply_edit
from plc_idf.edit_units import analyze_unit, apply_unit_edit
from plc_idf.tests.test_scan_trace import COMPOSITES


_TOGGLE = {"op": "toggle", "network": 1, "path": 0, "contact": 0}


def _edit(source, unit, operation):
    return apply_unit_edit(source, {**operation, "source_sha256": analyze_unit(source, unit)["source_sha256"]},
                           unit)


@pytest.mark.parametrize("source", [COMPOSITES, "Q := A;", "", "IF TRUE THEN A := FALSE;"])
def test_default_editor_behavior_is_unchanged(source):
    graph = analyze_unit(source)
    assert graph.pop("unit") == ""
    graph.pop("units")
    assert graph == analyze(source)
    if graph["networks"]:
        first = {"op": "rhs", "network": 0, "value": "12" if source == COMPOSITES else "B"}
        assert apply_unit_edit(source, first) == apply_edit(source, first)


def test_typed_instance_paths_select_siblings_and_keep_absolute_source_spans():
    graph = analyze_unit(COMPOSITES)
    units = {u["id"]: u for u in graph["units"]}
    assert units == {
        "": {"id": "", "name": "MAIN", "prefix": "", "line": 28, "end_line": 51},
        "WRAP": {"id": "WRAP", "name": "WRAPPER", "prefix": "WRAP.", "line": 20, "end_line": 26},
        "SECOND": {"id": "SECOND", "name": "WRAPPER", "prefix": "SECOND.", "line": 20, "end_line": 26},
        "WRAP.EMBED": {"id": "WRAP.EMBED", "name": "CHILD", "prefix": "WRAP.EMBED.",
                       "line": 13, "end_line": 19},
        "SECOND.EMBED": {"id": "SECOND.EMBED", "name": "CHILD", "prefix": "SECOND.EMBED.",
                         "line": 13, "end_line": 19},
    }
    for name in ("WRAP.EMBED", "SECOND.EMBED"):
        child = analyze_unit(COMPOSITES, name.lower())
        assert child["unit"] == name and child["units"] == graph["units"]
        assert json.loads(json.dumps(child)) == child
        assert child["source_sha256"] == hashlib.sha256(COMPOSITES.encode()).hexdigest()
        assert child["types"] == {"TRIGGER": "BOOL", "ANS": "BOOL", "EDGE": "R_TRIG"}
        assert child["writable"] == ["ANS"]
        edge, answer = child["networks"]
        assert COMPOSITES[slice(*edge["pin_ranges"]["CLK"])] == "Trigger"
        contact, = answer["paths"][0]
        assert contact["variable"] == COMPOSITES[contact["start"]:contact["end"]] == "EDGE.Q"
        assert child["references"][answer["line"] - 1] == [name + ".ANS", name + ".EDGE.Q"]
        assert all(ref.startswith(name + ".") for row in child["references"] for ref in row)
        assert len(child["references"]) == len(COMPOSITES.split("\n"))
    wrapper = analyze_unit(COMPOSITES, "WRAP")
    assert wrapper["types"]["EMBED"] == "CHILD"
    assert wrapper["networks"][0]["block"] == "CHILD"
    assert wrapper["references"][17] == ["WRAP.EMBED.ANS", "WRAP.EMBED.EDGE.Q"]


def test_shared_edit_preserves_other_units_comments_declarations_and_crlf():
    prefix = """(* 中文标记 PROGRAM MAIN FUNCTION_BLOCK CHILD *)
PROGRAM PREVIOUS VAR ANS : BOOL; END_VAR ANS := TRUE; END_PROGRAM
"""
    source = (prefix + COMPOSITES.replace("ANS := EDGE.Q;", "ANS := EDGE.Q; // 触发")
              .replace("GO: BOOL := FALSE;", "GO, ANS: BOOL := FALSE;")).replace("\n", "\r\n")
    expected = source.replace("ANS := EDGE.Q;", "ANS := NOT EDGE.Q;")
    for unit in ("WRAP.EMBED", "SECOND.EMBED"):
        graph = analyze_unit(source, unit)
        assert graph["unit"] == unit
        item = graph["networks"][1]
        assert source[item["start"]:item["end"]] == item["text"] == "ANS := EDGE.Q;"
        assert source.count("\n", 0, item["start"]) + 1 == item["line"]
        assert _edit(source, unit, _TOGGLE) == expected
    assert _edit(source, "SECOND", {"op": "pin", "network": 0, "pin": "Trigger", "value": "NOT OK"}) == (
        source.replace("EMBED(Trigger:=OK);", "EMBED(Trigger:=NOT OK);"))


def test_only_declared_local_operands_and_matching_complete_draft_hash_are_accepted():
    unit = "WRAP.EMBED"
    graph = analyze_unit(COMPOSITES, unit)
    with pytest.raises(ValueError):
        apply_unit_edit(COMPOSITES, _TOGGLE, unit)
    changed_elsewhere = COMPOSITES.replace("GO: BOOL", "GO : BOOL")
    with pytest.raises(ValueError, match="源码已变化"):
        apply_unit_edit(changed_elsewhere, {**_TOGGLE, "source_sha256": graph["source_sha256"]}, unit)
    for op, value in (("target", "TRIGGER"), ("rhs", "GO"), ("rhs", "WRAP.OUT_OK"),
                      ("insert", "END_FUNCTION_BLOCK;"), ("rhs", "TRUE; END_FUNCTION_BLOCK")):
        with pytest.raises(ValueError):
            _edit(COMPOSITES, unit, {"op": op, "network": 1, "value": value})


def test_inserting_a_line_keeps_binding_and_recomputes_the_shared_unit_ranges():
    name = "WRAP.EMBED"
    added = _edit(COMPOSITES, name, {"op": "insert", "network": 0, "value": "ANS := FALSE;"})
    assert added == COMPOSITES.replace("ANS := EDGE.Q;", "ANS := FALSE;\nANS := EDGE.Q;")
    graph = analyze_unit(added, name)
    units = {u["id"]: u for u in graph["units"]}
    assert units[name]["end_line"] == units["SECOND.EMBED"]["end_line"] == 20
    assert units[""]["line"] == 29 and units[""]["end_line"] == 52
    assert graph["networks"][2]["line"] == 19
    deleted = _edit(added, name, {"op": "delete", "network": 1})
    assert deleted == added.replace("ANS := FALSE;", "")


@pytest.mark.parametrize("unit", ["CHILD", "MAIN", "WRAP.EMBED.EDGE", "WRAP.OUT_OK", "WRAP.BAD",
                                   "WRAP.EMBED.", "SECOND[1]", "WRAP; END_PROGRAM", None, 1])
def test_unresolved_or_unsupported_selection_never_reverts_to_another_unit(unit):
    with pytest.raises(ValueError):
        analyze_unit(COMPOSITES, unit)
    with pytest.raises(ValueError):
        apply_unit_edit(COMPOSITES, {**_TOGGLE, "source_sha256": analyze_unit(COMPOSITES)["source_sha256"]}, unit)


def test_function_ids_are_distinct_from_instances_and_unsupported_declarations_are_not_units():
    source = """FUNCTION F : BOOL
VAR_INPUT A: BOOL; END_VAR F := A;
END_FUNCTION
FUNCTION_BLOCK Unused
VAR_INPUT A: BOOL; END_VAR VAR_OUTPUT B: BOOL; END_VAR B := A;
END_FUNCTION_BLOCK
FUNCTION_BLOCK Mutable
VAR_IN_OUT C: BOOL; END_VAR C := NOT C;
END_FUNCTION_BLOCK
PROGRAM MAIN
VAR M: Mutable; A: BOOL; END_VAR
A := F(A);
END_PROGRAM"""
    result = analyze_unit(source)
    assert [unit["id"] for unit in result["units"]] == ["", "@F"]
    assert analyze_unit(source, "@F")["networks"][0]["target"] == "F"
    for path in ("F", "M", "UNUSED"):
        with pytest.raises(ValueError):
            analyze_unit(source, path)


def test_editor_dispatch_keeps_selected_unit_and_does_not_persist_a_draft(tmp_path):
    from plc_idf.editor import Document
    from plc_idf.open_project import create_open_project

    root = tmp_path / "example"
    manifest = create_open_project(root, template="motor").manifest
    document = Document(root, manifest)
    original = (root / "main.st").read_bytes()
    draft = {"source": COMPOSITES, "unit": "SECOND.EMBED"}
    graph = document.dispatch({"action": "analyze", **draft})["model"]
    action = {**_TOGGLE, "source_sha256": graph["source_sha256"]}
    changed = document.dispatch({"action": "change", **draft, "edit": action})
    assert changed["model"]["unit"] == draft["unit"]
    assert changed["source"] == COMPOSITES.replace("ANS := EDGE.Q;", "ANS := NOT EDGE.Q;")
    assert (root / "main.st").read_bytes() == original
    with pytest.raises(ValueError):
        document.dispatch({"action": "change", **draft, "source": changed["source"], "edit": action})


def test_real_matiec_replay_distinguishes_instances_and_applies_shared_change(tmp_path, real_toolchain):
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    selected = "SECOND.EMBED"
    edited = _edit(COMPOSITES, selected, _TOGGLE)
    assert edited == COMPOSITES.replace("ANS := EDGE.Q;", "ANS := NOT EDGE.Q;")

    def run(text):
        graph = analyze_unit(text, selected)
        path = tmp_path / "main.st"
        path.write_text(text, encoding="utf-8")
        signals = {"inputs": {"GO": "BOOL"}, "outputs": {"MOTOR": "BOOL"}}
        result = backend.build(path, tmp_path / "builds", signals=signals, trace=True)
        assert result["ok"], result.get("diagnostics")
        assert result["source_sha256"] == graph["source_sha256"]
        deployment = backend.deploy(result["manifest_path"], execute=True)
        replay = backend.replay(deployment["manifest_path"], [{"GO": True}, {"GO": False}])
        assert replay["ok"], replay
        for scan in replay["samples"]:
            line = graph["networks"][1]["line"]
            keys = graph["references"][line - 1]
            assert keys == [selected + ".ANS", selected + ".EDGE.Q"]
            observed = [e for e in scan["trace"] if e["line"] == line and e["target"] == keys[0]]
            assert len(observed) == 1 and observed[0]["values"][keys[0]] == scan["watch"][keys[0]]
        return replay["samples"]

    before, after = run(COMPOSITES), run(edited)
    assert before[0]["watch"]["WRAP.EMBED.ANS"] is True
    assert before[0]["watch"]["SECOND.EMBED.ANS"] is False
    for previous, updated in zip(before, after, strict=True):
        for path in ("WRAP.EMBED", "SECOND.EMBED"):
            assert previous["watch"][path + ".EDGE.Q"] == updated["watch"][path + ".EDGE.Q"]
            assert previous["watch"][path + ".ANS"] != updated["watch"][path + ".ANS"]
        assert previous["values"]["MOTOR"] != updated["values"]["MOTOR"]
