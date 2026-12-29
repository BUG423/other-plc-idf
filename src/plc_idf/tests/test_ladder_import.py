"""Offline graph import tests, including scans from the local MatIEC compiler.

External-format examples are written independently of the SDK exporter. All
signals are local memory with no physical mappings. Real replay uses 20 ms
IEC scans and compares controller outputs, never vendor software or hardware.
"""
from itertools import product
from pathlib import Path

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.ladder import NS, export_ladder, parse_boolean_st, evaluate_program
from plc_idf.ladder_import import import_ld, parse_ld


def _xml(body, interface=None, *, name="MAIN", namespace=NS, instances=""):
    if interface is None:
        interface = """
        <inputVars><variable name="Go"><type><BOOL/></type></variable>
                   <variable name="Stop"><type><BOOL/></type></variable></inputVars>
        <outputVars><variable name="Run"><type><BOOL/></type></variable></outputVars>"""
    return f"""<project xmlns="{namespace}">
      <types><pous><pou name="{name}" pouType="program">
       <interface>{interface}</interface><body><LD>{body}</LD></body>
      </pou></pous></types>{instances}</project>"""


def _input(*refs, pin=""):
    selector = f' formalParameter="{pin}"' if pin else ""
    wires = "".join(f'<connection refLocalId="{key}"{selector}/>' for key in refs)
    return f"<connectionPointIn>{wires}</connectionPointIn>"


# Go and the feedback contact are parallel upstream of the normally closed Stop.
# XML element order deliberately differs from the wiring. All BOOLs start false.
EXTERNAL = _xml(f"""
<coil localId="50">{_input(40)}<variable>run</variable></coil>
<contact localId="40" negated="1">{_input(20, 30)}<variable>Stop</variable></contact>
<leftPowerRail localId="0"><connectionPointOut/></leftPowerRail>
<contact localId="30">{_input(0)}<variable>RUN</variable></contact>
<contact localId="20">{_input(0)}<variable>Go</variable></contact>
<rightPowerRail localId="60">{_input(50)}</rightPowerRail>
""", namespace="http://www.plcopen.org/xml/tc6_0200")


def test_external_tc6_project_uses_connections_and_case_insensitive_operands():
    data = parse_ld(EXTERNAL)
    assert data["memory_mappings"] == {}
    assert data["task_defaulted"] and data["cycle_ms"] == 20
    assert data["inputs"] == {"Go": "BOOL", "Stop": "BOOL"} and data["outputs"] == {"Run": "BOOL"}
    assert data["networks"] == 1 and data["locals"] == {}
    program = parse_boolean_st(data["source"], extended=True)
    for start, stop, prior in product((True, False), repeat=3):
        assert evaluate_program(program, {"Go": start, "Stop": stop, "Run": prior}) == {
            "Run": (start or prior) and not stop}


def _located(input_address="%ix03.1", output_address="%Q3.1"):
    # Handwritten example with a local intermediate and adjacent logical I/O.
    return _xml(f"""
    <leftPowerRail localId="1"/>
    <contact localId="2">{_input(1)}<variable>HighLevel</variable></contact>
    <coil localId="3" negated="true">{_input(2)}<variable>FillValve</variable></coil>""",
    f"""<localVars>
      <variable name="HighLevel" address="{input_address}"><type><BOOL/></type></variable>
      <variable name="FillValve" address="{output_address}"><type><BOOL/></type></variable>
      <variable name="Spare"><type><BOOL/></type></variable>
    </localVars>""")


