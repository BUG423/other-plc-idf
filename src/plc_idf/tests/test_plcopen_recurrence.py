"""Pure integer recurrence conversion and finite MatIEC local replay.

The expected results come from independent arithmetic or an explicit Python
frame list. Only iterative ST runs and the memory runner has no device I/O.
"""
import math

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.ladder_import import parse_ld
from plc_idf.plcopen_ld import export_flow
from plc_idf.plcopen_tail import portable_recursion, portable_recursion_info
from plc_idf.tests.test_plcopen_inout import PAIR, SELF

DOWN = "IF N <= 0 THEN Down := 0; ELSE Down := 1 + Down(N - 1); END_IF;"
WIDE = SELF.replace(": INT", ": DINT")
STEP_TWO = WIDE.replace("N - 1", "N - 2")
REVERSE = SELF.replace(DOWN, "IF N > 0 THEN Down := N - Down(N - 2); ELSE Down := N; END_IF;")
ASCEND = SELF.replace(DOWN, "IF 0 <= N THEN Down := N; ELSE Down := N - Down(N + 3); END_IF;")
PRODUCT = WIDE.replace(DOWN, "IF N <= 1 THEN Down := 1; ELSE Down := Down(N - 1) * (N); END_IF;")
SHAPES = [SELF, STEP_TWO, REVERSE, ASCEND, PRODUCT]


@pytest.mark.parametrize("source", [*SHAPES, SELF.replace("1 + Down(N - 1)", "Down(N - 1) + 1"),
                                    SELF.replace("1 + Down(N - 1)", "Down(N - 1) * (2)"),
                                    SELF.replace("N - 1", "N := (N - 1)")])
def test_reversible_recurrence_from_source_and_xml(source):
    original = parse_ld(export_flow(source)["xml"])
    for text in (source, original["source"]):
        local, flags = portable_recursion_info(text)
        assert flags == {"recurrences_translated": True, "tail_calls_translated": False}
        assert portable_recursion_info(local) == (local, dict.fromkeys(flags, False))
        assert local.count("END_WHILE;") == 2
        assert "WHILE LDTail0Cursor <> N DO" in local
        assert local[local.index("PROGRAM MAIN"):] == text[text.index("PROGRAM MAIN"):]
        checked = parse_ld(export_flow(local)["xml"])
        assert not checked.get("recursive_functions")
        for field in ("inputs", "outputs", "cycle_ms"):
            assert checked[field] == original[field]


def _reference(source, n):
    if source == SELF:
        return max(0, n)
    if source == STEP_TWO:
        return (max(0, n) + 1) // 2
    if source == PRODUCT:
        return math.factorial(max(0, n))
    # Record every frame to verify which n is used and which operand
    # carries the previous result. The target does not store this stack.
    frames = []
    while (n > 0 if source == REVERSE else n < 0):
        frames.append(n)
        n += -2 if source == REVERSE else 3
    result = n
    while frames:
        result = frames.pop() - result
    return result


@pytest.mark.parametrize("source", SHAPES)
def test_real_matiec_order_and_edges(source, real_toolchain, tmp_path):
    restored = parse_ld(export_flow(source)["xml"])
    path = tmp_path / "main.st"
    path.write_text(portable_recursion(restored["source"]), encoding="utf-8")
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    signals = {k: restored[k] for k in ("inputs", "outputs")}
    built = backend.build(path, tmp_path / "build", signals=signals)
    assert built["ok"], built.get("diagnostics", str(built))[-1800:]
    released = backend.deploy(built["manifest_path"], execute=True)
    inputs = [-32768, -9, -5, -1, 0, 1, 2, 3, 7, 12, 32766, 32767]
    if source == PRODUCT:
        inputs[-2:] = [10, 11]
    if source == STEP_TWO:
        inputs[-2:] = [65535, 100001]
    result = backend.replay(released["manifest_path"], [{"Amount": n} for n in inputs])
    assert result["ok"], result
    assert [sample["values"]["Total"] for sample in result["samples"]] == [
        _reference(source, n) for n in inputs]


@pytest.mark.parametrize("before, after", [
    ("N - 1", "N + 1"), ("N - 1", "N - 0"), ("N - 1", "N - N"),
    ("N - 1", "N * 2"), ("N - 1", "N - (1 + 1)"), ("N - 1", "N - 1 + 1"),
    ("N - 1", "N - -1"), ("N - 1", "N - 32768"),
    ("1 + Down(N - 1)", "Down(N - 1) + Down(N - 2)"),
    ("1 + Down(N - 1)", "1 + Down(Down(N - 1))"),
    ("1 + Down(N - 1)", "Down(N - 1) / N"),
    ("1 + Down(N - 1)", "MAX(Down(N - 1), 1)"),
    ("N <= 0", "N = 0"), ("N <= 0", "N < -32768"), ("N <= 0", "N + 1 <= 0"),
    ("N <= 0", "(N <= 0) OR (N > 20)"),
    ("Down := 0;", "Down := Down;"),
    ("END_VAR", "END_VAR VAR Other : INT; END_VAR"),
    ("VAR_INPUT", "VAR_IN_OUT"),
])
def test_ambiguous_or_unsafe_shapes_fail(before, after):
    assert before in SELF
    with pytest.raises(ValueError):
        portable_recursion(SELF.replace(before, after))


@pytest.mark.parametrize("source", [
    SELF.replace(": INT", ": UINT").replace("N - 1", "N - 2"),
    REVERSE.replace("N > 0", "N > -32768"),
    ASCEND.replace("0 <= N", "32767 <= N"),
    ASCEND.replace("0 <= N", "32766 < N"),
])
def test_last_step_is_proved_in_range_for_the_declared_type(source):
    with pytest.raises(ValueError):
        portable_recursion(source)


def test_distinct_groups_do_not_hide_each_others_conversion_status():
    mixed = SELF[:SELF.index("PROGRAM MAIN")] + PAIR
    result, flags = portable_recursion_info(mixed)
    assert flags == {"recurrences_translated": True, "tail_calls_translated": True}
    assert not export_flow(result)["model"]["recursive_functions"]
