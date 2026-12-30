"""Source/provenance and real three-runtime replay checks; no hardware access."""
from pathlib import Path
import json
import math
import shutil
import struct

import pytest

from tools import replay_bess_recorded_strategies as replay
from tools.test_bess_simulator_live import load_controller


def test_original_model_parameters_and_internal_feedback_are_preserved():
    original = replay.model_sources(replay.DEFAULT_MODEL)
    _, p, initial, _ = load_controller()
    assert original['parameters'] == p and len(p) == 35
    assert original['initial_state'] == initial == [0.] * 20
    assert original['bess_initial_state'] == [0., 0., .6]
    assert original['bess_parameters'][9:11] == [.1, .05]
    assert original['control']['text'].startswith('function [Pcmd,Qcmd,mode,stateNext')


@pytest.mark.parametrize('literal', ["[system('false')]", '[1 NaN]', '[1 2;3 Inf]', 'ones(1,2)'])
def test_parameter_parser_never_evaluates_matlab_expressions(literal):
    with pytest.raises(ValueError):
        replay.literal_vector(literal, 2)


@pytest.fixture(scope='module')
def executed_replay(tmp_path_factory):
    if (not shutil.which('octave-cli') or not shutil.which('cc')
            or not (Path.home() / '.cache/plcidf/matiec/bin/iec2c').is_file()
            or not (replay.DEFAULT_RUN / 'disturbance-latest-four-inputs.json').is_file()):
        pytest.skip('existing runtimes and private real-device records required; tests install nothing')
    result = replay.run(output_dir=tmp_path_factory.mktemp('recorded-replay') / 'run')
    assert result['ok'], result.get('error', [(c['name'], c['differences']) for c in result['cases']])
    assert result['device_access'] is False and result['network_access'] is False
    assert result['matlab_installed_or_executed'] is False
    return result


def test_three_actual_runtimes_match_recorded_frames_and_internal_state(executed_replay):
    result = executed_replay
    assert len(result['cases']) == 8
    assert all(c['numerical_match'] for c in result['cases'])
    assert all(c['max_python_absolute_error'] < 1e-10 for c in result['cases'])
    valid = [c for c in result['cases'] if c['kind'] != 'raw-core-outside-PLC-input-guard']
    assert max(c['max_real32_st_absolute_error'] for c in valid) < 1e-5
    assert all(c['consistent_with_recorded_value'] for c in result['recorded_PLC_Q_comparisons'])


def test_history_and_two_independent_P_gates_are_exposed(executed_replay):
    cases = {c['name']: c for c in executed_replay['cases']}
    for name in ('recorded_low_zero_feedback', 'restore_SOC_only', 'restore_Q_feedback_only'):
        assert cases[name]['octave_last']['Pcmd'] == 0
        assert cases[name]['octave_last']['Qcmd'] == .4
    assert cases['restore_SOC_and_Q_feedback']['first_nonzero_P_scan'] == 10
    assert cases['restore_SOC_and_Q_feedback']['octave_last']['Pcmd'] == .8
    assert cases['original_bess_feedback_counterfactual']['first_nonzero_P_scan'] == 40
    assert cases['recorded_recovery_fresh_state']['octave_last']['mode'] == 0
    assert cases['recorded_recovery_fresh_state']['octave_last']['Qcmd'] == 0
    assert cases['recorded_low_then_recovery']['octave_last']['mode'] == 1
    assert cases['recorded_low_then_recovery']['octave_last']['Qcmd'] > .25


def test_saved_frame_collection_requires_complete_frames_and_preserves_provenance(tmp_path):
    archive = tmp_path / '20261202T120000Z-fixture'; archive.mkdir()
    payload = struct.pack('>7d', .887, 1.95, .28, 1.64, 0, 0, 0)
    response = struct.pack('>HHHBBB', 17, 0, 59, 1, 3, 56) + payload
    (archive / 'complete.json').write_text(json.dumps({'stdout': json.dumps({'response_hex': response.hex()})}))
    (archive / 'same-body.json').write_text(json.dumps({'raw_response_body_hex': (b'\x03\x38' + payload).hex()}))
    (archive / 'partial.json').write_text(json.dumps({'hex': response[:-1].hex()}))
    (archive / 'uninitialized.json').write_text(json.dumps(
        {'ok': True, 'read_profile': 'simulator-read-image', 'data_hex': '00' * 56}))
    # Nested compiler fixtures and other dates are intentionally outside source scope.
    nested = archive / 'generated'; nested.mkdir()
    (nested / 'ignore.json').write_text(json.dumps({'response_hex': response.hex()}))
    result = replay.collect_saved_frames(tmp_path)
    assert result['scanned_json_files'] == 4
    assert result['unique_complete_payloads'] == 2 and result['complete_occurrences'] == 3
    frame = next(x for x in result['frames'] if not x['all_zero_image'])
    assert frame['values'] == [.887, 1.95, .28, 1.64, 0, 0, 0]
    assert frame['inside_current_PLC_guard'] and len(frame['origins']) == 2
    zero = next(x for x in result['frames'] if x['all_zero_image'])
    assert zero['inside_current_PLC_guard'] is False


@pytest.mark.parametrize('values', [(), (True,), (-.1,), (1.1,), (float('nan'),), (.6, .6), ([.6],)])
def test_soc_sweep_rejects_invalid_initial_states_before_execution(tmp_path, values):
    with pytest.raises(ValueError, match='soc_values'):
        replay.run_soc_sweep(output_dir=tmp_path / 'should-not-be-created', soc_values=values)
    assert not (tmp_path / 'should-not-be-created').exists()


def test_soc_sweep_distinguishes_soc_gate_bess_feedback_and_old_state_update(tmp_path, executed_replay):
    result = replay.run_soc_sweep(output_dir=tmp_path / 'soc-sweep', archive_root=tmp_path,
                                  soc_values=(.12, .1201, .6))
    assert result['ok'] and result['execution_ok'] and result['case_count'] == 48
    assert result['matching_case_count'] == 48
    assert result['device_access'] is result['network_access'] is False
    cases = {(c['base_name'], c['declared_SOC'], c['mode']): c for c in result['cases']}
    fixed = 'fixed-SOC-zero-Pess-Qess'; dynamic = 'original-BESS-dynamics-initial-SOC'
    low = 'recorded_low_zero_feedback'
    assert all(cases[low, soc, fixed]['first_nonzero_P_scan'] is None for soc in (.12, .1201, .6))
    assert cases[low, .12, dynamic]['first_nonzero_P_scan'] is None
    assert cases[low, .6, dynamic]['first_nonzero_P_scan'] == 40
    assert cases[low, .6, dynamic]['original_m_last']['Pcmd'] == .8
    assert cases[low, .1201, dynamic]['nonzero_P_calls'] > 0
    assert cases[low, .1201, dynamic]['original_m_last']['Pcmd'] == 0
    assert cases['recorded_recovery_fresh_state', .6, fixed]['first_nonzero_P_scan'] == 1
    vectors = Path(cases[low, .6, dynamic]['plant_step_vectors']['path'])
    rows = [[float(x) for x in line.split(',')] for line in vectors.read_text().splitlines()]
    assert rows[0][2:5] == [0, 0, .6]  # controller sees delayed old BESS state.
    assert rows[0][6] == pytest.approx(rows[0][1] * (1 - math.exp(-.005 / .05)))
    assert rows[1][2:5] == rows[0][5:8]  # next-state feedback begins on the next call.