def test_optional_logical_mapping_keeps_original_addresses_out_of_source():
    xml = _located()
    with pytest.raises(ValueError, match="--map-io"):
        import_ld(xml)
    result = parse_ld(xml, map_io=True)
    assert result["memory_mappings"] == {"HighLevel": "%ix03.1", "FillValve": "%Q3.1"}
    assert result["inputs"] == {"HighLevel": "BOOL"}
    assert result["outputs"] == {"FillValve": "BOOL"}
    assert result["locals"] == {"Spare": "BOOL"}
    assert result["source"] == import_ld(xml, map_io=True)
    assert "%" not in result["source"] and " AT " not in result["source"]
    mapped = EXTERNAL.replace('name="Go"', 'name="Go" address="%I1.1"')
    mapped = mapped.replace('name="Run"', 'name="Run" address="%QX1.2"')
    assert import_ld(mapped, map_io=True) == import_ld(EXTERNAL)


@pytest.mark.parametrize("xml", [
    _located("%M3.1"), _located("%I3.8"), _located("%IB3.1"), _located("%IX-3.0"),
    _located("%I65536.0"), _located("%I0"), _located("%I0.0;"), _located("%I*"),
    _located().replace("<BOOL/>", "<INT/>", 1),
    _located().replace('name="Spare"', 'name="Spare" address="%I3.1"'),
    _located().replace('name="Spare"', 'name="Spare" address="%qx00003.1"'),
    _located(output_address="%I4.1"),  # coil writes to a mapped input
    EXTERNAL.replace('name="Run"', 'name="Run" address="%IX3.1"'),
    EXTERNAL.replace('name="Go"', 'name="Go" address="%Q3.1"'),
])
def test_logical_mapping_rejects_aliases_invalid_bits_conflicting_io_or_input_writes(xml):
    with pytest.raises(ValueError):
        import_ld(xml, map_io=True)


@pytest.mark.parametrize("flag", [1, "false", None])
def test_logical_mapping_requires_an_explicit_boolean(flag):
    with pytest.raises(ValueError, match="map_io"):
        import_ld(_located(), map_io=flag)


def test_default_export_roundtrip_and_explicit_rebinding():
    path = Path(__file__).resolve().parents[3] / "examples/open_linux/boolean_ladder/main.st"
    code = path.read_text()
    xml = export_ladder(code)["xml"]
    original = parse_boolean_st(code)
    imported = parse_ld(xml)
    assert imported["name"] == imported["original_name"] == "BooleanLadder"
    assert "PROGRAM instance0 WITH scan : BooleanLadder;" in imported["source"]
    source = import_ld(xml, program_name="MAIN", cycle_ms=50)
    assert "T#50ms" in source and "PROGRAM MAIN" in source
    converted = parse_boolean_st(source, extended=True)
    for frame in product((True, False), repeat=4):
        inputs = dict(zip(imported["inputs"], frame))
        assert evaluate_program(converted, inputs) == evaluate_program(original, inputs)


def test_explicit_coil_order_beats_xml_document_order_and_reuses_the_original_wire():
    source = _xml(f"""
    <leftPowerRail localId="1"/>
    <contact localId="2" executionOrderId="1">{_input(1)}<variable>Run</variable></contact>
    <coil localId="4" executionOrderId="3">{_input(2)}<variable>Run</variable></coil>
    <coil localId="3" executionOrderId="2" storage="set">{_input(1)}<variable>Run</variable></coil>
    """)
    program = parse_boolean_st(import_ld(source), extended=True)
    for prior in (False, True):
        assert evaluate_program(program, {"Run": prior})["Run"] == prior


def test_no_execution_id_uses_right_rail_connections_for_set_reset_priority():
    body = f"""
    <leftPowerRail localId="1"/>
    <coil localId="2" storage="reset">{_input(1)}<variable>Run</variable></coil>
    <coil localId="3" storage="set">{_input(1)}<variable>Run</variable></coil>"""
    for a, b in ((2, 3), (3, 2)):
        xml = _xml(body + f'<rightPowerRail localId="4">{_input(a)}{_input(b)}</rightPowerRail>')
        assert evaluate_program(parse_boolean_st(import_ld(xml), extended=True), {})["Run"] == (b == 3)


