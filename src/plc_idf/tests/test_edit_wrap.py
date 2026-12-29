"""Range wrapping in the source editor and native graph, with local MatIEC replay."""
from __future__ import annotations

import json

import pytest

from plc_idf.edit_model import analyze, apply_edit
from plc_idf.structured_ld import export_graph, import_graph


SOURCE = """(* Local 20 ms scan, all values non-retained.
   MODE chooses a branch, ENABLED gates counting. Counts start at zero.
   Each scan resets TOTAL before the statement selected for wrapping. *)
PROGRAM MAIN
VAR_INPUT
    MODE : INT := 0;
    ENABLED : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    TOTAL : INT := 0;
END_VAR
VAR
    IDX : INT := 0;
END_VAR
TOTAL := 0;
TOTAL := TOTAL + 1; (* one item *)
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""

FOR = {"counter": "IDX", "from": "1", "to": "3"}


def _wrap(source, kind, fields, index=1, **options):
    return apply_edit(source, {"op": "wrap", "network": index, "kind": kind, "fields": fields,
                               "source_sha256": analyze(source)["source_sha256"], **options})


def _nested():
    text = SOURCE
    for kind, fields in [("CASE", {"selector": "MODE", "labels": "1, 3..4"}),
                         ("IF", {"condition": "ENABLED"}), ("FOR", {**FOR, "by": "1"}),
                         ("REPEAT", {"condition": "TOTAL >= 5"}),
                         ("WHILE", {"condition": "TOTAL < 5"})]:
        text = _wrap(text, kind, fields)
    return text


def test_nested_wrappers_reparse_and_native_json_is_byte_exact():
    draft = _nested()
    graph = analyze(draft)
    assert not graph["warnings"]
    first, last = graph["networks"]
    assert first["controls"] == [] and first["wrap_last"] == 0
    assert last["text"] == "TOTAL := TOTAL + 1;" and last["wrap_last"] == 1
    assert [c["kind"] for c in last["controls"]] == ["CASE", "IF", "FOR", "REPEAT", "WHILE"]
    assert last["flow_unknown"] and last["effective_paths"] is None
    assert "TOTAL := TOTAL + 1; (* one item *)\n" in draft
    assert import_graph(json.loads(json.dumps(export_graph(draft)))) == draft


def test_wrapping_siblings_preserves_multiline_statement_comments_and_crlf():
    source = ("IF gate THEN\r\n\tq := a AND\r\n\t    b; // first\r\n"
              "\t(* keep this *)\r\n\tr := q; (* trailing (* inner *)\r\n"
              "     second line *)\r\nELSE\r\n\tr := FALSE;\r\nEND_IF;")
    assert [n["wrap_last"] for n in analyze(source)["networks"]] == [1, 1, 2]
    changed = _wrap(source, "IF", {"condition": "NOT stop"}, 0, last=1)
    assert changed == (source.replace("\tq :=", "\tIF NOT stop THEN\r\n\t\tq :=")
                       .replace("\tr := q;", "\t\tr := q;")
                       .replace("\r\nELSE", "\r\n\tEND_IF;\r\nELSE"))
    assert import_graph(export_graph(changed)) == changed


def test_preview_bounds_include_tail_comments_but_not_the_next_network():
    source = "x := a; (* 🚦 *) // 第一行\r\ny := b; (* (* 嵌套 *) *)\r\nz := c; (* incomplete"
    first, second, broken = analyze(source)["networks"]
    assert first["wrap_last"] == second["wrap_last"] == 1
    assert source[first["end"]:first["wrap_end"]] == " (* 🚦 *) // 第一行"
    assert source[second["end"]:second["wrap_end"]] == " (* (* 嵌套 *) *)"
    assert broken["wrap_last"] is None and broken["wrap_end"] is None
    changed = _wrap(source, "IF", {"condition": "ready"}, 0, last=1)
    suffix = source[second["wrap_end"]:]
    assert changed.endswith("END_IF;" + suffix)


def test_range_indices_stop_at_scopes_islands_and_control_depth():
    source = "x := a; y := b; u := vendor(a); IF a THEN z := b; ELSE q := c; END_IF; w := q;"
    assert [n["wrap_last"] for n in analyze(source)["networks"]] == [1, 1, None, 3, 4, 5]
    for a, b in [(0, 2), (2, 2), (3, 4), (3, 5), (1, 0), (0, True), (1, -1), (0, 99), (0, None)]:
        with pytest.raises(ValueError):
            _wrap(source, "IF", {"condition": "a"}, a, last=b)
    deepest = "IF x THEN " * 16 + "q := a;" + " END_IF;" * 16
    assert analyze(deepest)["networks"][0]["wrap_last"] is None
    with pytest.raises(ValueError):
        _wrap(deepest, "IF", {"condition": "a"}, 0)


def test_wrapping_requires_current_source_identity():
    request = {"op": "wrap", "network": 1, "kind": "IF", "fields": {"condition": "ENABLED"}}
    with pytest.raises(ValueError, match="摘要"):
        apply_edit(SOURCE, request)
    request["source_sha256"] = analyze(SOURCE)["source_sha256"]
    with pytest.raises(ValueError, match="变化"):
        apply_edit(SOURCE + "\n", request)


@pytest.mark.parametrize("kind,fields", [
    ("WHILE", {"condition": "MODE"}), ("IF", {"condition": "unknown"}),
    ("REPEAT", {"condition": "ENABLED; RETURN;"}), ("IF", {"condition": "ENABLED // ignore"}),
    ("IF", {"condition": "TRUE (* hidden *)"}), ("WHILE", {"condition": "TRUE DO EXIT"}),
    ("IF", {"condition": True}), ("IF", {"condition": "ENABLED", "other": "1"}),
    ("CASE", {"selector": "ENABLED", "labels": "1"}), ("CASE", {"selector": "MODE", "labels": "1: q"}),
    ("CASE", {"selector": "MODE", "labels": "1..3, 2"}), ("CASE", {"selector": "MODE", "labels": "50000"}),
    ("FOR", {**FOR, "counter": "MODE"}), ("FOR", {**FOR, "counter": "TOTAL"}),
    ("FOR", {**FOR, "counter": "UNKNOWN"}), ("FOR", {**FOR, "from": "ENABLED"}),
    ("FOR", {**FOR, "to": "32768"}), ("FOR", {**FOR, "by": "2 - 2"}),
    ("FOR", {**FOR, "by": "-0"}), ("FOR", {**FOR, "by": "(0)"}),
    ("FOR", {**FOR, "by": "1.5"}), ("FOR", {**FOR, "by": "0 DO RETURN"}),
    ("FOR", None), ("unknown", {}), ([], {}),
])
def test_bad_fields_fail_before_returning_text(kind, fields):
    with pytest.raises(ValueError):
        _wrap(SOURCE, kind, fields)


def test_existing_jump_target_and_counter_writes_are_protected():
    loop = _wrap(SOURCE, "FOR", {**FOR, "from": "3", "to": "1", "by": "-1"})
    assert "FOR IDX := 3 TO 1 BY -1 DO" in loop
    with pytest.raises(ValueError, match="计数器"):
        _wrap(loop, "FOR", FOR)
    counter = "VAR idx:INT; c:CTU; END_VAR c(CU := TRUE, CV => idx);"
    with pytest.raises(ValueError, match="计数器"):
        _wrap(counter, "FOR", FOR, 0)
    nested = "WHILE run DO EXIT; END_WHILE;"
    with pytest.raises(ValueError, match="EXIT"):
        _wrap(nested, "REPEAT", {"condition": "TRUE"}, 0)
    assert "IF stop THEN" in _wrap(nested, "IF", {"condition": "stop"}, 0)


def test_real_matiec_replays_nested_graph(real_toolchain, tmp_path):
    from plc_idf.backends.open_linux import OpenLinuxBackend

    path = tmp_path / "nested.st"
    path.write_text(import_graph(export_graph(_nested())), encoding="utf-8")
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    signals = {"inputs": {"MODE": "INT", "ENABLED": "BOOL"}, "outputs": {"TOTAL": "INT"}}
    built = backend.build(path, tmp_path / "build", signals=signals)
    assert built["ok"], built
    release = backend.deploy(built["manifest_path"], execute=True)
    frames = [{"MODE": i, "ENABLED": active} for i in range(6) for active in (False, True)]
    replay = backend.replay(release["manifest_path"], frames, timeout_s=5)
    assert replay["ok"], replay
    assert [s["values"]["TOTAL"] for s in replay["samples"]] == [0, 0, 0, 5, 0, 0, 0, 5, 0, 5, 0, 0]
