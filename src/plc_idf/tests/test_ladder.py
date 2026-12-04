"""Boolean ST/LD equivalence and unsupported-source refusal, no PLC access."""
from itertools import product
import json
import xml.etree.ElementTree as ET

import pytest

from plc_idf.ladder import (NS, LadderError, evaluate_program, export_files,
                           export_ladder, parse_boolean_st, validate_plcopen_xml)


def evaluate_ld(xml, values):
    """Independent LD connection-graph evaluator for exported contacts/coils."""
    root = ET.fromstring(xml)
    q = lambda tag: f"{{{NS}}}{tag}"
    env = {}
    for variable in root.findall(f".//{q('interface')}/*/{q('variable')}"):
        initial = variable.find(f"{q('initialValue')}/{q('simpleValue')}")
        env[variable.get('name').casefold()] = initial is not None and initial.get('value') == 'true'
    env.update({key.casefold(): value for key,value in values.items()})
    body = root.find(f".//{q('body')}/{q('LD')}")
    nodes = {node.get('localId'):node for node in body}
    def power(ident):
        node = nodes[ident]
        if node.tag == q('leftPowerRail'): return True
        incoming = any(power(conn.get('refLocalId')) for conn in node.findall(f"{q('connectionPointIn')}/{q('connection')}"))
        if node.tag == q('contact'):
            state = env[node.find(q('variable')).text.casefold()]
            return incoming and (not state if node.get('negated') == 'true' else state)
        return incoming
    return {node.find(q('variable')).text:power(ident) for ident,node in nodes.items() if node.tag == q('coil')}


@pytest.mark.parametrize('expression,expected', [
    ('A AND B', lambda a,b,c:a and b),
    ('A OR B', lambda a,b,c:a or b),
    ('A OR B AND NOT C', lambda a,b,c:a or (b and not c)),
    ('NOT (A OR (B AND C))', lambda a,b,c:not (a or (b and c))),
    ('NOT (A AND B) OR C', lambda a,b,c:not (a and b) or c),
    ('(A OR B) AND (A OR C)', lambda a,b,c:(a or b) and (a or c)),
    ('A AND NOT A', lambda a,b,c:False),
    ('A OR NOT A', lambda a,b,c:True),
    ('TRUE', lambda a,b,c:True),
    ('FALSE', lambda a,b,c:False),
    ('NOT NOT A', lambda a,b,c:a),
])
def test_truth_tables_match_st_and_exported_xml_graph(expression, expected):
    source = f'PROGRAM Main VAR_INPUT A,B,C:BOOL; END_VAR VAR_OUTPUT Q:BOOL; END_VAR Q := {expression}; END_PROGRAM'
    program = parse_boolean_st(source)
    result = export_ladder(source)
    for a,b,c in product((False,True),repeat=3):
        inputs = {'A':a,'B':b,'C':c}
        target = {'Q':expected(a,b,c)}
        assert evaluate_program(program, inputs) == target
        assert evaluate_ld(result['xml'], inputs) == target
    assert validate_plcopen_xml(result['xml'])['ok']
    svg = ET.fromstring(result['svg'])
    assert svg.tag == '{http://www.w3.org/2000/svg}svg'
    assert not list(svg.iter('{http://www.w3.org/2000/svg}script'))


def test_case_insensitivity_comments_and_multiple_independent_coils():
    source='''PROGRAM Motor
    VAR_INPUT Start, STOP: BOOL; END_VAR
    VAR_OUTPUT MotorRun, Lamp: BOOL; END_VAR
    (* nested (* comment *) allowed *)
    motorrun := start AND NOT stop; // series
    lamp := START OR STOP;
    END_PROGRAM'''
    result = export_ladder(source)
    assert evaluate_ld(result['xml'], {'start':True,'stop':False}) == {'MotorRun':True,'Lamp':True}
    assert result['model']['program'] == 'Motor'
    assert len(result['model']['networks']) == 2


@pytest.mark.parametrize('source', [
    'Q := A + B;', 'Q := A > B;', 'Q := SomeFB(A);', 'Q := A XOR B;',
    'IF A THEN Q := TRUE; END_IF;', 'FOR i := 0 TO 4 DO Q := A; END_FOR;',
    'PROGRAM X VAR A: REAL; END_VAR Q := A; END_PROGRAM',
    'PROGRAM X VAR_INPUT A: BOOL; END_VAR Q := A; END_PROGRAM',
    'PROGRAM X VAR A: BOOL := 1; END_VAR Q := A; END_PROGRAM',
    'Q := Q OR A;', 'P := A; Q := P;', 'Q := A; q := B;',
    'Q := Matrix[0];', 'Q := Device.Start;', 'Q := A; END_PROGRAM',
    'PROGRAM X VAR_INPUT Q:BOOL; END_VAR Q := TRUE; END_PROGRAM',
    '(* unterminated', 'Q := (A AND B;', 'Q := A; garbage', '',
])
def test_unsupported_or_ambiguous_semantics_are_refused(source):
    with pytest.raises(LadderError): export_ladder(source)


def test_expansion_bound_refuses_large_parallel_product():
    expression=' AND '.join(f'(A{i} OR B{i})' for i in range(9))
    with pytest.raises(LadderError, match='expansion'): export_ladder('Q := '+expression+';')


def test_false_helper_does_not_shadow_user_variable():
    result=export_ladder('Q := FALSE; R := _plcidf_false;')
    assert evaluate_ld(result['xml'], {'_plcidf_false':True}) == {'Q':False,'R':True}


def test_file_export_is_new_only_and_does_not_claim_compilation(tmp_path):
    source=tmp_path/'main.st';source.write_text('Q := A AND NOT B;')
    destination=tmp_path/'ladder'
    result=export_files(source,destination)
    assert result['ok'] and not result['device_access'] and not result['device_compilation_verified']
    assert set(p.name for p in destination.iterdir()) == {'program.ld.xml','program.ld.svg','ladder.json'}
    assert json.loads((destination/'ladder.json').read_text())['source_sha256']
    before=(destination/'program.ld.xml').read_bytes()
    with pytest.raises(FileExistsError): export_files(source,destination)
    assert (destination/'program.ld.xml').read_bytes() == before
    assert source.read_text() == 'Q := A AND NOT B;'


def test_invalid_source_creates_no_output_directory(tmp_path):
    source=tmp_path/'main.st';source.write_text('Q := 17.5;')
    with pytest.raises(LadderError):export_files(source,tmp_path/'output')
    assert not (tmp_path/'output').exists()


def test_internal_xml_validation_rejects_broken_reference_duplicate_id_and_nonbool():
    xml=export_ladder('Q := A;')['xml']
    with pytest.raises(LadderError):validate_plcopen_xml(xml.replace('refLocalId="1"','refLocalId="9999"'))
    with pytest.raises(LadderError):validate_plcopen_xml(xml.replace('localId="2"','localId="1"'))
    with pytest.raises(LadderError):validate_plcopen_xml(xml.replace('<BOOL />','<INT />',1))


def test_boolean_inputs_cannot_silently_coerce_numbers():
    program=parse_boolean_st('Q := A;')
    with pytest.raises(LadderError):evaluate_program(program,{'A':1})
    with pytest.raises(LadderError):evaluate_program(program,{'A':True,'a':False})
