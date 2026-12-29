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


def _value(key, text, *, order=None):
    identity = "" if order is None else f' executionOrderId="{order}"'
    return f'<inVariable localId="{key}"{identity}><expression>{text}</expression></inVariable>'


def _destination(key, target, ref, *, pin="", order=None):
    identity = "" if order is None else f' executionOrderId="{order}"'
    return (f'<outVariable localId="{key}"{identity}>{_input(ref, pin=pin)}'
            f'<expression>{target}</expression></outVariable>')


def _box(key, name, pins, *, order=None, output="OUT"):
    # Deliberately reverse XML order: the semantic order comes from the names.
    entries = "".join(f'<variable formalParameter="{param}">'
                      f'{_input(ref) if isinstance(ref, int) else _input(ref[0], pin=ref[1])}</variable>'
                      for param, ref in reversed(pins))
    identity = "" if order is None else f' executionOrderId="{order}"'
    return (f'<block localId="{key}" typeName="{name}"{identity}>'
            f'<inputVariables>{entries}</inputVariables><inOutVariables/>'
            f'<outputVariables><variable formalParameter="{output}"><connectionPointOut/>'
            '</variable></outputVariables></block>')


def _signals(inputs, outputs):
    def section(tag, pairs):
        content = "".join(f'<variable name="{name}"><type><{kind}/></type></variable>'
                          for name, kind in pairs.items())
        return f'<{tag}>{content}</{tag}>'
    return section("inputVars", inputs) + section("outputVars", outputs)


def test_real_all_stateless_instructions_in_one_graph(real_toolchain, tmp_path):
    """Independent local graph, 20 ms, positive divisors and in-domain REALs.

    Test noncommuting operands with deliberately shuffled XML. Every expected
    output is computed from this scan's inputs, with no device or retention.
    """
    import math
    from plc_idf.ld_functions import FUNCTION_NAMES
    inputs = {"LeftNum": "INT", "RightNum": "INT", "IndexNum": "INT", "RealArg": "REAL",
              "Wide": "DINT", "Unsigned": "UINT", "BigUnsigned": "UDINT",
              "First": "BOOL", "Second": "BOOL"}
    body = [_value(k, name) for k, name in enumerate(inputs, 1)]
    outputs, checked = {}, {}
    binary = [("IN1", 1), ("IN2", 2)]
    logical = [("IN1", 8), ("IN2", 9)]
    unary = [("IN", 4)]
    body += [_value(10, "INT#1"), _value(11, "REAL#2.0")]

    def add(name, pins, kind, expected):
        suffix = len(outputs)
        key, target = 100 + 2 * suffix, f"Result{suffix}"
        body.extend([_box(key, name, pins), _destination(key + 1, target, key, pin="OUT")])
        outputs[target] = kind
        checked[name] = (target, expected)

    add("ADD", [*binary, ("IN3", 10)], "INT", lambda v: v[1] + v[2] + 1)
    add("SUB", binary, "INT", lambda v: v[1] - v[2])
    add("MUL", binary, "INT", lambda v: v[1] * v[2])
    add("DIV", binary, "INT", lambda v: int(v[1] / v[2]))
    add("MOD", binary, "INT", lambda v: v[1] - int(v[1] / v[2]) * v[2])
    add("MOVE", [("IN", 1)], "INT", lambda v: v[1])
    add("ABS", [("IN", 1)], "INT", lambda v: abs(v[1]))
    add("MIN", binary, "INT", lambda v: min(v[1], v[2]))
    add("MAX", binary, "INT", lambda v: max(v[1], v[2]))
    add("LIMIT", [("MN", 10), ("IN", 1), ("MX", 2)], "INT", lambda v: min(v[2], max(1, v[1])))
    add("SEL", [("G", 8), ("IN0", 1), ("IN1", 2)], "INT", lambda v: v[2] if v[8] else v[1])
    add("MUX", [("K", 3), ("IN0", 1), ("IN1", 2), ("IN2", 10)], "INT",
        lambda v: (v[1], v[2], 1)[v[3]])
    add("GT", binary, "BOOL", lambda v: v[1] > v[2])
    add("GE", binary, "BOOL", lambda v: v[1] >= v[2])
    add("LT", binary, "BOOL", lambda v: v[1] < v[2])
    add("LE", binary, "BOOL", lambda v: v[1] <= v[2])
    add("EQ", binary, "BOOL", lambda v: v[1] == v[2])
    add("NE", binary, "BOOL", lambda v: v[1] != v[2])
    add("NOT", [("IN", 8)], "BOOL", lambda v: not v[8])
    add("AND", logical, "BOOL", lambda v: v[8] and v[9])
    add("OR", logical, "BOOL", lambda v: v[8] or v[9])
    add("XOR", logical, "BOOL", lambda v: v[8] != v[9])
    add("EXPT", [("IN1", 4), ("IN2", 11)], "REAL", lambda v: v[4] ** 2)
    for name, fn in (("SIN", math.sin), ("COS", math.cos), ("TAN", math.tan),
                     ("ASIN", math.asin), ("ACOS", math.acos), ("ATAN", math.atan),
                     ("SQRT", math.sqrt), ("LN", math.log), ("LOG", math.log10), ("EXP", math.exp)):
        add(name, unary, "REAL", lambda v, fn=fn: fn(v[4]))
    kinds = {"INT": 2, "REAL": 4, "DINT": 5, "UINT": 6, "UDINT": 7}
    for source, ref in kinds.items():
        for dest in kinds:
            if dest == source:
                continue
            add(f"{source}_TO_{dest}", [("IN", ref)], dest,
                lambda v, k=ref, to=dest: float(v[k]) if to == "REAL" else round(v[k]))
    assert set(checked) == FUNCTION_NAMES
    data = parse_ld(_xml("".join(body), _signals(inputs, outputs)))
    rows = [(7, 3, 0, .25, 10, 11, 12, True, False),
            (-8, 3, 1, .75, 20, 21, 22, False, True),
            (4, 4, 2, .125, 30, 31, 32, True, True),
            (2, 5, 1, .875, 15, 16, 17, False, False)]
    frames = [dict(zip(inputs, row, strict=True)) for row in rows]
    observed = _real_replay(real_toolchain, tmp_path, data["source"],
                            {"inputs": inputs, "outputs": outputs}, frames)
    for raw, sample in zip(rows, observed, strict=True):
        for name, (target, expected) in checked.items():
            value = expected((None, *raw))
            if outputs[target] == "REAL":
                assert sample[target] == pytest.approx(value, abs=2e-6), name
            else:
                assert sample[target] == value, name


