"""Source-to-graph editing and real compilation of local drafts only."""

from itertools import product
from pathlib import Path
import json

import pytest

from plc_idf.edit_model import analyze, apply_edit
from plc_idf.ladder import evaluate_program, parse_boolean_st


EXAMPLES = Path(__file__).resolve().parents[3] / "examples/open_linux"


def example(name):
    return (EXAMPLES / name / "main.st").read_text(encoding="utf-8")


def change(source, operation, index, **options):
    return apply_edit(source, {"op": operation, "network": index, **options})


@pytest.mark.parametrize("name", ["motor", "analog_hysteresis", "counter", "boolean_ladder"])
def test_examples_are_editable_and_each_contact_selects_original_source(name):
    source = example(name)
    graph = analyze(source)
    assert not graph["warnings"] and graph["networks"]
    assert json.loads(json.dumps(graph)) == graph
    for i, n in enumerate(graph["networks"]):
        assert n["id"] == i and n["editable"]
        assert source[n["start"]:n["end"]] == n["text"]
        assert n["line"] == 1 + source.count("\n", 0, n["start"])
        for j, path in enumerate(n["paths"]):
            for k, c in enumerate(path):
                assert source[c["start"]:c["end"]].upper() == c["variable"]
                draft = change(source, "toggle", i, path=j, contact=k)
                other = analyze(draft)["networks"][i]["paths"][j][k]
                assert c["variable"] == other["variable"]
                assert c["negated"] != other["negated"]


def test_contact_edits_preserve_source_case_whitespace_comments_and_other_programs():
    source = ("PROGRAM extra VAR q: BOOL; END_VAR q := TRUE; END_PROGRAM\r\n"
              "PROGRAM MAIN\r\nVAR A, B, OUT1 : BOOL; END_VAR\r\n"
              "(* 说明 (* 注释 *) *) Out1  := a AND NOT (* leave me *) B; // next\r\n"
              "END_PROGRAM\r\n")
    updated = change(source, "toggle", 0, path=0, contact=1)
    assert updated == source.replace("NOT (*", " (*")
    assert change(source, "replace", 0, path=0, contact=0, value="B") == source.replace("a AND", "B AND")
    with pytest.raises(ValueError, match="注释"):
        change(source, "rhs", 0, value="a")


def test_only_selected_occurrence_of_shared_contact_changes():
    source = "Q := A AND (B OR C) AND NOT D;\nR := A;"
    updated = change(source, "toggle", 0, path=0, contact=0)
    assert updated.endswith("\nR := A;")
    program = parse_boolean_st(updated)
    for a, b, c, d in product((False, True), repeat=4):
        values = dict(A=a, B=b, C=c, D=d)
        assert evaluate_program(program, values) == {"Q": ((not a and b) or (a and c)) and not d, "R": a}
    # Logical minimization would otherwise prevent users from fixing mistakes.
    duplicate = "Q := A AND NOT A;"
    assert change(duplicate, "replace", 0, path=0, contact=1, value="B") == "Q := A AND B;"


def test_series_parallel_remove_and_rename():
    source = "Q := A AND B;"
    source = change(source, "series", 0, path=0, contact=0, value="C")
    assert source == "Q := A AND C AND B;"
    source = change(source, "parallel", 0, value="NOT D")
    source = change(source, "remove", 0, path=0, contact=1)
    assert source == "Q := A AND B OR NOT D;"
    source = change(source, "remove", 0, path=1, contact=0)
    assert change(source, "target", 0, value="R") == "R := A AND B;"
    with pytest.raises(ValueError, match="最后"):
        change("Q := A;", "remove", 0, path=0, contact=0)


