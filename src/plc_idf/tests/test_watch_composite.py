"""Source-bound MAIN projection and nested, read-only local observations."""

import json

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.tests.test_scan_trace import COMPOSITES
from plc_idf.watch_logic import logic_model


def _refs(model, source, statement):
    return model["references"][source.splitlines().index(statement)]


def test_nested_instance_source_rows_and_main_networks():
    graph = logic_model(COMPOSITES)
    assert not graph["warnings"] and json.loads(json.dumps(graph)) == graph
    networks = graph["networks"]
    assert [n["target"] for n in networks] == [
        "DATA[-1]", "SENSOR.V[0]", "SENSOR.ACTIVE", "TABLE1[1].N", "GRID[0,5]",
        "DYN[3]", "WRAP", "SECOND", "MOTOR",
    ]
    assert [n["kind"] for n in networks] == [
        "move", "move", "coil", "move", "move", "move", "block", "block", "coil"]
    assert networks[-1]["paths"] == [[{"variable": "WRAP.OUT_OK", "negated": False}]]
    for block in networks[-3:-1]:
        assert block["block"] == "WRAPPER"
        assert block["inputs"] == ["OK"] and block["results"] == ["OUT_OK"]
        assert block["pin_types"] == {"OK": "BOOL", "OUT_OK": "BOOL"}
    assert networks[-2]["pins"] == {"OK": "NOT GO"}
    assert _refs(graph, COMPOSITES, "SENSOR.V[0] := DATA[-1];") == ["SENSOR.V[0]", "DATA[-1]"]
    assert _refs(graph, COMPOSITES, "ANS := EDGE.Q;") == [
        "WRAP.EMBED.ANS", "SECOND.EMBED.ANS", "WRAP.EMBED.EDGE.Q", "SECOND.EMBED.EDGE.Q"]
    assert _refs(graph, COMPOSITES, "WRAP(OK:=GO); SECOND(OK:=NOT GO);") == ["WRAP", "GO", "SECOND"]


def test_real_compiled_observation_keys_match_declared_paths(tmp_path, real_toolchain):
    source = tmp_path / "main.st"
    source.write_text(COMPOSITES, encoding="utf-8")
    graph = logic_model(COMPOSITES)
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    built = backend.build(source, tmp_path / "builds", trace=True,
                          signals={"inputs": {"GO": "BOOL"}, "outputs": {"MOTOR": "BOOL"}})
    assert built["ok"], built
    deployed = backend.deploy(built["manifest_path"], execute=True)
    result = backend.replay(deployed["manifest_path"], [{"GO": True}])
    assert result["ok"], result
    scan, = result["samples"]
    values = {**scan["values"], **scan["watch"]}
    for network in graph["networks"]:
        name = network["target"]
        if network["kind"] == "block":
            for pin in network["inputs"] + network["results"]:
                assert f"{name}.{pin}" in scan["watch_types"]
        else:
            assert name in values
    refs = _refs(graph, COMPOSITES, "ANS := EDGE.Q;")
    assert [values[name] for name in refs] == [True, False, True, False]
    assert refs[:2] == [event["target"] for event in scan["trace"] if event["target"].endswith(".ANS")]


def test_aliases_nonzero_bounds_and_spelling_preserve_the_source():
    source = """TYPE
    BitAlias : BOOL;
    Entry : STRUCT
        Active : BitAlias;
        Samples : ARRAY[-1..0,5..6] OF LREAL;
    END_STRUCT;
    Channel : ARRAY[1_0..11] OF Entry;
END_TYPE
PROGRAM MAIN
VAR a : Channel; alarm : BOOL; END_VAR
alarm := a [ 1_0 ].Active AND a [ 11 ] . Samples [ -1, +05 ] >= 2.5;
a[10].Active := FALSE;
END_PROGRAM"""
    graph = logic_model(source)
    assert not graph["warnings"]
    alarm, _ = graph["networks"]
    assert alarm["text"] == source.splitlines()[10]
    refs = ["ALARM", "A[10].ACTIVE", "A[11].SAMPLES[-1,5]"]
    assert graph["references"][10] == refs
    contact, comparison = alarm["paths"][0]
    assert contact["variable"] == refs[1] and contact["before_write"]
    assert comparison["left"] == refs[2] and comparison["right"] == "2.5"
    assert "before_write" not in comparison


