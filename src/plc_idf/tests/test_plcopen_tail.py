"""Offline tail recursion translation and finite MatIEC in-memory replay.

The original recursive text and LD are never executed. Only independently
checked, iterative ST is compiled. No controller, vendor or network access.
"""
from xml.etree import ElementTree as ET

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.ladder_import import _project, parse_ld
from plc_idf.plcopen_ld import export_flow
from plc_idf.plcopen_tail import portable_recursion
from plc_idf.tests.test_plcopen_inout import MUTABLE, PAIR, SELF, TASK

SUM = """(* 20 ms local test, unitless small INTs. No retained state. *)
FUNCTION Accumulate : INT
VAR_INPUT Count, Running : INT; END_VAR
IF Count <= 0 THEN
    Accumulate := Running;
ELSE
    Accumulate := Accumulate(Count - 1, Running + Count);
END_IF;
END_FUNCTION
PROGRAM MAIN
VAR_INPUT Amount : INT; END_VAR
VAR_OUTPUT Total : INT; END_VAR
Total := Accumulate(Amount, 0);
END_PROGRAM""" + TASK
BOTH = PAIR.replace("Total : BOOL", "Total, Other : BOOL").replace(
    "Total := AnyEven(Amount);", "Total := AnyEven(Amount); Other := AnyOdd(Amount);")


@pytest.mark.parametrize("source", [SUM, PAIR, BOTH])
def test_portable_copies_preserve_standalone_interfaces_and_leave_xml_unchanged(source):
    data = export_flow(source)
    assert data["model"]["recursive_functions"]
    restored = parse_ld(data["xml"])
    for text in (source, restored["source"]):
        portable = portable_recursion(text)
        assert portable_recursion(portable) == portable
        assert "WHILE TRUE DO" in portable and "EXIT;" in portable
        assert portable[portable.index("PROGRAM MAIN"):] == text[text.index("PROGRAM MAIN"):]
        graph = export_flow(portable)
        assert graph["model"]["recursive_functions"] == []
        values = parse_ld(graph["xml"])
        for key in ("inputs", "outputs", "cycle_ms"):
            assert values[key] == restored[key]
    # Creation and modification dates in fileHeader are generated per call.
    assert ET.tostring(_project(export_flow(source)["xml"])[0]) == ET.tostring(_project(data["xml"])[0])


@pytest.mark.parametrize("source", [SUM, PAIR, BOTH])
def test_matiec_executes_translated_finite_inputs(source, real_toolchain, tmp_path):
    restored = parse_ld(export_flow(source)["xml"])
    path = tmp_path / "main.st"
    path.write_text(portable_recursion(restored["source"]), encoding="utf-8")
    signals = {k: restored[k] for k in ("inputs", "outputs")}
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    built = backend.build(path, tmp_path / "build", signals=signals)
    assert built["ok"], built.get("diagnostics", str(built))[-1800:]
    release = backend.deploy(built["manifest_path"], execute=True)
    amounts = (-1, 0, 1, 2, 3, 12, 100, 255) if source == SUM else (-2, 0, 1, 2, 7, 16, 30001, 32766)
    replay = backend.replay(release["manifest_path"], [{"Amount": n} for n in amounts])
    assert replay["ok"], replay
    assert len(replay["samples"]) == len(amounts)
    for sample, amount in zip(replay["samples"], amounts, strict=True):
        values = sample["values"]
        if source == SUM:
            assert values["Total"] == sum(range(1, amount + 1))
        else:
            expected = max(0, amount) % 2 == 0
            assert values["Total"] is expected
            if source == BOTH:
                assert values["Other"] is not expected


@pytest.mark.parametrize("source", [
    SELF.replace("1 + Down(N - 1)", "Down(N - 1) + Down(N - 2)"),
    SELF.replace("1 + Down(N - 1)", "Down(N - 1) + Down(N - 1)"),
    SELF.replace("1 + Down(N - 1)", "Down(N - 1) * Down(N - 3)"),
    SELF.replace("1 + Down(N - 1)", "Down(Down(N - 1))"),
    SUM.replace("Running + Count", "Accumulate(Count - 1, Running)"),
    SUM.replace("VAR_INPUT", "VAR_IN_OUT"),
    SUM.replace("END_VAR", "END_VAR VAR Cache : INT; END_VAR"),
    SUM.replace("Running + Count", "TRUE"),
    SUM.replace("Accumulate := Running;", "Accumulate := Running; Accumulate := 1;"),
    SUM.replace("Accumulate := Running;", "Accumulate := Accumulate;"),
    SUM.replace("ELSE", "END_IF;").replace("\nEND_IF;\nEND_FUNCTION", "\nEND_FUNCTION"),
    PAIR.replace("FUNCTION AnyOdd : BOOL", "FUNCTION AnyOdd : INT"),
])
def test_unsupported_recursion_is_not_changed_or_silently_truncated(source):
    with pytest.raises(ValueError):
        portable_recursion(source)


def test_nonrecursive_text_byte_identity_and_collision_free_locals():
    for text in ("", "(* FUNCTION F : INT F := F(); END_FUNCTION *)", MUTABLE,
                 "PROGRAM MAIN\r\n(* no translation *)\r\nEND_PROGRAM"):
        assert portable_recursion(text) == text
    text = SUM.replace("PROGRAM MAIN", "PROGRAM MAIN VAR LDTail0Arg0 : INT; END_VAR")
    converted = portable_recursion(text)
    assert "LDTail1Arg0" in converted and "LDTail0Arg0" in converted


def test_named_arguments_and_different_formal_names_use_callee_order():
    named = SUM.replace("Count - 1, Running + Count", "Running := Running + Count, Count := Count - 1")
    assert portable_recursion(named) == portable_recursion(SUM)
    before, after = PAIR.split("FUNCTION AnyOdd")
    changed = before + "FUNCTION AnyOdd" + after.replace("N :", "Value :").replace(
        "IF N <=", "IF Value <=").replace("AnyEven(N - 1)", "AnyEven(Value - 1)")
    result = portable_recursion(changed)
    assert "LDTail0Arg0 := VALUE;" in result


def test_grouping_does_not_hide_a_tail_call_or_transform_a_pending_computation():
    body = "Accumulate(Count - 1, Running + Count)"
    assert portable_recursion(SUM.replace(body, f"(({body}))")) == portable_recursion(SUM)
    with pytest.raises(ValueError):
        portable_recursion(SUM.replace(body, body + " + (1)"))