def _real_replay(toolchain, tmp_path, source, signals, frames):
    backend = OpenLinuxBackend(toolchain, tmp_path / "state")
    path = tmp_path / "main.st"
    path.write_text(source)
    built = backend.build(path, tmp_path / "build", signals=signals)
    assert built["ok"], built
    release = backend.deploy(built["manifest_path"], execute=True)
    replay = backend.replay(release["manifest_path"], frames)
    assert replay["ok"], replay
    return [sample["values"] for sample in replay["samples"]]


def test_real_extended_roundtrip_st_xml_st_order_feedback_and_storage(real_toolchain, tmp_path):
    # BOOL memory only, every 20 ms. Stop wins, release with Go still high
    # starts again. Held stays unchanged when no IF arm matches. No RETAIN.
    code = """PROGRAM MAIN
    VAR_INPUT Go, Stop: BOOL := FALSE; END_VAR
    VAR_OUTPUT Run: BOOL := FALSE; Previous, Held: BOOL := TRUE; END_VAR
    Previous := Held;
    IF Stop THEN Held := FALSE; ELSIF Go THEN Held := TRUE; END_IF;
    Run := (Run OR Go) AND NOT Stop;
    END_PROGRAM"""
    original = parse_boolean_st(code, extended=True)
    xml = export_ladder(code, extended=True)["xml"]
    data = parse_ld(xml)
    frames = [dict(Go=g, Stop=s) for g, s in (
        (False, False), (True, False), (False, False), (True, True),
        (False, False), (True, False), (False, True))]
    signals = {key: data[key] for key in ("inputs", "outputs")}
    observed = _real_replay(real_toolchain, tmp_path, data["source"], signals, frames)
    prior = {}
    for frame, row in zip(frames, observed, strict=True):
        prior = evaluate_program(original, prior | frame)
        assert row == frame | prior


# Trip detects a rising edge, Run follows a 40 ms TON. The timer is called
# once per scan even when its input is false. Inputs and outputs start false.
BLOCK_XML = _xml(f"""
<leftPowerRail localId="1"/>
<contact localId="2">{_input(1)}<variable>Go</variable></contact>
<inVariable localId="3"><expression>T#40ms</expression></inVariable>
<block localId="4" instanceName="Delay" typeName="TON">
  <inputVariables><variable formalParameter="IN">{_input(2)}</variable>
                  <variable formalParameter="PT">{_input(3)}</variable></inputVariables>
  <inOutVariables/><outputVariables>
   <variable formalParameter="Q"><connectionPointOut/></variable>
   <variable formalParameter="ET"><connectionPointOut/></variable>
  </outputVariables>
</block>
<coil localId="5">{_input(4, pin="Q")}<variable>Run</variable></coil>
<contact localId="6" edge="rising">{_input(1)}<variable>Go</variable></contact>
<coil localId="7">{_input(6)}<variable>Trip</variable></coil>
""", interface="""
<inputVars><variable name="Go"><type><BOOL/></type></variable></inputVars>
<localVars><variable name="Delay"><type><derived name="TON"/></type></variable></localVars>
<outputVars><variable name="Run"><type><BOOL/></type></variable>
            <variable name="Trip"><type><BOOL/></type></variable></outputVars>""")


def test_real_external_timer_and_edge_contact(real_toolchain, tmp_path):
    data = parse_ld(BLOCK_XML)
    assert data["locals"] == {"Delay": "TON", "LdEdge6": "R_TRIG"}
    signals = {key: data[key] for key in ("inputs", "outputs")}
    frames = [{"Go": g} for g in (False, True, True, True, False, True)]
    rows = _real_replay(real_toolchain, tmp_path, data["source"], signals, frames)
    assert [row["Trip"] for row in rows] == [False, True, False, False, False, True]
    assert [row["Run"] for row in rows] == [False, False, False, True, False, False]


