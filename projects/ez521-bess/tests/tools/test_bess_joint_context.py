"""Decode actual generated-ST/native-MAIN publications; no device/network I/O.

The fixture compiles the existing complete native MAIN and genuine generated
QP/safety with fake vendor TCP functions. Context bytes come from publish(),
not a Python mirror of its layout or either controller algorithm.
"""
from pathlib import Path
import json
import shutil
import struct
import subprocess

import pytest

from tools import bess_joint_context as context
from tests.tools.test_bess_native_joint_client import HARNESS

ROOT = Path(__file__).resolve().parents[2]
MATIEC = Path.home()/'.cache/plcidf/matiec'


@pytest.fixture(scope='module')
def actual_contexts(tmp_path_factory):
    if not shutil.which('cc') or not (MATIEC/'bin/iec2c').is_file():
        pytest.skip('existing MatIEC/host compiler required; no installation')
    directory = tmp_path_factory.mktemp('joint-context-real-main')
    shell = HARNESS.rsplit('int main(', 1)[0] + r'''
int main(int argc,char**argv) {
    assert(argc==2);int scenario=atoi(argv[1]);
    memset((void*)PLCIDF_CLIENT_STORE,0xa5,4000);
    measurements[0]=.8870623427297492;measurements[1]=1.9578836876427383;
    measurements[2]=.2789434263794131;measurements[3]=1.6398096405721376;
    measurements[4]=.6;measurements[5]=0;measurements[6]=0;
    if(scenario==0) {measurements[0]=1;measurements[1]=.5;measurements[2]=.2;measurements[3]=.5;}
    until_cycles(2);
    if(scenario==2) {measurements[4]=.11;until_cycles(3);}
    if(scenario==3) {until_cycles(4);}
    for(unsigned i=120;i<200;i++)printf("%02x",PLCIDF_CLIENT_IO[i]);
    puts("");return 0;
}
'''
    harness = directory/'harness.c'
    harness.write_text(shell)
    results = {}
    source = (ROOT/'application/variants/open_linux/bess_joint_pq/main.st').read_text()
    safety = (ROOT/'application/variants/open_linux/bess_joint_pq/safety.st').read_bytes()
    for profile in context.PROFILES:
        build = directory/profile
        build.mkdir()
        generated = build/'generated'
        generated.mkdir()
        variant = source
        if profile == 'voltage':
            assert source.count('rWVoltage : REAL := 1.0;') == 1
            variant = variant.replace('rWVoltage : REAL := 1.0;', 'rWVoltage : REAL := 10.0;')
        if profile == 'slew':
            assert source.count('rWSlew : REAL := 0.02;') == 1
            variant = variant.replace('rWSlew : REAL := 0.02;', 'rWSlew : REAL := 0.2;')
        st = build/'combined.st'
        st.write_bytes(safety+b'\n'+variant.encode())
        p = subprocess.run([str(MATIEC/'bin/iec2c'),'-I',str(MATIEC/'lib'),
            '-T',str(generated),str(st)],capture_output=True,text=True,timeout=30)
        assert p.returncode == 0, p.stderr[-3000:]
        binary = build/'harness'
        args = ['cc','-std=c11','-O2','-fno-math-errno','-fsanitize=undefined',
            '-fno-sanitize-recover=all','-DPLCIDF_CLIENT_ENABLE=1',
            '-DPLCIDF_CLIENT_MAX_CYCLES=0','-DPLCIDF_CLIENT_STARTUP_RECONNECT=1',
            '-I',str(ROOT/'tools'),'-I',str(generated),'-I',str(MATIEC/'lib/C'),str(harness),
            *[str(ROOT/'tools'/(name+'.c')) for name in ('bess_native_modbus_client',
                'bess_native_raw_tcp_hal','bess_native_joint_control_adapter','bess_native_bess_model')],
            '-lm','-o',str(binary)]
        p = subprocess.run(args,capture_output=True,text=True,timeout=30)
        assert p.returncode == 0, p.stderr[-4000:]
        for scenario in range(4):
            p = subprocess.run([str(binary),str(scenario)],capture_output=True,text=True,timeout=10)
            assert p.returncode == 0, p.stderr[-3000:]
            results[profile,scenario] = bytes.fromhex(p.stdout.strip())
    return results


@pytest.mark.parametrize('profile',tuple(context.PROFILES))
@pytest.mark.parametrize('scenario',range(4))
def test_actual_native_context_matches_independent_golden(actual_contexts,profile,scenario):
    decoded = context.decode_context(actual_contexts[profile,scenario])
    evidence = context.compare_golden(decoded,profile)
    assert evidence['ok'], evidence
    assert evidence['read_only'] and not evidence['device_access'] and evidence['plc_writes'] == 0
    assert evidence['safety']['commands_compared']
    if scenario == 2:
        assert decoded['optimizer']['status'] == 'INFEASIBLE'
        assert decoded['optimizer']['p_cmd'] is None
        assert decoded['optimizer']['numeric_placeholders'] == {'p_cmd':0,'q_cmd':0}
        assert decoded['safety']['status'] == 'SOC_PROTECTIVE_P_ZERO'
        assert not evidence['qp']['commands_compared']


