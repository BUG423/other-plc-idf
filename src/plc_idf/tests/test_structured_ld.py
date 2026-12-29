"""Native graph serialization, edit boundaries and local MatIEC evidence."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from plc_idf.structured_ld import SCHEMA, export_graph, import_graph


EXAMPLES = Path(__file__).resolve().parents[3] / "examples/open_linux"


def _source(name="structured"):
    return (EXAMPLES / name / "main.st").read_bytes().decode("utf-8")


def _transport(graph):
    return json.loads(json.dumps(graph, ensure_ascii=False, sort_keys=True))


@pytest.mark.parametrize("name", ["structured", "motor", "analog_hysteresis", "counter", "boolean_ladder"])
def test_byte_exact_examples_after_sorted_json(name):
    for text in (_source(name), _source(name).replace("\n", "\r\n")):
        doc = export_graph(text)
        assert doc["schema"] == SCHEMA == "plcidf.structured-ld.v1"
        assert "source" not in doc and all("st" not in n for n in doc["networks"])
        assert import_graph(_transport(doc)).encode() == text.encode()


def test_real_nodes_and_shared_control_headers_generate_source():
    text = _source()
    doc = export_graph(text)
    assert {c["kind"] for c in doc["controls"]} == {
        "CASE", "MATCH", "FOR", "IF", "WHILE", "REPEAT", "DEFAULT"}
    assert [n["target"] for n in doc["networks"] if n["kind"] == "jump"] == ["EXIT", "RETURN"]
    dynamic = next(n for n in doc["networks"] if n.get("rhs") == "TOTAL_G + TRAY[IDX]")
    loop = doc["controls"][dynamic["parent"]]
    assert loop["kind"] == "FOR" and doc["controls"][loop["parent"]]["kind"] == "MATCH"
    loop["fields"]["to"] = "2"
    dynamic["target"] = "PEAK_G"
    dynamic["rhs"] = "TRAY[IDX]"
    assert import_graph(doc) == text.replace("1 TO 3 DO", "1 TO 2 DO").replace(
        "TOTAL_G := TOTAL_G + TRAY[IDX];", "PEAK_G := TRAY[IDX];")


def test_named_positional_blocks_and_opaque_statement_spans():
    text = ("PROGRAM MAIN VAR a,b:BOOL; t:TON; END_VAR\n"
            "t(In (* note *) := a, Pt:=T#20ms, q=>b);\n"
            "t(b, T#20ms);\n"
            "b := Vendor('END_IF;'); // leave alone\nEND_PROGRAM")
    doc = export_graph(text)
    named, positional, other = doc["networks"]
    assert other["kind"] == "st" and other["st"] == "b := Vendor('END_IF;');"
    assert import_graph(doc) == text
    named["pins"]["PT"] = "T#80ms"
    named["outputs"]["Q"] = "a"
    positional["pins"]["IN"] = "NOT b"
    assert import_graph(_transport(doc)) == text.replace("Pt:=T#20ms, q=>b", "Pt:=T#80ms, q=>a").replace(
        "t(b,", "t(NOT b,")


@pytest.mark.parametrize("damage", [
    lambda g: g.update(schema="plcidf.structured-ld.v2"),
    lambda g: g.update(untrusted_payload="Q := 1;"),
    lambda g: g.update(prefix=g["prefix"] + "VALID := TRUE;"),
    lambda g: g.update(suffix="END_PROGRAM extra"),
    lambda g: g["networks"][0].update(rhs="0; VALID := TRUE"),
    lambda g: g["networks"][0].update(rhs="other"),
    lambda g: g["networks"][0].update(target="A_G"),
    lambda g: g["networks"][0].update(parent=1),
    lambda g: g["networks"][0].update(gaps=[" (*", " ", ""]),
    lambda g: g["controls"][2].update(parent=2),
    lambda g: g["controls"][1]["fields"].update(labels="0..2"),
    lambda g: g["controls"][3]["fields"].update(condition="UNDECLARED"),
    lambda g: g["controls"][2]["fields"].update(to="3 DO EXIT; END_FOR; FOR i := 1 TO 2"),
    lambda g: g["flow"].append(["network", 2000, ""]),
    lambda g: g["flow"].append(["syntax", "VENDOR", ""]),
    lambda g: g["flow"].pop(0),
    lambda g: g.update(flow=[["network", 0, " "]] * 5000),
    lambda g: g.update(prefix="." * 131073),
])
def test_boundary_tampering_and_untrusted_metadata_are_rejected(damage):
    graph = export_graph(_source())
    damage(graph)
    with pytest.raises(ValueError):
        import_graph(graph)


@pytest.mark.parametrize("bad", ["", "EXIT;", "IF a THEN q := b;", "Q := A; (*", "Q := Vendor(x;",
                                 "Q := Vendor(x]);", "Q := A; VAR b: BOOL; END_VAR",
                                 "PROGRAM X Q := A; END_PROGRAM PROGRAM Y Q := A; END_PROGRAM"])
def test_uncertain_program_boundary_rejected(bad):
    with pytest.raises(ValueError):
        export_graph(bad)


def test_real_matiec_native_roundtrip_and_changed_loop(real_toolchain, tmp_path):
    """Compile both sides of the interchange and compare scan outputs."""
    from plc_idf.backends.open_linux import OpenLinuxBackend

    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    source = _source()
    manifest = json.loads((EXAMPLES / "structured" / "plcidf.json").read_text())
    frames = [{"MODE": mode, "A_G": 10, "B_G": 15, "C_G": 20, "TARGET_G": 25, "REVERSE": reverse}
              for mode in (0, 1, 2, 3, 4) for reverse in (False, True)]

    def replay(text, name):
        path = tmp_path / (name + ".st")
        path.write_text(text, encoding="utf-8")
        build = backend.build(path, tmp_path / name, signals=manifest["signals"])
        assert build["ok"], build
        installed = backend.deploy(build["manifest_path"], execute=True)
        result = backend.replay(installed["manifest_path"], frames, timeout_s=5)
        assert result["ok"], result
        return [sample["values"] for sample in result["samples"]]

    original = replay(source, "original")
    graph = _transport(export_graph(source))
    assert replay(import_graph(graph), "roundtrip") == original
    loop = next(c for c in graph["controls"] if c["kind"] == "FOR")
    loop["fields"]["to"] = "2"
    changed = replay(import_graph(graph), "changed")
    assert [v["TOTAL_G"] for v in original[:2]] == [45, 45]
    assert [v["TOTAL_G"] for v in changed[:2]] == [25, 35]
    assert changed[2:] == original[2:]
