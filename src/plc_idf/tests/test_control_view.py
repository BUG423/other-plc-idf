"""Combined source and graph projection for structured, read-only monitoring.

No I/O. These assertions cover position, order and the distinction between
a declared interface, an actual sample, and an unrecoverable read.
"""
from plc_idf.edit_model import analyze
from plc_idf.tests.test_edit_model import CONTROL
from plc_idf.tests.test_scan_trace import COMPOSITES
from plc_idf.watch import _projection


def test_control_graph_is_shared_with_the_read_only_view():
    result = _projection(CONTROL)
    assert result["networks"] == analyze(CONTROL)["networks"]
    assert result["networks"][1]["kind"] == "jump"
    assert result["networks"][2]["flow_unknown"]
    assert [c["kind"] for c in result["networks"][2]["controls"]] == ["CASE","FOR"]
    assert result["declared"] == {"MODE":"INT","CUT":"BOOL","TOTAL":"INT","IDX":"INT"}
    assert "values" not in result


def test_declared_pins_are_not_synthesized_samples():
    data = _projection(COMPOSITES)
    assert data["declared"]["WRAP.OUT_OK"] == "BOOL"
    assert data["declared"]["SENSOR.V[-1]"] == "INT"
    assert data["declared"]["GRID[-1,5]"] == "REAL"
    assert "watch_types" not in data and "values" not in data


def test_computed_subscript_does_not_claim_a_static_read():
    data = _projection("PROGRAM MAIN VAR I:INT; B:ARRAY[1..4] OF BOOL; Y:BOOL; END_VAR Y:=B[I]; END_PROGRAM")
    assert data["networks"][0]["paths"][0][0]["unobserved"]
    assert "B[I]" not in data["declared"] and "B[1]" in data["declared"]
    assert data["indexed"] == {"1":["B"]}