_BLOCK = """(* FUNCTION_BLOCK Ignored VAR_OUTPUT fake: BOOL; END_VAR END_FUNCTION_BLOCK *)
FUNCTION_BLOCK Detect
VAR_INPUT Q: BOOL; COUNT: INT; END_VAR
VAR_OUTPUT IN: BOOL; END_VAR
VAR LOCAL_BIT: BOOL; END_VAR
IN := Q AND COUNT > 1;
END_FUNCTION_BLOCK
PROGRAM MAIN
VAR det : Detect; dst : ARRAY[0..1] OF BOOL; src : BOOL; num : INT; END_VAR
"""


def test_declared_direction_wins_even_for_standard_pin_spellings():
    source = _BLOCK + "dst[0] := det.IN;\ndet(Q:=src, COUNT:=num, IN=>dst[1]);\nEND_PROGRAM"
    graph = logic_model(source)
    assert not graph["warnings"]
    read, call = graph["networks"]
    assert read["paths"][0][0]["before_write"]
    assert call["inputs"] == ["Q", "COUNT"] and call["results"] == ["IN"]
    assert call["outputs"] == {"IN": "DST[1]"}
    assert call["pins"] == {"Q": "src", "COUNT": "num"}
    assert graph["references"][call["line"] - 1] == ["DET", "SRC", "NUM", "DST[1]"]


@pytest.mark.parametrize("statement", [
    "det(Q => src);", "det(IN := src);", "det(Q := num);", "det(COUNT := src);",
    "det(IN => num);", "det(LOCAL_BIT := src);", "det(Q := src, Q := FALSE);",
    "src := det.LOCAL_BIT;", "src := det.Missing;", "src := dst[2];", "dst[0,1] := src;",
    "dst[1] := num;", "dst[0] := dst;", "src := dst[num];", "src := dst[0].Z;",
])
def test_ambiguous_or_invalid_paths_stay_in_st(statement):
    source = _BLOCK + statement + "\nEND_PROGRAM"
    graph = logic_model(source)
    item, = graph["networks"]
    assert graph["warnings"] and item["kind"] == "st" and item["text"] == statement
    if "dst[num]" in statement:
        assert graph["references"][item["line"] - 1] == ["SRC", "NUM"]


def test_dynamic_write_does_not_prove_the_prior_contact_or_invent_an_index():
    source = _BLOCK + "src := dst[0];\ndst[num] := FALSE;\nEND_PROGRAM"
    read, write = logic_model(source)["networks"]
    assert read["paths"][0][0]["before_write"]
    assert write["kind"] == "st" and not write["target"]


def test_branch_guard_cannot_use_a_value_overwritten_in_that_branch():
    source = _BLOCK + "IF dst[0] THEN dst[0] := FALSE; src := TRUE; END_IF;\nEND_PROGRAM"
    reset, latch = logic_model(source)["networks"]
    assert reset["paths"][0][0]["before_write"]
    assert latch["paths"][0][0]["before_write"]


@pytest.mark.parametrize("spec", [
    "ARRAY[0..999999999999999999999] OF BOOL", "ARRAY[-1..N] OF BOOL",
    "ARRAY[5..1] OF BOOL", "ARRAY[0..99,0..99] OF BOOL", "A",
    "STRUCT value: A; END_STRUCT", "ARRAY[0..1] OF A",
])
def test_unbounded_cyclic_or_nonliteral_shapes_cannot_create_a_graph(spec):
    source = f"TYPE A : {spec}; END_TYPE PROGRAM MAIN VAR obj : A; END_VAR obj[0] := TRUE; END_PROGRAM"
    graph = logic_model(source)
    assert graph["warnings"] and graph["networks"][0]["kind"] == "st"


def test_unproven_fb_signatures_are_never_inferred_from_another_snapshot():
    call = "det(Q:=src);\nEND_PROGRAM"
    assert not logic_model(_BLOCK + call)["warnings"]
    for source in (_BLOCK.replace("VAR_INPUT", "VAR_IN_OUT"), _BLOCK.split("END_FUNCTION_BLOCK\n")[-1],
                   _BLOCK.replace("COUNT: INT", "COUNT: UnknownType")):
        assert logic_model(source + call)["networks"][0]["kind"] == "st"
