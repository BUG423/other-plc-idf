"""Structural watch networks, source links and fallback. No PLC or compiler."""

from itertools import product
import json
from pathlib import Path

import pytest

from plc_idf.watch_logic import logic_model


EXAMPLES = Path(__file__).resolve().parents[3] / "examples/open_linux"


def example(name):
    source = (EXAMPLES / name / "main.st").read_text(encoding="utf-8")
    result = logic_model(source)
    assert not result["warnings"]
    assert json.loads(json.dumps(result)) == result
    lines = source.split("\n")
    assert len(result["references"]) == len(lines)
    for network in result["networks"]:
        assert network["text"] == lines[network["line"] - 1].strip()
    return result


def closed(paths, values):
    return any(all(values[c["variable"]] != c["negated"] for c in path) for path in paths)


def test_motor_edge_stop_priority_and_timer():
    result = example("motor")
    edge, fault, reset, latch, timer, motor, starting = result["networks"]
    assert edge["block"] == "R_TRIG" and edge["pins"] == {"CLK": "START"}
    assert fault["target"] == "FAULTED"
    assert reset["target"] == latch["target"] == "REQUESTED"
    assert (reset["kind"], latch["kind"]) == ("reset", "set")
    for stop, faulted, rising in product((False, True), repeat=3):
        values = {"STOP": stop, "FAULTED": faulted, "START_EDGE.Q": rising}
        assert closed(reset["paths"], values) == (stop or faulted)
        assert closed(latch["paths"], values) == (not stop and not faulted and rising)
    assert timer["kind"] == "block" and timer["block"] == "TON"
    assert timer["pins"] == {"IN": "requested", "PT": "T#60ms"}
    assert result["references"][edge["line"] - 1] == ["START_EDGE", "START"]
    assert result["references"][motor["line"] - 1] == ["MOTOR", "REQUESTED", "STARTUP_DELAY.Q"]
    for requested, delayed in product((False, True), repeat=2):
        values = {"REQUESTED": requested, "STARTUP_DELAY.Q": delayed}
        assert closed(motor["paths"], values) == (requested and delayed)
        assert closed(starting["paths"], values) == (requested and not delayed)


def test_numeric_move_comparison_and_excluded_earlier_branches():
    copy, off, high, low = example("analog_hysteresis")["networks"]
    assert copy["kind"] == "move" and copy["expression"] == "VALUE"
    assert copy["paths"] == [[]]
    assert high["paths"][0][1] == {
        "variable": "VALUE >= 80.0", "negated": False, "left": "VALUE", "op": ">=", "right": "80.0"}
    for enabled in (True, False):
        for value in (65, 70, 75, 80, 85):
            states = {"ENABLE": enabled, "VALUE >= 80.0": value >= 80, "VALUE <= 70.0": value <= 70}
            assert closed(off["paths"], states) == (not enabled)
            assert closed(high["paths"], states) == (enabled and value >= 80)
            assert closed(low["paths"], states) == (enabled and value <= 70)


def test_counter_keeps_enable_separate_from_inverted_feedback():
    move, toggle = example("counter")["networks"]
    assert move["expression"] == "COUNTER + 1"
    assert toggle["kind"] == "coil" and toggle["target"] == "HEARTBEAT"
    assert toggle["guard_paths"][0][0]["left"] == "(COUNTER MOD 10)"
    assert toggle["paths"][0][-1]["before_write"]
    assert "before_write" not in toggle["guard_paths"][0][0]
    values = {"(COUNTER MOD 10) = 0": True, "HEARTBEAT": True}
    assert closed(toggle["guard_paths"], values)
    assert not closed(toggle["paths"], values)


def test_scan_end_cannot_prove_contact_states_prior_to_a_later_write():
    first, second = logic_model("Q := A; A := B;")["networks"]
    assert first["paths"][0][0]["before_write"] is True
    assert "before_write" not in second["paths"][0][0]