def test_elsif_edits_do_not_copy_prior_guards_or_alias_other_arms():
    source = example("motor")
    latch = analyze(source)["networks"][3]
    assert latch["guard"] == "start_edge.Q" and latch["kind"] == "set"
    assert len(latch["paths"][0]) == 1 and len(latch["effective_paths"][0]) == 3
    modified = change(source, "guard", 3, value="START AND PERMISSIVE")
    assert modified == source.replace("ELSIF start_edge.Q", "ELSIF START AND PERMISSIVE")
    assert change(modified, "coil", 3, value="reset") == modified.replace(
        "requested := TRUE;", "requested := FALSE;")
    assert change("Q := A;", "coil", 0, value="set") == "IF A THEN Q := TRUE; END_IF;"
    assert change("Q := A;", "guard", 0, value="B") == "IF B THEN Q := A; END_IF;"


def test_comparison_and_arithmetic_assignment():
    source = example("analog_hysteresis")
    changed = change(source, "replace", 2, path=0, contact=0, value="VALUE > 82.5")
    assert changed == source.replace("VALUE >= 80.0", "(VALUE > 82.5)")
    assert change(source, "toggle", 2, path=0, contact=0) == source.replace(
        "VALUE >= 80.0", "NOT (VALUE >= 80.0)")
    counter = example("counter")
    new = change(counter, "rhs", 0, value="COUNTER + 2")
    assert new == counter.replace("COUNTER + 1", "COUNTER + 2")
    assert change(counter, "guard", 1, value="COUNTER > 2") == counter.replace(
        "(COUNTER MOD 10) = 0", "COUNTER > 2")


def test_block_pin_existing_and_new_mapping():
    source = "PROGRAM MAIN VAR t : TON; A, B : BOOL; END_VAR\nt(IN := (A OR B));\nEND_PROGRAM"
    source = change(source, "pin", 0, pin="IN", value="A")
    source = change(source, "pin", 0, pin="PT", value="T#25ms")
    source = change(source, "pin", 0, pin="Q", value="B")
    assert "t(IN := A, PT := T#25ms, Q => B);" in source
    assert change(source, "pin", 0, pin="q", value="a") == source.replace("Q => B", "Q => a")


def test_empty_program_insert_and_delete_siblings_preserve_unsupported_regions():
    empty = "PROGRAM MAIN\r\nVAR a,q : BOOL; END_VAR\r\nEND_PROGRAM"
    assert analyze(empty)["can_insert"]
    first = change(empty, "insert", -1, value="Q := A;")
    assert first == empty.replace("END_PROGRAM", "Q := A;\r\nEND_PROGRAM")
    assert change("", "insert", -1, value="Q := A;") == "Q := A;\n"
    inserted = change(first, "insert", 0, value="IF A THEN Q := FALSE; END_IF;")
    assert analyze(inserted)["networks"][1]["kind"] == "reset"
    source = ("Q := A;\nFOR i := 1 TO N DO\nIF X THEN Q := Special(X); END_IF;\nEND_FOR;\n"
              "R := unknown_array[1];\nT := A;")
    graph = analyze(source)
    assert graph["networks"][1]["kind"] == "st"
    assert not graph["networks"][1]["editable"]
    updated = change(source, "insert", 0, value="R := NOT A;")
    assert change(updated, "delete", 1) == source.replace("Q := A;", "Q := A;\n", 1)
    assert change(source, "rhs", len(graph["networks"])-1, value="B") == source.replace("T := A;", "T := B;")


def test_reordering_uses_same_scope_and_never_moves_attached_comments():
    source = "A := B;\r\n  B := C;\r\nC := D;"
    moved = change(source, "move", 0, to=2)
    assert moved == "B := C;\r\n  C := D;\r\nA := B;"
    assert change(moved, "move", 2, to=0) == source
    assert change(change(source, "down", 0), "up", 1) == source
    for text in ("A := B;\n(* Keep *) B := C;", "A := B; // keep\nB := C;",
                 "IF A THEN Q := A; ELSE R := A; END_IF;", "A := B; WHILE A DO Q := TRUE; END_WHILE;"):
        with pytest.raises(ValueError):
            change(text, "down", 0)


