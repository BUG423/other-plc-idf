"""Offline timing arithmetic/contract tests; no hardware timing evidence."""
import json
import socket

import pytest

from plc_idf.bess.timing import assess_timing


CONTRACT = {
    'task_ms': 5, 'measurement_ms': 20, 'window_scans': 10,
    'dwell_scans': 10, 'recover_scans': 10, 'timeout_scans': 20,
}


def test_slow_measurements_separate_calls_samples_and_unknown_evidence(monkeypatch):
    def forbidden_socket(*args, **kwargs):
        pytest.fail('offline timing assessment opened a socket')

    monkeypatch.setattr(socket, 'socket', forbidden_socket)
    result = assess_timing(**CONTRACT)
    derived = result['derived']
    assert derived['task_hz'] == 200
    assert derived['measurement_hz'] == 50
    assert derived['estimated_task_opportunities_per_measurement'] == 4
    assert derived['estimated_held_scans_per_measurement'] == 3
    assert derived['counts']['dwell'] == {
        'scans': 10, 'nominal_accumulated_task_ms': 50,
        'first_to_nth_qualifying_call_span_ms': 45,
        'candidate_fresh_frame_accumulated_ms': 200,
    }
    assert derived['timeout_nominal_ms'] == 100
    assert derived['timeout_margin_over_measurement_ms'] == 80
    assert {risk['code'] for risk in result['risks']} == {'MEASUREMENT_SLOWER_THAN_TASK'}
    assert all(value is None for value in result['measured'].values())
    assert result['hard_real_time_proved'] is False
    assert result['device_access_performed'] is False
    json.dumps(result, allow_nan=False)


def test_first_qualifying_call_is_not_delayed_by_a_whole_nominal_count():
    result = assess_timing(**{**CONTRACT, 'measurement_ms': 5, 'dwell_scans': 1})
    assert result['derived']['counts']['dwell']['nominal_accumulated_task_ms'] == 5
    assert result['derived']['counts']['dwell']['first_to_nth_qualifying_call_span_ms'] == 0
    assert result['derived']['estimated_held_scans_per_measurement'] == 0
    assert result['risks'] == []  # No arithmetic warning is not a real-time proof.
    assert result['hard_real_time_proved'] is False


@pytest.mark.parametrize('measurement,timeout,expected_code,margin', [
    (20, 4, 'TTL_NOT_ABOVE_MEASUREMENT_PERIOD', 0),
    (25, 4, 'TTL_NOT_ABOVE_MEASUREMENT_PERIOD', -5),
    (18, 4, 'TTL_MARGIN_BELOW_ONE_TASK_PERIOD', 2),
])
def test_timeout_margin_risks_are_nominal_not_exact_failure_claims(
        measurement, timeout, expected_code, margin):
    result = assess_timing(**{**CONTRACT, 'measurement_ms': measurement,
                              'timeout_scans': timeout})
    assert result['derived']['timeout_margin_over_measurement_ms'] == margin
    assert expected_code in {risk['code'] for risk in result['risks']}
    assert result['measured']['end_to_end_ms'] is None


def test_noninteger_period_ratio_has_phase_risk_and_ceiling_estimate():
    result = assess_timing(**{**CONTRACT, 'measurement_ms': 12})
    assert result['derived']['measurement_period_over_task_period'] == 2.4
    assert result['derived']['estimated_task_opportunities_per_measurement'] == 3
    assert result['derived']['estimated_held_scans_per_measurement'] == 2
    assert 'NONINTEGER_PERIOD_RATIO' in {risk['code'] for risk in result['risks']}


def test_faster_measurements_are_not_claimed_to_be_fully_consumed():
    result = assess_timing(**{**CONTRACT, 'measurement_ms': 2.5})
    assert result['derived']['estimated_held_scans_per_measurement'] == 0
    assert 'MEASUREMENT_FASTER_THAN_TASK' in {risk['code'] for risk in result['risks']}


@pytest.mark.parametrize('field,value', [
    ('task_ms', True), ('measurement_ms', False), ('task_ms', 0),
    ('measurement_ms', -1), ('task_ms', float('nan')),
    ('measurement_ms', float('inf')), ('task_ms', '5'),
    ('measurement_ms', 10 ** 1000), ('window_scans', 10.0),
    ('dwell_scans', True), ('recover_scans', 0), ('timeout_scans', -1),
    ('window_scans', '10'), ('timeout_scans', None),
])
def test_invalid_contract_values_are_rejected(field, value):
    with pytest.raises(ValueError, match=field):
        assess_timing(**{**CONTRACT, field: value})


@pytest.mark.parametrize('overrides', [
    {'task_ms': 5e-324},  # Reciprocal frequency cannot be finite.
    {'task_ms': 1e308},  # Nominal count duration overflows.
    {'task_ms': 1e308, 'measurement_ms': 5e-324},  # Ratio underflows.
    {'timeout_scans': 10 ** 1000},
])
def test_finite_inputs_cannot_emit_nonfinite_derived_json(overrides):
    with pytest.raises(ValueError, match='finite and representable'):
        assess_timing(**{**CONTRACT, **overrides})


def test_missing_period_is_not_silently_filled_from_model_or_history():
    with pytest.raises(TypeError, match='measurement_ms'):
        assess_timing(**{key: value for key, value in CONTRACT.items()
                         if key != 'measurement_ms'})
