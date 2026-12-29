"""Call and port projections, conservative fallbacks and local MatIEC evidence."""

import json

import pytest

from plc_idf.edit_model import analyze
from plc_idf.edit_units import analyze_unit, apply_unit_edit


SOURCE = """(* Local 20 ms scan. Integer count and Boolean interfaces default to
   zero and false, no retained values. Both functions return a unitless
   scaled count. The flag threshold is checked independently on every scan. *)
FUNCTION TwicePlus : INT
VAR_INPUT X : INT; Offset : INT; END_VAR
TwicePlus := X * 2 + Offset;
END_FUNCTION

FUNCTION TriplePlus : INT
VAR_INPUT X : INT; Offset : INT; END_VAR
TriplePlus := X * 3 + Offset;
END_FUNCTION

FUNCTION_BLOCK Worker
VAR_INPUT Amount : INT; END_VAR
VAR_OUTPUT Total : INT; END_VAR
Total := TwicePlus(Amount, 1);
END_FUNCTION_BLOCK

PROGRAM MAIN
VAR
    Amount, Total, Other, ChildTotal : INT := 0;
    Flag : BOOL := FALSE;
    First, Second : Worker;
END_VAR
Total := TwicePlus(Amount, 1);
IF TwicePlus(Amount, 0) >= 6 THEN
    Flag := TRUE;
ELSE
    Flag := FALSE;
END_IF;
First(Amount := Amount, Total => ChildTotal);
Second(Amount := Amount);
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""


def _edit(source, value, *, unit="", op="port", network=0, call=0, port=0, **options):
    graph = analyze_unit(source, unit)
    request = {"op": op, "network": network, "call": call, "port": port, "value": value,
               "source_sha256": graph["source_sha256"], **options}
    return apply_unit_edit(source, request, unit)


def test_custom_function_and_control_header_are_source_linked_but_not_executed():
    graph = analyze_unit(SOURCE)
    assert json.loads(json.dumps(graph)) == graph
    instruction, guarded = graph["networks"][:2]
    assert analyze(SOURCE)["networks"][0]["kind"] == "st"
    assert instruction["kind"] == "instruction" and instruction["editable"]
    assert instruction["target"] == "TOTAL" and instruction["rhs"] == "TwicePlus(Amount, 1)"
    assert instruction["flow_unknown"] and instruction["supply_paths"] is None
    assert instruction["effective_paths"] is None and not instruction["can_insert"]
    assert not instruction["can_delete"] and instruction["wrap_last"] is None
    call, = instruction["calls"]
    assert call["kind"] == "function" and call["result_type"] == "INT" and call["renamable"]
    assert [p["formal"] for p in call["ports"]] == ["X", "OFFSET"]
    assert all(p["type"] == "INT" and p["direction"] == "arg" for p in call["ports"])
    assert call["ports"][0]["variable"] == "AMOUNT"
    assert "variable" not in call["ports"][1]
    guard, = guarded["calls"]
    assert guard["role"] == "condition" and not guard["renamable"] and guarded["flow_unknown"]
    assert _edit(SOURCE, "2", network=1, port=1) == SOURCE.replace("Amount, 0)", "Amount, 2)")
    assert _edit(SOURCE, "Other", op="instruction_target") == SOURCE.replace(
        "Total := TwicePlus(Amount, 1);\nIF", "Other := TwicePlus(Amount, 1);\nIF")
    assert _edit(SOURCE, "TriplePlus(Amount, 2) + 1", op="instruction_rhs") == SOURCE.replace(
        "Total := TwicePlus(Amount, 1);\nIF", "Total := TriplePlus(Amount, 2) + 1;\nIF")
    for invalid in ("FALSE", "Total; RETURN", "Unknown(1, 2)"):
        with pytest.raises(ValueError):
            _edit(SOURCE, invalid, op="instruction_rhs")
    assert _edit(SOURCE, "Total := Amount;", op="island") == SOURCE.replace(
        "Total := TwicePlus(Amount, 1);\nIF", "Total := Amount;\nIF")


def test_same_fb_definition_relative_ports_and_complete_source_hash():
    source = SOURCE.replace("\n", "\r\n")
    for unit in ("FIRST", "SECOND"):
        graph = analyze_unit(source, unit)
        node, = graph["networks"]
        assert node["kind"] == "instruction"
        assert node["calls"][0]["ports"][0]["variable"] == "AMOUNT"
        assert _edit(source, "Amount + 1", unit=unit) == source.replace(
            "TwicePlus(Amount, 1);", "TwicePlus(Amount + 1, 1);", 1)
        with pytest.raises(ValueError):
            _edit(source, "ChildTotal", unit=unit)
        with pytest.raises(ValueError):
            _edit(source, "2", unit=unit, source_sha256="stale")


def test_function_definition_is_an_editable_unit_without_runtime_bindings():
    source = SOURCE.replace("TwicePlus := X * 2 + Offset;", """(* 中文标记 🚦 *)
