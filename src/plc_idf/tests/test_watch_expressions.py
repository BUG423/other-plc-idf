"""Expression graph boundaries and edited drafts on the local MatIEC host."""

from __future__ import annotations

import json

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.edit_model import analyze, apply_edit
from plc_idf.tests.test_scan_trace import CONFIG
from plc_idf.watch_logic import logic_model


_SOURCE = """(* 20 ms host fixture. PICK selects slot 0 or 1. GO and VAL vary by frame.
BADGE and OUT_VAL mirror computed states. Unitless, non-retained, zero initial values. *)
TYPE
  ITEM : STRUCT
    ACTIVE: BOOL;
    NUM: REAL;
  END_STRUCT;
  BANK : ARRAY[0..1] OF ITEM;
END_TYPE
PROGRAM MAIN
VAR
    TABLE1: BANK;
    IDX: INT := 0;
    PICK, GO, BADGE : BOOL := FALSE;
    VAL, OUT_VAL: REAL := 0.0;
    EDGE1: R_TRIG;
END_VAR
IDX := SEL(PICK, 0, 1);
TABLE1[IDX].ACTIVE := GO;
TABLE1[IDX].NUM := LIMIT(0.0, ABS(VAL * 2.0) + MAX(VAL, 1.0), 50.0);
EDGE1(TABLE1[IDX].ACTIVE);
BADGE := NOT (PICK XOR GO) AND (MAX(TABLE1[IDX].NUM, 2.0) > 3.0);
OUT_VAL := TABLE1[IDX].NUM;
""" + CONFIG

_PREFIX = """PROGRAM MAIN
VAR
    v, x: REAL;
    i, j: INT;
    a, b, y: BOOL;
    bits: ARRAY[-1..1] OF BOOL;
    grid: ARRAY[1..2, -1..1] OF INT;
    delay: TON;
    mask: WORD;
END_VAR
"""


def _graph(body):
    return logic_model(_PREFIX + body + "\nEND_PROGRAM", dynamic=True)


def _edit(source, index, operation, value, **fields):
    return apply_edit(source, {"network": index, "op": operation, "value": value, **fields})


def test_dynamic_access_is_opt_in_for_legacy_observers_and_bound_for_editing():
    assert logic_model(_SOURCE)["networks"][1]["kind"] == "st"
    for model in (logic_model(_SOURCE, dynamic=True), analyze(_SOURCE)):
        assert not model["warnings"]
        assert json.loads(json.dumps(model)) == model
        selected, active, value, call, badge, output = model["networks"]
        assert selected["expression"] == "SEL(PICK, 0, 1)"
        assert active["target"] == "TABLE1[IDX].ACTIVE" and active["dynamic_target"]
        assert active["paths"][0][0]["variable"] == "GO"
        assert "before_write" not in active["paths"][0][0]
        assert value["dynamic_target"] and value["kind"] == "move"
        assert call["pins"] == {"CLK": "TABLE1[IDX].ACTIVE"} and call["positional"]
        assert _SOURCE[slice(*call["pin_ranges"]["CLK"])] == "TABLE1[IDX].ACTIVE"
        assert len(badge["paths"]) == 2
        for path in badge["paths"]:
            assert path[-1]["unobserved"] and path[-1]["op"] == ">"
            assert path[-1]["left"] == "MAX(TABLE1[IDX].NUM, 2.0)"
        assert output["expression"] == "TABLE1[IDX].NUM"
        assert model["references"][output["line"] - 1] == ["OUT_VAL", "IDX"]
    assert all(network["editable"] for network in analyze(_SOURCE)["networks"])


def test_dynamic_aliases_cannot_be_proved_from_scan_end_or_cancel_in_a_path():
    graph = _graph("""a := bits[-1] AND b;
bits[i] := b;
y := bits[j] AND NOT bits[j];""")
    first, store, test = graph["networks"]
    assert not graph["warnings"]
    assert first["paths"][0][0]["before_write"]
    assert "before_write" not in first["paths"][0][1]
    assert store["dynamic_target"]
    path, = test["paths"]
    assert [c["negated"] for c in path] == [False, True]
    assert all(c["unobserved"] for c in path)


