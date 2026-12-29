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


CONTROL = """(* Local 20 ms task. Non-retained integer counts start at zero.
   Mode selects the loop, cut stops the for-loop before the second addition.
   The default branch returns before incrementing the total by ten. *)
PROGRAM MAIN
VAR
    mode : INT := 0;
    cut : BOOL := FALSE;
    total, idx : INT := 0;
END_VAR
total := 0;
CASE mode OF
    1, 3..5:
        FOR idx := 1 TO 3 DO
            IF cut AND idx = 2 THEN
                EXIT;
            END_IF;
            total := total + idx;
        END_FOR;
    -2:
        WHILE total < 2 DO
            total := total + 1;
        END_WHILE;
    7:
        REPEAT
            total := total + 1;
        UNTIL total >= 3 END_REPEAT;
    ELSE
        total := -1;
        RETURN;
END_CASE;
total := total + 10;
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""


def test_nested_control_regions_preserve_source_order_and_explicit_unknown_paths():
    source = CONTROL.replace("\n", "\r\n")
    graph = analyze(source)
    assert not graph["warnings"]
    assert json.loads(json.dumps(graph)) == graph
    nodes = graph["networks"]
    assert [n["kind"] for n in nodes] == ["move", "jump", "move", "move", "move", "move", "jump", "move"]
    assert [n["flow_unknown"] for n in nodes] == [False, True, True, True, True, False, False, True]
    assert [c["kind"] for c in nodes[1]["controls"]] == ["CASE", "FOR", "IF"]
    assert nodes[1]["guard"] == "cut AND idx = 2"
    assert nodes[1]["jump_options"] == ["RETURN", "EXIT"]
    assert nodes[6]["jump_options"] == ["RETURN"]
    for n in nodes:
        if n["flow_unknown"]:
            assert n["supply_paths"] is None and n["effective_paths"] is None
        assert source[n["start"]:n["end"]] == n["text"]
        for c in n["controls"]:
            assert c["start"] <= n["start"] < n["end"] <= c["end"]
            for item in [c, *c["fields"]]:
                assert item["line"] == source.count("\n", 0, item["start"]) + 1
                assert item["end_line"] == source.count("\n", 0, item["end"]) + 1
            for f in c["fields"]:
                assert f.get("implicit") or source[f["start"]:f["end"]] == f["value"]


@pytest.mark.parametrize("index,level,field,value,before,after", [
    (5, 0, "selector", "mode + 1", "CASE mode OF", "CASE mode + 1 OF"),
    (2, 0, "labels", "1..5", "1, 3..5:", "1..5:"),
    (1, 1, "from", "-1", "idx := 1", "idx := -1"),
    (2, 1, "to", "mode", "TO 3", "TO mode"),
    (2, 1, "by", "2", "TO 3 DO", "TO 3 BY 2 DO"),
    (1, 2, "condition", "NOT cut", "cut AND idx = 2", "NOT cut"),
    (3, 1, "condition", "total < 5", "total < 2", "total < 5"),
    (4, 1, "condition", "total >= 4", "total >= 3", "total >= 4"),
])
def test_control_edit_changes_only_selected_header(index, level, field, value, before, after):
    assert change(CONTROL, "control", index, level=level, field=field, value=value) == (
        CONTROL.replace(before, after))


def test_case_selection_handles_ranges_negative_values_and_else_exclusions():
    import operator

    source = "CASE mode OF -2, 0..2: q := TRUE; 4: q := FALSE; ELSE q := x; END_CASE;"
    first, second, rest = analyze(source)["networks"]
    comparisons = {"=": operator.eq, ">": operator.gt, "<": operator.lt,
                   ">=": operator.ge, "<=": operator.le}
    for mode in range(-5, 10):
        for n, expected in [(first, mode in (-2, 0, 1, 2)), (second, mode == 4),
                            (rest, mode not in (-2, 0, 1, 2, 4))]:
            paths = n["supply_paths"]
            assert all(c["left"] == "MODE" and not c["negated"] for p in paths for c in p)
            assert any(all(comparisons[c["op"]](mode, int(c["right"])) for c in p)
                       for p in paths) == expected
    changed = source.replace("q := TRUE;", "mode := 7; q := TRUE;")
    assert analyze(changed)["networks"][1]["supply_paths"][0][0]["before_write"]


def test_exits_and_returns_cannot_be_reordered_or_cross_scopes():
    loop = "WHILE x DO q := a; r := b; END_WHILE;"
    edited = change(loop, "insert", 1, value="IF x THEN EXIT; END_IF;")
    jump = analyze(edited)["networks"][2]
    assert jump["target"] == "EXIT" and not jump["can_insert"] and not jump["can_delete"]
    assert change(edited, "jump", 2, value="RETURN") == edited.replace("EXIT", "RETURN")
    added = change(loop, "insert", 1, value="EXIT;")
    assert change(added, "delete", 2) == loop.replace(" END_WHILE", "\n END_WHILE")
    assert change(loop, "down", 0) == loop.replace("q := a; r := b;", "r := b; q := a;")
    for op, i, opts in [("down", 1, {}), ("up", 2, {}), ("insert", 2, {"value": "q := x;"})]:
        with pytest.raises(ValueError):
            change(added, op, i, **opts)
    with pytest.raises(ValueError):
        change("q := x;", "insert", 0, value="EXIT;")
    with pytest.raises(ValueError):
        change("RETURN;", "jump", 0, value="EXIT")
    assert change("", "insert", -1, value="RETURN;") == "RETURN;\n"


@pytest.mark.parametrize("level,field,value", [
    (0, "labels", "2..1"), (0, "labels", "2..3, 3"), (0, "labels", "3, -2"),
    (0, "labels", "9: total := 42"), (0, "labels", "65535"), (0, "selector", "cut"),
    (0, "selector", "missing"), (1, "from", "2.5"), (1, "to", "32768"),
    (1, "by", "(0)"), (1, "by", "FALSE"), (1, "counter", "total"),
    (2, "condition", "idx"), (2, "condition", "cut THEN RETURN"),
    (-1, "labels", "0"), (True, "labels", "0"),
])
def test_invalid_controls_never_return_a_candidate(level, field, value):
    with pytest.raises(ValueError):
        change(CONTROL, "control", 1, level=level, field=field, value=value)


def test_headers_and_opaque_statements_keep_source_tokens_and_comments():
    source = ("CASE mode OF\n1, (* special *) 3: q := unknown(x); r := b;\n"
              "ELSE IF vendor(x) THEN s := t; END_IF; END_CASE;")
    first, second, third = analyze(source)["networks"]
    assert first["kind"] == "st" and source[first["start"]:first["end"]] == "q := unknown(x);"
    assert not first["controls"][0]["fields"][1]["editable"]
    with pytest.raises(ValueError):
        change(source, "control", 1, level=0, field="labels", value="1")
    assert change(source, "control", 0, level=0, field="selector", value="other") == (
        source.replace("mode", "other"))
    assert second["editable"] and third["editable"] and third["flow_unknown"]
    assert not third["controls"][1]["fields"][0]["editable"]
    assert change(source, "rhs", 2, value="NOT t") == source.replace("s := t", "s := NOT t")
    for op, opts in [("target", {"value": "idx"}), ("insert", {"value": "idx := 4;"})]:
        with pytest.raises(ValueError):
            change(CONTROL, op, 2, **opts)


def test_dynamic_calls_and_positional_pin_replacement_preserve_evaluation_count():
    source = ("PROGRAM MAIN VAR bits: ARRAY[1..5] OF BOOL; i:INT; flag:BOOL; "
              "data: REAL; timer:TON; END_VAR bits[i] := flag; "
              "flag := bits[i+1] XOR NOT (ABS(MAX(data,3.2)) > 1.0); "
              "timer(bits[i], T#20ms); END_PROGRAM")
    graph = analyze(source)
    assert not graph["warnings"]
    assert graph["networks"][0]["dynamic_target"]
    assert graph["networks"][2]["positional"]
    assert change(source, "pin", 2, pin="PT", value="T#10ms") == source.replace("T#20ms", "T#10ms")
    assert change(source, "target", 0, value="bits[i+1]") == source.replace("bits[i] :=", "bits[i+1] :=")
    with pytest.raises(ValueError, match="重复求值"):
        change(source, "toggle", 1, path=0, contact=0)
    with pytest.raises(ValueError, match="位置参数"):
        change(source, "pin", 2, pin="Q", value="flag")


def test_real_control_graph_roundtrip_and_edited_behavior(real_toolchain, tmp_path):
    """Compare actual MatIEC executions for a rewrite and a deliberate change."""
    from plc_idf.backends.open_linux import OpenLinuxBackend

    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    frames = [{"MODE": m, "CUT": c} for m in (-2, 0, 1, 2, 3, 4, 5, 6, 7) for c in (False, True)]

    def replay(source):
        path = tmp_path / "draft.st"
        path.write_text(source, encoding="utf-8")
        signals = {"inputs": {"MODE": "INT", "CUT": "BOOL"}, "outputs": {"TOTAL": "INT"}}
        build = backend.build(path, tmp_path / "builds", signals=signals)
        assert build["ok"], build
        release = backend.deploy(build["manifest_path"], execute=True)
        result = backend.replay(release["manifest_path"], frames, timeout_s=5)
        assert result["ok"], result
        return [sample["values"]["TOTAL"] for sample in result["samples"]]

    original = replay(CONTROL)
    assert original == [12, 12, -1, -1, 16, 11, -1, -1, 16, 11, 16, 11, 16, 11, -1, -1, 13, 13]
    draft = change(CONTROL, "control", 1, level=0, field="labels", value="1, 3, 4, 5")
    draft = change(draft, "control", 2, level=1, field="by", value="1")
    draft = change(draft, "control", 1, level=2, field="condition", value="idx = 2 AND cut")
    draft = change(draft, "rhs", 2, value="idx + total")
    draft = change(draft, "control", 3, level=1, field="condition", value="total <= 1")
    draft = change(draft, "control", 4, level=1, field="condition", value="total > 2")
    assert replay(draft) == original
    edited = change(draft, "control", 2, level=1, field="to", value="4")
    assert replay(edited) == [20 if v == 16 else v for v in original]


def _island(source, value, index=1):
    return change(source, "island", index, source_sha256=analyze(source)["source_sha256"], value=value)


ISLAND = ("PROGRAM MAIN\r\nVAR a, q, r: BOOL; END_VAR\r\n"
          "IF a THEN\r\n    q := a;\r\n    r := Vendor(q); // 保留尾注\r\n"
          "    q := r;\r\nELSE\r\n    r := FALSE;\r\nEND_IF;\r\nEND_PROGRAM")


def test_island_replacement_preserves_surrounding_regions_and_can_split_networks():
    replacement = ("IF q THEN r := TRUE; ELSE r := FALSE; END_IF;\r\n"
                   "    q := NOT (* END_IF; PROGRAM *) r;")
    edited = _island(ISLAND, replacement)
    assert edited == ISLAND.replace("r := Vendor(q);", replacement)
    nodes = analyze(edited)["networks"]
    assert all(n["editable"] for n in nodes)
    assert [n["kind"] for n in nodes] == ["coil", "set", "reset", "coil", "coil", "reset"]
    assert [c["kind"] for c in nodes[2]["controls"]] == ["IF", "ELSE"]
    opaque = "r := another('END_IF; END_PROGRAM;');"
    assert _island(ISLAND, opaque) == ISLAND.replace("r := Vendor(q);", opaque)
    loop = "WHILE x DO q := unknown(x); END_WHILE;"
    assert _island(loop, "EXIT;", 0) == loop.replace("q := unknown(x);", "EXIT;")
    with pytest.raises(ValueError, match="摘要"):
        change(ISLAND, "island", 1, value="r := q;")
    with pytest.raises(ValueError, match="变化"):
        change(ISLAND, "island", 1, source_sha256="0"*64, value="r := q;")
    with pytest.raises(ValueError, match="保留"):
        _island(ISLAND, "q := r;", 0)


@pytest.mark.parametrize("replacement", [
    "", "r := q", "r := q; // hide tail", "r := q; (* hide", "r := 'bad;",
    "r := q; ELSE q := a;", "r := q; END_IF; IF NOT a THEN r := q;",
    "IF q THEN r := a;", "r := q END_IF;", "r := q; END_PROGRAM PROGRAM other;",
    "VAR x: BOOL; END_VAR x := a;", "EXIT;", "r := vendor(q;", "r := q);",
    "2: r := a;", "{external} r := q;", "r := q; (* *) END_CASE;",
])
def test_island_rejects_unbalanced_control_or_neighbour_capture(replacement):
    with pytest.raises(ValueError):
        _island(ISLAND, replacement)


def test_symbolic_case_keeps_all_arms_but_never_guesses_label_values():
    source = ("CASE mode OF 1: q := a; Status#Ready, Busy: q := b; "
              "ELSE q := c; END_CASE; r := q;")
    nodes = analyze(source)["networks"]
    assert [n["rhs"] for n in nodes] == ["a", "b", "c", "q"]
    for n in nodes[:3]:
        assert n["flow_unknown"] and n["supply_paths"] is None
        assert all(not f["editable"] for f in n["controls"][0]["fields"])
    assert not nodes[3]["flow_unknown"]
    assert change(source, "rhs", 1, value="NOT b") == source.replace("q := b;", "q := NOT b;")
    with pytest.raises(ValueError):
        change(source, "control", 0, level=0, field="labels", value="2")


def test_invalid_new_if_condition_cannot_hide_in_an_opaque_header():
    with pytest.raises(ValueError):
        change(CONTROL, "insert", 0, value="IF missing THEN total := 2; END_IF;")