IF X > 0 THEN
    TwicePlus := MAX(X, Offset); (* preserve this *)
ELSE
    TwicePlus := 0;
END_IF;""").replace("\n", "\r\n")
    graph = analyze_unit(source, "@twiceplus")
    assert graph["unit"] == "@TWICEPLUS"
    selected = next(item for item in graph["units"] if item["id"] == graph["unit"])
    assert selected["kind"] == "function" and selected["prefix"] == "@TWICEPLUS."
    assert not any(graph["references"]) and not graph["indexed"]
    assert graph["types"] == {"TWICEPLUS": "INT", "X": "INT", "OFFSET": "INT"}
    assert graph["writable"] == ["TWICEPLUS"]
    first = graph["networks"][0]
    function = first["calls"][0]
    assert source[first["end"]:first["wrap_end"]] == " (* preserve this *)"
    for item in (first, first["controls"][0], first["controls"][0]["fields"][0],
                 first["paths"][0][0], function, *function["ports"]):
        if "line" in item:
            assert source.count("\n", 0, item["start"]) + 1 == item["line"]
        assert item["start"] < item["end"]
    assert source[first["start"]:first["end"]] == first["text"]
    assert source[function["start"]:function["end"]] == "MAX(X, Offset)"
    assert _edit(source, "Offset + 2", unit=graph["unit"], port=1) == source.replace(
        "MAX(X, Offset)", "MAX(X, Offset + 2)")
    assert _edit(source, "X >= 1", unit=graph["unit"], op="guard") == source.replace("X > 0", "X >= 1")
    for op, value in (("rhs", "Amount"), ("target", "X"), ("rhs", "1; END_FUNCTION")):
        with pytest.raises(ValueError):
            _edit(source, value, unit=graph["unit"], op=op)
    with pytest.raises(ValueError):
        _edit(source, "X", unit=graph["unit"], op="rhs", source_sha256="stale")


def test_scoped_function_body_can_call_an_earlier_definition_without_shifting_offsets():
    source = SOURCE.replace("TriplePlus := X * 3 + Offset;", "TriplePlus := TwicePlus(X, Offset) + X;")
    graph = analyze_unit(source, "@TRIPLEPLUS")
    node, = graph["networks"]
    assert node["kind"] == "instruction" and node["calls"][0]["kind"] == "function"
    assert source[node["start"]:node["end"]] == "TriplePlus := TwicePlus(X, Offset) + X;"
    draft = _edit(source, "Offset + 1", unit="@TRIPLEPLUS", port=1)
    assert draft == source.replace("TwicePlus(X, Offset)", "TwicePlus(X, Offset + 1)")


@pytest.mark.parametrize("declaration", [
    "FUNCTION F : STRING VAR_INPUT a:INT; END_VAR F := 'x'; END_FUNCTION",
    "FUNCTION F : INT VAR_IN_OUT a:INT; END_VAR F := a; END_FUNCTION",
    "FUNCTION F : INT VAR_EXTERNAL a:INT; END_VAR F := a; END_FUNCTION",
    "FUNCTION F : INT VAR_INPUT a:ARRAY [1..2] OF INT; END_VAR F := a[1]; END_FUNCTION",
    "FUNCTION F : INT VAR_INPUT F:INT; END_VAR F := F; END_FUNCTION",
    "FUNCTION F : INT F := 1; END_FUNCTION FUNCTION F : INT F := 2; END_FUNCTION",
])
def test_ambiguous_or_mutable_function_declarations_are_never_projected(declaration):
    source = declaration + "\nPROGRAM MAIN VAR a:INT; END_VAR a := 1; END_PROGRAM"
    assert [unit["id"] for unit in analyze_unit(source)["units"]] == [""]
    with pytest.raises(ValueError):
        analyze_unit(source, "@F")


VENDOR = """PROGRAM MAIN
VAR_INPUT go: BOOL; END_VAR
VAR
    q, backup: BOOL;
    vals: ARRAY[1..2, 0..1] OF INT;
    i: INT;