def test_mixed_static_dynamic_nested_indices_and_positional_timer_edits():
    source = _PREFIX + """grid[1, i] := grid[2, MAX(-1, j MOD 2)];
y := bits[grid[1, i]];
delay(y AND bits[ i ], T#20ms);
END_PROGRAM"""
    move, coil, timer = analyze(source)["networks"]
    assert move["dynamic_target"] and coil["paths"][0][0]["unobserved"]
    assert timer["inputs"] == ["IN", "PT"] and timer["positional"]
    assert _edit(source, 2, "pin", "T#60ms", pin="PT") == source.replace("T#20ms", "T#60ms")
    assert _edit(source, 2, "pin", "a", pin="IN") == source.replace("y AND bits[ i ]", "a")
    assert _edit(source, 0, "target", "grid[2, j]") == source.replace("grid[1, i]", "grid[2, j]", 1)
    with pytest.raises(ValueError):
        _edit(source, 2, "pin", "b", pin="Q")


def test_named_block_mappings_preserve_other_arguments_and_source_comments():
    source = _PREFIX + """delay(IN := SEL(a, b, bits[i]), PT := T#40ms, Q => bits[ i ]);
END_PROGRAM"""
    block, = analyze(source)["networks"]
    assert block["dynamic_target"] and not block["positional"]
    assert block["outputs"] == {"Q": "BITS[ I ]"}
    assert _edit(source, 0, "pin", "bits[j]", pin="Q") == source.replace("bits[ i ]", "bits[j]")
    protected = source.replace("SEL(a", "SEL((* retained *) a")
    with pytest.raises(ValueError, match="注释"):
        _edit(protected, 0, "pin", "b", pin="IN")


@pytest.mark.parametrize("body", [
    "x := MIN(ABS(v), SQRT(MAX(v, 0.0)));",
    "x := LIMIT(-2.0, SIN(v) + COS(v) * 2.0, 2.0);",
    "x := LIMIT(MX := 1.0, MN := -1.0, IN := ABS(IN := v));",
    "x := (v ** 2) / MAX(ABS(v), 0.1);",
    "y := (i + 1) MOD 2 = 1;",
    "x := INT_TO_REAL(i + MAX(j, 0));",
    "i := REAL_TO_INT(SQRT(ABS(v)));",
    "i := MUX(j, 5, 10, 25);",
    "mask := ROL(mask, 1) XOR NOT mask;",
    "mask := WORD#16#FF_FF AND 16#00FF;",
    "i := INT#-30 + 2#1001 + 8#10;",
    "y := GE(ABS(v), 1.0) XOR NOT (a OR b);",
    "delay(IN := SEL(a, b, bits[i]), PT := T#50ms);",
])
def test_standard_functions_and_operator_groups_are_source_linked(body):
    model = _graph(body)
    assert not model["warnings"]
    network, = model["networks"]
    assert network["kind"] != "st" and network["text"] == body
    assert analyze(_PREFIX + body + "\nEND_PROGRAM")["networks"][0]["editable"]


@pytest.mark.parametrize("body", [
    "x := ALARM(v);", "x := ABS(v, v);", "x := MIN(a, v);", "x := SQRT(i);",
    "x := LIMIT(x, v);", "y := SEL(i, a, b);", "x := INT_TO_REAL(v);",
    "x := LIMIT(MN := 0.0, IN := v, IN := x);", "x := ABS(EN := a, IN := v);",
    "i := INT#32768;", "i := INT#1.5;", "mask := WORD#16#10000;",
    "y := bits[v];", "y := bits[a];", "y := bits[unknown];", "y := bits[1, i];",
    "i := grid[i, 2];", "i := grid[i, -2];", "i := grid[i];",
    "y := bits[Custom(i)];", "y := bits[i].field;", "i := bits[i];",
    "delay(a, b);", "delay(IN := a, T#10ms);", "delay(a, T#10ms, b);",
    "x := " + "ABS(" * 40 + "v" + ")" * 40 + ";",
    "i := MAX(" + "1," * 40 + "1);",
])
def test_unknown_or_unproven_operands_remain_unmodified_st(body):
    graph = _graph(body)
    item, = graph["networks"]
    assert graph["warnings"] and item["kind"] == "st" and item["text"] == body