@pytest.mark.parametrize("operation,index,params", [
    ("pin", 4, {"pin": "PT", "value": "5"}),
    ("pin", 4, {"pin": "PT", "value": "START"}),
    ("pin", 4, {"pin": "R", "value": "TRUE"}),
    ("pin", 4, {"pin": "IN", "value": "T#25ms"}),
    ("pin", 4, {"pin": "IN", "value": "FALSE, PT := T#30ms"}),
    ("rhs", 5, {"value": "NO_SUCH_TAG"}),
    ("rhs", 5, {"value": "1"}),
    ("guard", 3, {"value": "TRUE THEN MOTOR := FALSE; END_IF; IF FAULT"}),
    ("target", 5, {"value": "START_EDGE"}),
    ("target", 5, {"value": "X := TRUE; MOTOR"}),
    ("parallel", 1, {"value": "START // comment"}),
    ("replace", 5, {"path": 0, "contact": 0, "value": "(* comment *) TRUE"}),
    ("insert", 5, {"value": "MOTOR := TRUE; STARTING := FALSE;"}),
    ("insert", 5, {"value": "WHILE START DO MOTOR := TRUE; END_WHILE;"}),
    ("insert", 5, {"value": "startup_delay(IN := TRUE, PT := 42);"}),
    ("delete", 2, {}),
    ("move", 1, {"to": 4}),
    ("toggle", 5, {"path": -1, "contact": 0}),
    ("toggle", 5, {"path": 0, "contact": True}),
    ("move", True, {"to": 2}),
    ("target", 5, {"value": "MOTOR", "source_sha256": "a"*64}),
])
def test_invalid_or_ambiguous_edits_fail_before_returning_text(operation, index, params):
    with pytest.raises(ValueError):
        change(example("motor"), operation, index, **params)


def test_readonly_names_and_parse_limits():
    source = "VAR_INPUT sensor: BOOL; END_VAR VAR CONSTANT keep: BOOL := TRUE; END_VAR VAR out1:BOOL; END_VAR out1 := sensor;"
    assert analyze(source)["writable"] == ["OUT1"]
    for value in ("keep", "sensor"):
        with pytest.raises(ValueError):
            change(source, "target", 0, value=value)
    for broken in ("IF TRUE THEN Q := TRUE;", "Q := B;" * 129, "(*" * 66000):
        model = analyze(broken)
        assert model["warnings"] and not model["can_insert"]
        with pytest.raises(ValueError):
            change(broken, "insert", -1, value="Q := A;")


@pytest.mark.parametrize("name,edits", [
    ("motor", [("pin", 4, {"pin": "PT", "value": "T#80ms"}),
               ("toggle", 5, {"path": 0, "contact": 0}),
               ("insert", 6, {"value": "IF STOP THEN STARTING := FALSE; END_IF;"})]),
    ("counter", [("rhs", 0, {"value": "COUNTER + 2"}), ("guard", 1, {"value": "(COUNTER MOD 5) = 0"})]),
    ("analog_hysteresis", [("replace", 2, {"path": 0, "contact": 0, "value": "VALUE >= 85.0"})]),
])
def test_real_compiler_accepts_local_graph_edits(name, edits, real_toolchain, tmp_path):
    from plc_idf.backends.open_linux import OpenLinuxBackend

    source = example(name)
    for op, index, params in edits:
        source = change(source, op, index, **params)
    path = tmp_path / "edited.st"
    path.write_text(source, encoding="utf-8")
    manifest = EXAMPLES / name / "plcidf.json"
    signals = json.loads(manifest.read_text())["signals"] if manifest.is_file() else None
    result = OpenLinuxBackend(real_toolchain, tmp_path / "state").build(
        path, tmp_path / "build", signals=signals)
    assert result["ok"], result
    assert result["source_sha256"] == analyze(source)["source_sha256"]