END_VAR
(* Fake(go); *)
Device.Send(Trigger := go,
            Value := Scale(vals[i, 1], (* keep *) 3),
            Text := 'NotACall(x, y);',
            Done => q); // Other(dummy)
END_PROGRAM"""


def test_vendor_call_preserves_connections_order_comments_and_quoted_literals():
    node, = analyze_unit(VENDOR)["networks"]
    assert node["kind"] == "instruction" and not node["target"]
    outer, inner = node["calls"]
    assert outer["kind"] == inner["kind"] == "unknown"
    assert outer["name"] == "Device.Send" and outer["role"] == "statement"
    assert inner["parent"] == 0 and inner["depth"] == 1 and inner["id"] == 1
    assert outer["ports"][1]["child"] == 1
    assert [p["direction"] for p in outer["ports"]] == ["in", "in", "in", "out"]
    assert [p["name"] for p in inner["ports"]] == ["#1", "#2"]
    assert "variable" not in inner["ports"][0]
    assert outer["ports"][0]["variable"] == "GO" and outer["ports"][3]["variable"] == "Q"
    assert not outer["ports"][2]["editable"]
    assert not outer["ports"][1]["editable"] and inner["ports"][1]["editable"]
    for call in node["calls"]:
        assert VENDOR[call["start"]:call["end"]].startswith(call["name"])
        for p in call["ports"]:
            assert VENDOR[p["start"]:p["end"]] == p["value"]
            assert p["line"] == VENDOR.count("\n", 0, p["start"]) + 1
            assert "type" not in p
    assert _edit(VENDOR, "7", call=1, port=1) == VENDOR.replace("keep *) 3", "keep *) 7")
    assert _edit(VENDOR, "backup", port=3) == VENDOR.replace("Done => q", "Done => backup")
    assert _edit(VENDOR, "Device.Receive", op="instruction_name") == VENDOR.replace("Device.Send", "Device.Receive")
    assert _edit(VENDOR, "Scale2", op="instruction_name", call=1) == VENDOR.replace("Scale(", "Scale2(")


def test_multiple_functions_named_inputs_and_nested_standard_functions():
    source = SOURCE.replace("Total := TwicePlus(Amount, 1);\nIF", """Total :=
    TwicePlus(Offset := 1, X := MAX(Amount, 2)) + TriplePlus(Amount, 0);
IF""")
    first, nested, second = analyze_unit(source)["networks"][0]["calls"]
    assert first["ports"][0]["formal"] == "OFFSET"
    assert first["ports"][1]["child"] == nested["id"]
    assert nested["kind"] == "standard" and nested["ports"][1]["formal"] == "IN2"
    assert second["parent"] is None and second["id"] == 2
    assert _edit(source, "4", call=2, port=1) == source.replace("TriplePlus(Amount, 0)", "TriplePlus(Amount, 4)")
    assert _edit(source, "TwicePlus(Amount, 2)", call=1, port=1) == source.replace(
        "MAX(Amount, 2)", "MAX(Amount, TwicePlus(Amount, 2))")


def test_recognized_expressions_and_block_pins_retain_existing_network_types():
    source = """PROGRAM MAIN VAR a,b:INT; gate:BOOL; c:CTU; END_VAR