def test_full_io_and_word_inputs_are_exactly_the_same_snapshot(actual_contexts):
    raw = actual_contexts['balanced',1]
    decoded = context.decode_context(raw)
    io = bytes(120)+raw+bytes(144)
    assert context.decode_context(io) == decoded
    assert context.decode_context(list(struct.unpack('<172H',io))) == decoded
    assert context.decode_context(tuple(struct.unpack('<40H',raw))) == decoded
    assert decoded['measurement']['v'] == struct.unpack('>f',struct.pack('>f',.8870623427297492))[0]
    assert decoded['measurement']['feedback_source'] == 'estimated'
    assert decoded['measurement']['p_previous'] == 0


@pytest.mark.parametrize('index,value',[(0,0),(2,2),(3,1),(3,99),(4,2),(4,8),
    (5,0),(5,1),(5,39),(5,22),(6,0),(7,0),(8,0),(9,0),(36,727),(37,0),(39,0)])
def test_torn_foreign_uncomputed_or_invalid_fields_are_rejected(actual_contexts,index,value):
    words = list(struct.unpack('<40H',actual_contexts['balanced',1]))
    if index in (0,6,7,8,9):
        if index in (0,6,8):
            words[index+1] = 0
        if index in (7,9):
            words[index-1] = 0
    words[index] = value
    with pytest.raises(ValueError):
        context.decode_context(words)


def test_nonfinite_values_and_word_bool_are_rejected(actual_contexts):
    words = list(struct.unpack('<40H',actual_contexts['balanced',1]))
    words[10:12] = [0x7fc0,0]
    with pytest.raises(ValueError,match='non-finite'):
        context.decode_context(words)
    words[10] = True
    with pytest.raises(ValueError,match='uint16'):
        context.decode_context(words)


def test_changed_output_is_a_mismatch_not_a_new_golden(actual_contexts):
    words = list(struct.unpack('<40H',actual_contexts['balanced',1]))
    words[32:34] = [0,0]
    result = context.compare_golden(context.decode_context(words))
    assert not result['ok']
    assert result['qp']['ok'] and not result['safety']['ok']
    assert result['safety']['commands']['p_cmd']['absolute_difference'] > .1


def test_altered_decoded_context_and_bad_profile_are_rejected(actual_contexts):
    decoded = context.decode_context(actual_contexts['balanced',1])
    with pytest.raises(ValueError,match='unknown joint profile'):
        context.compare_golden(decoded,'not-a-profile')
    decoded['measurement']['soc'] = .99
    with pytest.raises(ValueError,match='altered'):
        context.compare_golden(decoded)


def test_source_drift_is_rejected(tmp_path):
    source = tmp_path/'main.c'
    source.write_text(context.MAIN.read_text().replace('publish_real(context,28,','publish_real(context,29,'))
    with pytest.raises(ValueError,match='publisher differs'):
        context.validate_source_layout(source)


def test_local_saved_usb_json_deduplicates_and_cli_has_no_device_action(actual_contexts,tmp_path,capsys):
    raw = bytes(120)+actual_contexts['balanced',1]+bytes(144)
    report = {'ok':True,'read_profile':'bess-client-io','data_hex':raw.hex()}
    value = {'snapshots':[report,report]}
    frames = context.contexts_from_json(value)
    assert len(frames) == 1
    path = tmp_path/'saved-usb.json'
    path.write_text(json.dumps(value))
    assert context.main([str(path),'--profile','balanced']) == 0
    output = json.loads(capsys.readouterr().out)
    assert output['ok'] and not output['device_access'] and output['plc_writes'] == 0
    assert len(output['results']) == 1


def test_cli_rejects_uncomputed_saved_image(tmp_path,capsys):
    path = tmp_path/'uninitialized.json'
    path.write_text(json.dumps({'data_hex':bytes(80).hex()}))
    assert context.main([str(path)]) == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'invalid-local-evidence'


@pytest.mark.parametrize('metadata',[{'ok':False},{'ok':'unknown'},
    {'ok':True,'read_profile':'simulator-read-image'}])
def test_failed_or_foreign_reader_metadata_never_promotes_context(actual_contexts,metadata):
    with pytest.raises(ValueError):
        context.contexts_from_json(dict(metadata,data_hex=actual_contexts['balanced',1].hex()))