def _connected_graph():
    # Read Total before updating it, fan out old Total over a connector.
    # The graph is stored in reverse XML order to test explicit execution.
    nodes = [
        _value(1, "Total", order=1),
        f'<connector localId="2" name="OldTotal">{_input(1)}</connector>',
        '<continuation localId="3" name="oldtotal"><connectionPointOut/></continuation>',
        '<continuation localId="4" name="OldTotal"><connectionPointOut/></continuation>',
        _value(5, "Increment", order=2),
        _box(6, "ADD", [("IN1", 3), ("IN2", 5)], order=3),
        _destination(7, "Total", 6, order=4),
        _destination(8, "Earlier", 4, order=5),
        _value(9, "Total", order=6),
        _value(10, "5", order=7),
        _box(11, "GE", [("IN1", 9), ("IN2", 10)], order=8),
        f'<coil localId="12" executionOrderId="9">{_input(11, pin="OUT")}<variable>High</variable></coil>',
        f'<rightPowerRail localId="13">{_input(12)}</rightPowerRail>']
    return _xml("".join(reversed(nodes)), _signals({"Increment": "DINT"},
                {"Total": "DINT", "Earlier": "DINT", "High": "BOOL"}))


def test_real_connected_graph_keeps_prewrite_values_and_reads_updated_coil(real_toolchain, tmp_path):
    data = parse_ld(_connected_graph())
    assert "DINT#5" in data["source"]
    frames = [{"Increment": n} for n in (2, 3, 1, -4)]
    rows = _real_replay(real_toolchain, tmp_path, data["source"],
                        {k: data[k] for k in ("inputs", "outputs")}, frames)
    assert [(s["Earlier"], s["Total"], s["High"]) for s in rows] == [
        (0, 2, False), (2, 5, True), (5, 6, True), (6, 2, False)]


def test_literal_backpropagation_nested_functions_and_case_insensitive_pins():
    body = (_value(1, "5") + _value(2, "6") + _value(3, "2")
            + _box(4, "add", [("in1", 1), ("In2", 2)], output="")
            + _box(5, "DIV", [("IN1", (4, "OUT")), ("IN2", 3)])
            + _destination(6, "Result", 5))
    code = import_ld(_xml(body, _signals({}, {"Result": "UINT"})))
    assert "LdValue4 := ADD(UINT#5, UINT#6);" in code
    assert "LdValue5 := DIV(LdValue4, UINT#2);" in code
    assert "Result := LdValue5;" in code