b := MAX(ABS(a), 2);
c(CU := gate, PV := LIMIT(0, a, 12));
END_PROGRAM"""
    move, block = analyze_unit(source)["networks"]
    assert move["kind"] == "move" and block["kind"] == "block"
    assert [c["name"] for c in move["calls"]] == ["MAX", "ABS"]
    assert block["calls"][0]["role"] == "pin"
    assert _edit(source, "5", port=1) == source.replace("ABS(a), 2", "ABS(a), 5")
    assert _edit(source, "9", network=1, port=2) == source.replace("a, 12", "a, 9")
    with pytest.raises(ValueError):
        _edit(source, "TRUE", port=1)
    with pytest.raises(ValueError):
        _edit(source, "Other", op="instruction_name")


@pytest.mark.parametrize("value,options", [
    ("GO", {"port": 3}), ("NOT q", {"port": 3}), ("42", {"port": 3}),
    ("missing", {}), ("go; RETURN;", {}), ("go, X := q", {}), ("go) OR (q", {}),
    ("go // stealth", {}), ("(* keep *) go", {}), ("q", {"port": 1}), ("q", {"port": 2}),
    ("q", {"port": True}), ("q", {"call": -1}), ("q", {"source_sha256": "stale"}),
    ("q", {"op": "instruction_target"}), ("END_PROGRAM", {"op": "instruction_name"}),
    ("q", {"op": "instruction_name"}), ("f(x)", {"op": "instruction_name"}),
])
def test_vendor_instruction_rejects_invalid_or_ambiguous_edits(value, options):
    with pytest.raises(ValueError):
        _edit(VENDOR, value, **options)


def test_undeclared_type_and_hidden_text_do_not_become_executable_instructions():
    for text in ("Q := 'Hidden(a)';", "Q := unknown; (* Hidden(a); *)",
                 "Bad(a, );", "Bad(a := 1, A := 2);", "callable(a) junk;",
                 "q := a AND (b OR c);", "broken(x;"):
        row, = analyze_unit(text)["networks"]
        assert "calls" not in row and row["kind"] != "instruction"
    with pytest.raises(ValueError):
        _edit(SOURCE, "TRUE")
    with pytest.raises(ValueError):
        _edit(SOURCE, "Flag", op="instruction_target")
    with pytest.raises(ValueError):
        _edit(SOURCE, "ABS", op="instruction_name")
    with pytest.raises(ValueError):
        apply_unit_edit(SOURCE, {"op": "port", "network": 0, "call": 0, "port": 0, "value": "1"})


def test_real_matiec_function_edits_on_main_control_and_shared_fb(tmp_path, real_toolchain):
    from plc_idf.backends.open_linux import OpenLinuxBackend

    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    signals = {"inputs": {"AMOUNT": "INT"},
               "outputs": {"TOTAL": "INT", "CHILDTOTAL": "INT", "FLAG": "BOOL"}}

    def replay(text):
        file = tmp_path / "main.st"
        file.write_text(text, encoding="utf-8")
        built = backend.build(file, tmp_path / "build", signals=signals)
        assert built["ok"], built.get("diagnostics")
        installed = backend.deploy(built["manifest_path"], execute=True)
        result = backend.replay(installed["manifest_path"], [{"AMOUNT": i} for i in (1, 2, 3)])
        assert result["ok"], result
        return [(s["values"]["TOTAL"], s["values"]["CHILDTOTAL"], s["values"]["FLAG"])
                for s in result["samples"]]

    assert replay(SOURCE) == [(3, 3, False), (5, 5, False), (7, 7, True)]
    draft = _edit(SOURCE, "TriplePlus", op="instruction_name")
    draft = _edit(draft, "2", port=1)
    draft = _edit(draft, "2", network=1, port=1)
    draft = _edit(draft, "4", unit="SECOND", port=1)
    assert replay(draft) == [(5, 6, False), (8, 8, True), (11, 10, True)]
    body = _edit(SOURCE, "X * 3 + Offset", unit="@TWICEPLUS", op="rhs")
    assert body == SOURCE.replace("X * 2 + Offset", "X * 3 + Offset")
    assert replay(body) == [(4, 4, False), (7, 7, True), (10, 10, True)]


def test_only_the_control_call_changes_for_an_opaque_body():
    text = "VAR x,q: BOOL; END_VAR IF VendorThreshold(x, 7) THEN q := unknown; END_IF;"
    n, = analyze_unit(text)["networks"]
    assert n["kind"] == "st" and n["calls"][0]["role"] == "condition"
    assert _edit(text, "8", port=1) == text.replace("x, 7", "x, 8")
    for bad in ("q := Hidden(a) extra;", "q := 'Hidden(a)';", "q := Hidden(a) + ;"):
        assert analyze_unit(bad)["networks"][0]["kind"] == "st"


def test_typed_ld_editor_uses_declarations_without_changing_interactive_or_native_model():
    from plc_idf.edit_instructions import TypedEditor
    from plc_idf.structured_ld import _export_graph, export_graph

    model = TypedEditor(SOURCE)
    model.build()
    assert model.signatures["TWICEPLUS"] == {
        "kind": "function", "inputs": {"X": "INT", "OFFSET": "INT"}, "outputs": {"OUT": "INT"}}
    assert model.signatures["WORKER"] == {
        "kind": "block", "inputs": {"AMOUNT": "INT"}, "outputs": {"TOTAL": "INT"}}
    assert model.signatures["TON"]["outputs"] == {"Q": "BOOL", "ET": "TIME"}
    assert model.validate_expression("TwicePlus(Offset := 3, X := Amount)") == "INT"
    assert model.validate_expression("TwicePlus(Amount, 0) >= 6", "BOOL") == "BOOL"
    for bad in ("TwicePlus(Flag, 0)", "TwicePlus(Amount)", "TwicePlus(X := 1, X := 2)",
                "TwicePlus(Amount, 2); RETURN;", "TwicePlus(Amount, 99999)", "Unknown(Amount)"):
        with pytest.raises(ValueError):
            model.validate_expression(bad)
    typed = _export_graph(SOURCE, TypedEditor)
    assert [n["kind"] for n in typed["networks"]] == ["move", "set", "reset", "block", "block"]
    assert analyze(SOURCE)["networks"][0]["kind"] == "st"
    assert analyze_unit(SOURCE)["networks"][0]["kind"] == "instruction"
    with pytest.raises(ValueError):
        export_graph(SOURCE)


def test_virtual_function_result_and_dependency_signatures_are_scoped():
    from plc_idf.edit_instructions import TypedEditor
    from plc_idf.plcopen_pous import Signature, _transaction
    from plc_idf.structured_ld import _export_graph

    program = SOURCE[SOURCE.index("PROGRAM MAIN"):]
    function = ("PROGRAM PlcUnit1 VAR_OUTPUT TwicePlus:INT; END_VAR "
                "VAR_INPUT X,Offset:INT; END_VAR TwicePlus := X * 2 + Offset; END_PROGRAM")
    assert _export_graph(function, TypedEditor)["networks"][0]["target"] == "TwicePlus"
    with _transaction() as registry:
        registry["TWICEPLUS"] = Signature("TWICEPLUS", "function", {"X": "INT", "OFFSET": "INT"}, {}, "INT")
        registry["WORKER"] = Signature("WORKER", "functionBlock", {"AMOUNT": "INT"}, {"TOTAL": "INT"})
        typed = _export_graph(program, TypedEditor)
        assert typed["networks"][3]["block"] == "WORKER"
        assert typed["networks"][3]["outputs"] == {"TOTAL": "ChildTotal"}
        assert typed["controls"][0]["fields"]["condition"] == "TwicePlus(Amount, 0) >= 6"
    with pytest.raises(ValueError):
        _export_graph(program, TypedEditor)
