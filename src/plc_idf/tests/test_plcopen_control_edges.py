"""Rewired public TC6 fixtures and same-scan equivalent local MatIEC programs.

The retained-control tests mutate actual labels and destinations, never the
source copy. No network or physical PLC is used.
"""
from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.ladder import NS
from plc_idf.ladder_import import parse_ld
from plc_idf.plcopen_jumps import portable_source
from plc_idf.plcopen_ld import export_flow
from plc_idf.tests.test_scan_trace import CONFIG, _release


_Q = f"{{{NS}}}"
_HEADER = """(* 20 ms simulated scan. All values unitless, zero-initialized and non-retained.
The externally edited labels must not change the range and chained tests. *)
PROGRAM MAIN
VAR_INPUT X : INT; A, B : BOOL; END_VAR
VAR_OUTPUT Y : INT; Pulse : BOOL; END_VAR
VAR I : INT; END_VAR
"""
_CHAIN = _HEADER + """
IF GE(X, 2, 3) AND LE(X, 4) THEN Y := 9; ELSE Y := 0; END_IF;
I := 1;
WHILE LE(I, 3, 2) DO
    Y := Y + 1;
    I := I + 1;
END_WHILE;
Pulse := A;
""" + CONFIG


def _xml(text):
    return ET.fromstring(export_flow(text)["xml"])


def _read(root):
    return parse_ld(ET.tostring(root, encoding="unicode"))["source"]


def _rename(root, before, after):
    found = [node for node in root.iter() if node.get("label") == before]
    assert len(found) >= 2
    for node in found:
        node.set("label", after)


def _rename_controls():
    root = _xml(_CHAIN)
    _rename(root, "IFEND1", "CASEEND1")
    _rename(root, "WHILEHEAD3", "FORHEAD3")
    return _read(root)


def test_label_renaming_does_not_truncate_variadic_comparators():
    restored = _rename_controls()
    assert "GE(X, 2, 3)" in restored and "LE(I, 3, 2)" in restored
    assert "CASE X OF" not in restored and "FOR I :=" not in restored
    assert _read(_xml(restored)) == restored


def test_real_renamed_control_targets_preserve_expression_results(real_toolchain, tmp_path):
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    signals = {"inputs": {"X": "INT", "A": "BOOL", "B": "BOOL"},
               "outputs": {"Y": "INT", "Pulse": "BOOL"}}
    frames = [{"X": i, "A": i % 2 == 0} for i in range(1, 6)]

    def run(source):
        _, release = _release(backend, tmp_path, source, signals, trace=False)
        result = backend.replay(release, frames, timeout_s=5)
        assert result["ok"]
        return [row["values"] for row in result["samples"]]

    expected = run(_CHAIN)
    assert [row["Y"] for row in expected] == [0] * len(frames)
    assert run(portable_source(_rename_controls())) == expected


def test_mixed_explicit_and_generated_destinations_keep_all_edges():
    source = _HEADER + """
IF A THEN JMP IFEND1; END_IF;
Y := 2;
IFEND1:
IF B THEN Y := Y + 1; END_IF;
IFEND9:
Pulse := A;
""" + CONFIG
    first = _xml(source)
    before = [(n.tag, n.get("label")) for n in first.iter() if n.get("label")]
    restored = _read(first)
    assert "JMP IFEND1;" in restored and "IFEND9:" in restored
    second = _xml(restored)
    assert [(n.tag, n.get("label")) for n in second.iter() if n.get("label")] == before
    assert _read(second) == restored


def test_disconnected_jump_cannot_capture_synthetic_coil_label():
    root = _xml(_HEADER + "IF A THEN JMP Skip; END_IF; Pulse := B; Skip:" + CONFIG)
    ld = root.find(".//" + _Q + "LD")
    coil = ld.find(_Q + "coil")
    coil.set("storage", "set")
    destination = "STORE" + coil.get("localId")
    transfer, label = ld.find(_Q + "jump"), ld.find(_Q + "label")
    transfer.set("label", destination)
    ld.remove(label)
    with pytest.raises(ValueError, match="missing LD jump target"):
        _read(root)
    # This spelling is legal if it is an actual, independently declared label.
    label.set("label", destination)
    ld.append(label)
    restored = _read(root)
    assert f"JMP {destination};" in restored
    assert f"{destination}:" in restored and f"{destination}X:" in restored
    assert _read(_xml(restored)) == restored


def test_jump_condition_cannot_read_an_undeclared_synthetic_edge_instance():
    root = _xml(_HEADER + "IF A THEN JMP Skip; END_IF; Pulse := B; Skip:" + CONFIG)
    guard, operand = root.findall(f".//{_Q}LD/{_Q}contact")
    operand.set("edge", "rising")
    reference = "LDEDGE" + operand.get("localId") + ".Q"
    assert reference in _read(root)
    guard.find(_Q + "variable").text = reference
    with pytest.raises(ValueError):
        _read(root)


@pytest.mark.parametrize("before", [False, True])
def test_rewiring_to_a_for_header_alias_still_checks_its_initializer(before):
    root = _xml(_HEADER + "IF A THEN RETURN; END_IF; FOR I:=1 TO 3 DO Y:=Y+1; END_FOR;" + CONFIG)
    ld = root.find(".//" + _Q + "LD")
    for node in ld:
        node.attrib.pop("executionOrderId", None)
    head = next(n for n in ld if n.tag == _Q + "label" and n.get("label").startswith("FORHEAD"))
    alias = deepcopy(head)
    alias.set("localId", "9001")
    alias.set("label", "Alias1")
    ld.insert(list(ld).index(head) + int(not before), alias)
    # A new target adjacent to the existing header is harmless by itself.
    assert "ALIAS1:" in _read(root)
    transfer = ld.find(_Q + "return")
    transfer.tag = _Q + "jump"
    transfer.set("label", "Alias1")
    with pytest.raises(ValueError, match="initialization"):
        _read(root)