def test_explicit_order_on_calls_and_assignments_with_fb_fanout():
    # A single timer instance drives SEL and a coil. The latter two consumers
    # read one Q. Their order must not move the call after the first consumer.
    body = (f'<leftPowerRail localId="1"/><inVariable localId="2"><expression>T#20ms</expression></inVariable>'
            f'<block localId="3" typeName="TON" instanceName="Delay" executionOrderId="1">'
            f'<inputVariables><variable formalParameter="IN">{_input(1)}</variable>'
            f'<variable formalParameter="PT">{_input(2)}</variable></inputVariables>'
            '<outputVariables><variable formalParameter="Q"/><variable formalParameter="ET"/>'
            '</outputVariables></block>'
            + _value(4, "3") + _value(5, "5")
            + _box(6, "SEL", [("G", (3, "Q")), ("IN0", 4), ("IN1", 5)], order=2)
            + _destination(7, "Quantity", 6, order=3)
            + f'<coil localId="8" executionOrderId="4">{_input(3, pin="Q")}<variable>Running</variable></coil>')
    interface = _signals({}, {"Quantity": "INT", "Running": "BOOL"}) + (
        '<localVars><variable name="Delay"><type><derived name="TON"/></type></variable></localVars>')
    code = import_ld(_xml(body, interface))
    assert code.count("Delay(") == 1 and code.count("Delay.Q") == 2
    assert "SEL(Delay.Q, INT#3, INT#5)" in code
    with pytest.raises(ValueError):
        import_ld(_xml(body.replace('executionOrderId="1"', 'executionOrderId="5"'), interface))


@pytest.mark.parametrize("before,after", [
    ('name="oldtotal"', 'name="missing"'),
    ('<continuation localId="3"', '<connector localId="3"'),
    ('refLocalId="1"', 'refLocalId="3"'),
    ('refLocalId="3"', 'refLocalId="2"'),
    ('executionOrderId="1"', 'executionOrderId="10"'),
    ('typeName="GE"', 'typeName="GT" instanceName="Fake"'),
    ('typeName="GE"', 'typeName="Custom"'),
    ('typeName="GE"', 'typeName="OR"'),
    ('typeName="ADD"', 'typeName="AND"'),
    ('typeName="ADD"', 'typeName="SEL"'),
    ('typeName="ADD"', 'typeName="MOVE"'),
    ('formalParameter="IN2"', 'formalParameter="IN1"'),
    ('formalParameter="IN1"', 'formalParameter="EN"'),
    ('formalParameter="OUT"', 'formalParameter="ENO"'),
    ('<inOutVariables/>', '<inOutVariables><variable formalParameter="X"/></inOutVariables>'),
    ('<expression>5</expression>', '<expression>INT#5</expression>'),
    ('<expression>5</expression>', '<expression>5.25</expression>'),
    ('<expression>5</expression>', '<expression>2147483648</expression>'),
    ('<expression>5</expression>', '<expression>5); Total:=99; (*</expression>'),
])
def test_invalid_stateless_functions_and_connections_fail_closed(before, after):
    xml = _connected_graph()
    assert before in xml
    with pytest.raises(ValueError):
        import_ld(xml.replace(before, after))


def test_ambiguous_comparison_requires_explicit_width_for_numeric_literals():
    source = _xml(_value(1, "10") + _value(2, "20")
                  + _box(3, "LT", [("IN1", 1), ("IN2", 2)]) + _destination(4, "Test", 3),
                  _signals({}, {"Test": "BOOL"}))
    with pytest.raises(ValueError, match="ambiguous"):
        import_ld(source)
    assert "(INT#10) < (INT#20)" in import_ld(source.replace(">10<", ">INT#10<"))


def test_signature_interface_checks_selector_arity_and_conversions():
    from plc_idf.ld_functions import function_pins, function_result
    assert function_pins("MUX", 4) == ("K", "IN0", "IN1", "IN2")
    assert function_result("SEL", ("BOOL", "UINT", "UINT")) == "UINT"
    assert function_result("DINT_TO_REAL", ("DINT",)) == "REAL"
    assert function_result("NE", ("INT", "INT")) == "BOOL"
    for name, kinds in (("MUX", ["BOOL", "REAL", "REAL"]), ("ADD", ["INT", "DINT"]),
                        ("MAX", ["INT"] * 33), ("MOD", ["REAL", "REAL"]),
                        ("AND", ["INT", "INT"]), ("LE", ["BOOL", "BOOL"]),
                        ("DELAY", ["INT"]), ("REAL_TO_INT", ["DINT"])):
        with pytest.raises(ValueError):
            function_result(name, kinds)