def test_supply_paths_include_only_entry_conditions_and_mark_overwritten_contacts():
    source = ("IF A THEN Q := TRUE; ELSIF B THEN X := C; ELSE R := FALSE; END_IF;\n"
              "IF FLAGS THEN FLAGS := FALSE; Y := C; END_IF;\nZ := NOT Z;")
    first, middle, last, reset, after, feedback = analyze(source)["networks"]
    assert first["supply_paths"] == [[]]
    assert middle["supply_paths"] == [[{"variable": "A", "negated": True},
                                      {"variable": "B", "negated": False}]]
    assert middle["paths"][0][0]["variable"] == "C"
    assert last["supply_paths"] == [[{"variable": "A", "negated": True},
                                    {"variable": "B", "negated": True}]]
    assert last["paths"] == [[]]
    assert reset["paths"][0][0]["before_write"]
    assert after["supply_paths"][0][0]["before_write"]
    assert feedback["paths"][0][0]["before_write"]
    motor = analyze(example("motor"))["networks"][3]
    assert motor["supply_paths"] == [[{"variable": "STOP", "negated": True},
                                     {"variable": "FAULTED", "negated": True}]]


def test_type_consistency_and_preserving_unaffected_spelling():
    with pytest.raises(ValueError, match="比较"):
        change(example("motor"), "guard", 3, value="START >= 3.5")
    assert change("Q := a   AND b AND c;", "remove", 0, path=0, contact=1) == "Q := a   AND c;"
    assert change("Q := NOT NOT A AND B;", "remove", 0, path=0, contact=0) == "Q := B;"
    assert change("Q := A XOR B;", "toggle", 0, path=0, contact=0) == (
        "Q := NOT A AND NOT B OR NOT A AND B;")


COMPOSITE = """(* GRAPH fixture: 20 ms, local nonretained booleans, no physical addresses.
   The gate passes its enable bit to an output on each call. *)
TYPE
   Flags : STRUCT
      Ready : BOOL;
      Count : INT;
   END_STRUCT;
END_TYPE

FUNCTION_BLOCK LocalGate
VAR_INPUT
    Armed : BOOL;
END_VAR
VAR_OUTPUT
    Lamp : BOOL;
END_VAR
Lamp := Armed;
END_FUNCTION_BLOCK

PROGRAM MAIN
VAR
    bits : ARRAY [-1..1] OF BOOL;
    item : Flags;
    other : Flags;
    gate : LocalGate;
    start : BOOL := FALSE;
    done : BOOL := FALSE;
END_VAR
item.Ready := start;
gate(Armed := item.Ready, Lamp => bits[ 0 ]);
bits[ -1 ] := gate.Lamp AND bits[0];
done := bits[-1];
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""


def _composite_edit():
    source = change(COMPOSITE, "pin", 1, pin="Armed", value="other.Ready")
    source = change(source, "pin", 1, pin="Lamp", value="bits[ 1 ]")
    source = change(source, "target", 2, value="other.Ready")
    source = change(source, "rhs", 3, value="gate.Lamp OR bits[-1]")
    return source


def test_custom_block_and_static_leaves_keep_exact_ranges_and_declared_types():
    graph = analyze(COMPOSITE)
    assert not graph["warnings"]
    assert {"ITEM.READY", "BITS[-1]", "BITS[1]"} <= set(graph["writable"])
    assert not {"ITEM", "BITS", "GATE", "GATE.LAMP"}.intersection(graph["writable"])
    assert _composite_edit() == (COMPOSITE
        .replace("Armed := item.Ready, Lamp => bits[ 0 ]", "Armed := other.Ready, Lamp => bits[ 1 ]")
        .replace("bits[ -1 ] :=", "other.Ready :=")
        .replace("done := bits[-1]", "done := gate.Lamp OR bits[-1]"))
    for value in ("bits[2]", "gate.Lamp", "item.Count", "bits[start]", "other"):
        with pytest.raises(ValueError):
            change(COMPOSITE, "target", 2, value=value)


def test_real_compiler_accepts_edited_array_struct_and_custom_block(real_toolchain, tmp_path):
    from plc_idf.backends.open_linux import OpenLinuxBackend

    path = tmp_path / "draft.st"
    path.write_text(_composite_edit(), encoding="utf-8")
    result = OpenLinuxBackend(real_toolchain, tmp_path / "state").build(
        path, tmp_path / "build", signals={"inputs": {"START": "BOOL"}, "outputs": {"DONE": "BOOL"}})
    assert result["ok"], result