def test_rewrites_cannot_add_or_duplicate_unproven_calls():
    source = _PREFIX + "y := a XOR GE(v, 1.0);\nEND_PROGRAM"
    with pytest.raises(ValueError):
        _edit(source, 0, "toggle", "", contact=0, path=0)
    for expr in ("bits[Effect(i)]", "Custom(v)", "GT(a, v)", "bits[1.5]"):
        with pytest.raises(ValueError):
            _edit(source, 0, "rhs", expr)
    shadow = "FUNCTION GE : BOOL VAR_INPUT x: REAL; END_VAR GE := TRUE; END_FUNCTION\n" + source
    assert analyze(shadow)["networks"][0]["kind"] == "st"
    raw = _PREFIX + "y := Effect(a);\nb := a;\nEND_PROGRAM"
    assert _edit(raw, 1, "rhs", "NOT a") == raw.replace("b := a;", "b := NOT a;")


def test_real_equivalent_structured_edits_preserve_scan_values_and_order(real_toolchain, tmp_path):
    draft = _edit(_SOURCE, 0, "rhs", "BOOL_TO_INT(PICK)")
    draft = _edit(draft, 1, "target", "TABLE1[IDX MOD 2].ACTIVE")
    draft = _edit(draft, 2, "rhs", "MIN(50.0, MAX(0.0, ABS(IN := VAL * 2.0) + MAX(VAL, 1.0)))")
    draft = _edit(draft, 3, "pin", "TABLE1[IDX + 0].ACTIVE", pin="CLK")
    draft = _edit(draft, 5, "rhs", "TABLE1[(IDX)].NUM")
    assert draft.count("EDGE1(") == 1
    assert "BADGE := NOT (PICK XOR GO)" in draft
    signals = {"inputs": {"GO": "BOOL", "PICK": "BOOL", "VAL": "REAL"},
               "outputs": {"BADGE": "BOOL", "OUT_VAL": "REAL"}}
    frames = [{"GO": True, "PICK": True, "VAL": 5.0}, {"VAL": -1.0},
              {"GO": False, "PICK": False, "VAL": 100.0}, {"PICK": True, "VAL": 0.0}]
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")

    def run(text):
        path = tmp_path / "main.st"
        path.write_text(text, encoding="utf-8")
        built = backend.build(path, tmp_path / "builds", signals=signals, trace=True)
        assert built["ok"], built.get("diagnostics")
        deployed = backend.deploy(built["manifest_path"], execute=True)
        replay = backend.replay(deployed["manifest_path"], frames)
        assert replay["ok"], replay
        return replay["samples"]

    baseline, edited = run(_SOURCE), run(draft)
    assert len(baseline) == len(edited) == len(frames)
    for original, updated in zip(baseline, edited, strict=True):
        assert original["values"] == updated["values"]
        assert original["watch"] == updated["watch"]
        assert original["trace"] == updated["trace"]
        slot = f"TABLE1[{int(updated['values']['PICK'])}]"
        assert [e["target"] for e in updated["trace"]] == [
            "IDX", slot + ".ACTIVE", slot + ".NUM", "EDGE1", "BADGE", slot + ".NUM", "OUT_VAL"]
        assert [e["kind"] for e in updated["trace"]] == [
            "assign", "assign", "assign", "call", "assign", "read", "assign"]
        assert updated["trace"][5]["values"] == {slot + ".NUM": updated["values"]["OUT_VAL"]}