def test_real_wide_counters_and_mat_iec_control_blocks(real_toolchain, tmp_path):
    """Use MatIEC's library blocks with explicit 20 ms timing and a reset scan.

    The analog ramp, integral and derivative use unitless test inputs. PID
    stays in manual mode. This verifies wiring and state, not a tuned loop.
    """
    inputs = {"Pulse": "BOOL", "Clear": "BOOL", "Level": "REAL"}
    values = ["Pulse", "Clear", "Level", "FALSE", "TRUE", "REAL#0.0", "REAL#1.0",
              "T#20ms", "T#40ms", "DINT#3", "UDINT#3", "REAL#0.25"]
    body = [_value(i, value) for i, value in enumerate(values, 1)]
    locals_, outputs = [], {}

    def fb(name, pins, output, target, kind):
        key = 20 + len(outputs) * 2
        instance = f"Unit{key}"
        locals_.append(f'<variable name="{instance}"><type><derived name="{name}"/></type></variable>')
        box = _box(key, name, pins.items(), output=output)
        body.append(box.replace("<block ", f'<block instanceName="{instance}" '))
        body.append(_destination(key + 1, target, key, pin=output))
        outputs[target] = kind

    for width, pv in (("DINT", 10), ("UDINT", 11)):
        fb("CTU_" + width, {"CU": 1, "R": 2, "PV": pv}, "CV", "Up" + width, width)
        fb("CTD_" + width, {"CD": 1, "LD": 2, "PV": pv}, "CV", "Down" + width, width)
        fb("CTUD_" + width, {"CU": 1, "CD": 4, "R": 2, "LD": 4, "PV": pv},
           "CV", "Both" + width, width)
    fb("HYSTERESIS", {"XIN1": 3, "XIN2": 7, "EPS": 12}, "Q", "Band", "BOOL")
    fb("SEMA", {"CLAIM": 1, "RELEASE": 2}, "BUSY", "Held", "BOOL")
    fb("RAMP", {"RUN": 1, "X0": 6, "X1": 7, "TR": 9, "CYCLE": 8}, "XOUT", "Rise", "REAL")
    fb("INTEGRAL", {"RUN": 5, "R1": 2, "XIN": 7, "X0": 6, "CYCLE": 8}, "XOUT", "Area", "REAL")
    fb("DERIVATIVE", {"RUN": 1, "XIN": 3, "CYCLE": 8}, "XOUT", "Rate", "REAL")
    fb("PID", {"AUTO": 4, "PV": 3, "SP": 6, "X0": 7, "KP": 7, "TR": 7, "TD": 6, "CYCLE": 8},
       "XOUT", "Manual", "REAL")
    interface = _signals(inputs, outputs) + "<localVars>" + "".join(locals_) + "</localVars>"
    data = parse_ld(_xml("".join(body), interface))
    frames = [dict(Pulse=p, Clear=c, Level=n) for p, c, n in (
        (False, True, 0.), (True, False, 2.), (True, False, 1.), (True, False, .5),
        (False, False, .5), (True, False, 1.), (False, True, 0.))]
    rows = _real_replay(real_toolchain, tmp_path, data["source"],
                        {"inputs": inputs, "outputs": outputs}, frames)
    for width in ("DINT", "UDINT"):
        for direction in ("Up", "Both"):
            assert [s[direction + width] for s in rows] == [0, 1, 1, 1, 1, 2, 0]
        assert [s["Down" + width] for s in rows] == [3, 2, 2, 2, 2, 1, 3]
    assert [r["Held"] for r in rows] == [False, True, True, True, True, True, False]
    assert [r["Band"] for r in rows] == [False, True, True, False, False, False, False]
    assert [r["Area"] for r in rows] == pytest.approx([0., .02, .04, .06, .08, .10, 0.])
    assert [r["Rise"] for r in rows] == pytest.approx([0., 0., .5, 1., 0., 0., 0.])
    assert rows[1]["Rate"] == pytest.approx(30.)
    assert all(r["Manual"] == pytest.approx(1.) for r in rows)