def test_parallel_paths_and_xor_precedence():
    run, ready = example("boolean_ladder")["networks"]
    assert len(run["paths"]) == 2 and len(ready["paths"]) == 1
    for negated in (False, True):
        rhs = "(A OR B XOR C AND D)"
        network, = logic_model(f"Q := {'NOT ' if negated else ''}{rhs};")["networks"]
        for states in product((False, True), repeat=4):
            a, b, c, d = states
            assert closed(network["paths"], dict(zip("ABCD", states))) == (
                (a or (b != (c and d))) != negated)


def test_nested_branches_and_explicit_block_pin_mapping():
    source = """PROGRAM main
VAR
  itemCount : CTU;
  enabled, clear, done, pulse : BOOL;
  preset, result : INT;
END_VAR
IF enabled THEN
    IF clear THEN done := FALSE;
    ELSE itemCount(CU := pulse, R := clear, PV := preset,
                   Q => done, CV => result);
    END_IF;
ELSE done := TRUE;
END_IF;
END_PROGRAM"""
    reset, count, off = logic_model(source)["networks"]
    assert count["line"] == 9 and "\n" in count["text"]
    assert count["pins"] == {"CU": "pulse", "R": "clear", "PV": "preset"}
    assert count["outputs"] == {"Q": "DONE", "CV": "RESULT"}
    assert count["inputs"] == ["CU", "R", "PV"] and count["results"] == ["Q", "CV"]
    for enabled, clear in product((True, False), repeat=2):
        states = {"ENABLED": enabled, "CLEAR": clear}
        assert closed(reset["paths"], states) == (enabled and clear)
        assert closed(count["paths"], states) == (enabled and not clear)
        assert closed(off["paths"], states) == (not enabled)


def test_comments_strings_and_other_programs_do_not_supply_references():
    source = """PROGRAM extra VAR out: BOOL; END_VAR out := TRUE; END_PROGRAM
program MAIN
var A, b, Out : BOOL; END_VAR
(* nested (* a := b; *) IF out THEN *)
Out := a AND (* B *) A; // b
out := custom('B $' A', "A", b);
B := TRUE;
END_PROGRAM
"""
    result = logic_model(source)
    assert [n["kind"] for n in result["networks"]] == ["coil", "st", "coil"]
    assert result["networks"][0]["text"] == "Out := a AND (* B *) A;"
    assert result["references"] == [[], [], ["A", "B", "OUT"], [], ["OUT", "A"], ["OUT", "B"], ["B"], [], []]
    assert result["warnings"]


@pytest.mark.parametrize("statement", [
    "WHILE A DO Q := TRUE; END_WHILE;",
    "CASE A OF 1: Q := TRUE; END_CASE;",
    "IF A THEN Q := TRUE;",
    "IF custom(A) THEN Q := FALSE; END_IF;",
    "IF A THEN RETURN; END_IF; Q := TRUE;",
    "Q := " + " AND ".join(f"(A{i} OR B{i})" for i in range(9)) + ";",
    "Q := " + "NOT " * 1000 + "A;",
    "Q := TRUE;" * 129,
])
def test_unsupported_flow_and_large_expansion_never_invent_unguarded_rungs(statement):
    result = logic_model(statement)
    assert result["warnings"] and len(result["networks"]) == 1
    assert result["networks"][0]["kind"] == "st"
    assert result["networks"][0]["text"] == statement
    assert "Q" in result["references"][0]


def test_bounded_source_and_lexical_candidates_without_declarations():
    body = "WHILE flag DO\nQ := f('A', B, b); // flag\nEND_WHILE;\n"
    assert logic_model(body)["references"] == [["FLAG"], ["Q", "F", "B"], [], []]
    assert len(logic_model(" ".join(f"X{i}" for i in range(200)))["references"][0]) == 64
    assert not logic_model("A" * 131073)["networks"]
    assert not logic_model("")["networks"]
    with pytest.raises(TypeError):
        logic_model(None)