def test_single_task_binding_and_period_validation():
    task = """<instances><configurations><configuration name="Plant"><resource name="Local">
    <task name="Periodic" interval="T#0.05s" priority="1">
      <pouInstance name="Driver" typeName="MAIN"/>
    </task></resource></configuration></configurations></instances>"""
    source = EXTERNAL.replace("</project>", task + "</project>")
    result = parse_ld(source)
    assert not result["task_defaulted"] and result["cycle_ms"] == 50
    assert "CONFIGURATION Plant" in result["source"] and "PRIORITY := 1" in result["source"]
    adapted = parse_ld(source, program_name="MAIN")
    assert adapted["task_adapted"] and adapted["original_task"]["priority"] == 1
    assert adapted["original_task"]["name"] == "Periodic"
    assert "T#50ms, PRIORITY := 0" in adapted["source"]
    assert "PROGRAM instance0 WITH scan : MAIN;" in adapted["source"]
    with pytest.raises(ValueError, match="conflicts"):
        import_ld(source, cycle_ms=20)
    with pytest.raises(ValueError, match="binding"):
        import_ld(source.replace('typeName="MAIN"', 'typeName="Other"'))
    with pytest.raises(ValueError, match="triggered"):
        import_ld(source.replace('<task name=', '<task single="clock" name='))


@pytest.mark.parametrize("invalid", [
    "", None, "<project/>", "<project", '<!DOCTYPE project [<!ENTITY foo "x">]>' + EXTERNAL,
    EXTERNAL.replace("tc6_0200", "tc6_9999"),
    EXTERNAL.replace('localId="20"', 'localId="30"'),
    EXTERNAL.replace('refLocalId="20"', 'refLocalId="99"'),
    EXTERNAL.replace('refLocalId="20"', 'refLocalId="40"'),
    EXTERNAL.replace('name="Go"', 'name="gO" address="%IX1.0"'),
    EXTERNAL.replace('name="Go"', 'name="STOP"'),
    EXTERNAL.replace('name="Go"', 'name="A;END_PROGRAM"'),
    EXTERNAL.replace("Go</variable>", "Go; Run:=FALSE</variable>"),
    EXTERNAL.replace("run</variable>", "Go</variable>"),
    EXTERNAL.replace('<inputVars>', '<inputVars retain="true">'),
    EXTERNAL.replace('<contact localId="20"', '<contact localId="20" executionOrderId="3"'),
    EXTERNAL.replace('<contact localId="20"', '<contact localId="20" storage="set"'),
    EXTERNAL.replace('negated="1"', 'edge="falling" negated="true"'),
    EXTERNAL.replace('negated="1"', 'negated="maybe"'),
    EXTERNAL.replace("</LD>", '<jump localId="999"/></LD>'),
    EXTERNAL.replace("</LD>", '<contact localId="999"><variable>Go</variable></contact></LD>'),
    EXTERNAL.replace("</body>", "<ST/></body>"),
    EXTERNAL.replace("</pous>", '<pou name="Other" pouType="program"/></pous>'),
    EXTERNAL.replace("</pou>", '<addData><data handleUnknown="implementation"/></addData></pou>'),
    BLOCK_XML.replace("T#40ms", "T#40ms); Run := TRUE; ("),
    BLOCK_XML.replace("T#40ms", "TRUE"),
    BLOCK_XML.replace('refLocalId="4" formalParameter="Q"', 'refLocalId="4"'),
    BLOCK_XML.replace('typeName="TON"', 'typeName="CTU"'),
    BLOCK_XML.replace('formalParameter="PT"', 'formalParameter="EN"'),
])
def test_invalid_or_ambiguous_graphs_fail_before_returning_st(invalid):
    with pytest.raises(ValueError):
        import_ld(invalid)


@pytest.mark.parametrize("options", [
    {"cycle_ms": True}, {"cycle_ms": 0}, {"cycle_ms": 1001},
    {"program_name": "OUTPUT; END_PROGRAM"}, {"program_name": "Run"},
])
def test_invalid_import_options_rejected(options):
    with pytest.raises(ValueError):
        import_ld(EXTERNAL, **options)
