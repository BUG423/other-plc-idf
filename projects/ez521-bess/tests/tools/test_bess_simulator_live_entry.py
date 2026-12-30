"""Mocked TCP boundaries and actual original Python controller; no real network."""
import ast
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace

import pytest

from tools import test_bess_simulator_live as tool

NORMAL = [1., .5, .2, .5, .6, 0., 0.]
REVERSE = [1., -1.2, .2, 1.1, .6, 0., 0.]


@pytest.fixture
def fake_session(monkeypatch):
    evidence = dict(events=[], values=REVERSE.copy(), fail=None, memory={}, sessions=0, closed=0)
    class Session:
        def __init__(self, endpoint, report):
            evidence['sessions'] += 1
            self.report, self.deadline = report, 0
        def connect(self):
            evidence['events'].append(('connect',))
            self.report['connection'].update(attempts=1, established=True)
        def read(self, address, count):
            evidence['events'].append(('read', address, count))
            if address == 0:
                if evidence['fail'] == 'feedback' and evidence['memory']:
                    raise TimeoutError('feedback unavailable')
                return evidence.get('measurement_words', tool.modbus.encode_values(evidence['values'], 'simulator_binary64'))
            assert (address, count) == (28, 8)
            if evidence['fail'] == 'readback':
                raise TimeoutError('readback unavailable')
            words = evidence['memory'][28] + evidence['memory'][32]
            return [0] * 8 if evidence['fail'] == 'mismatch' else words
        def write(self, address, words):
            evidence['events'].append(('write', address, words.copy()))
            if evidence['fail'] == address:
                raise TimeoutError('write reply lost')
            evidence['memory'][address] = words.copy()
        def close(self):
            evidence['events'].append(('close',))
            evidence['closed'] += 1
    monkeypatch.setattr(tool.modbus, '_Session', Session)
    monkeypatch.setattr(socket, 'socket', lambda *a, **kw: pytest.fail('unexpected real network access'))
    return evidence


def endpoint():
    return tool.modbus.Endpoint('192.0.2.1')


def test_original_control_and_defaults_loaded_without_gui_or_top_level(tmp_path):
    raw = tool.SOURCE.read_bytes()
    source = tmp_path / 'original.py'
    source.write_bytes(raw + b'\nraise RuntimeError("top level must not execute")\n')
    control, parameters, state, evidence = tool.load_controller(source)
    assignments = {target.id: ast.literal_eval(node.value)
                   for node in ast.parse(raw.decode('utf-8-sig')).body if isinstance(node, ast.Assign)
                   for target in node.targets if isinstance(target, ast.Name)
                   and target.id in ('CONTROLLER_P', 'controller_state_delayed')}
    assert parameters == assignments['CONTROLLER_P']
    assert state == assignments['controller_state_delayed'] == [0.] * 20
    result = control(*REVERSE, state, parameters)
    assert result[0] < 0 and result[1] == 0 and result[2] == 3
    assert result[3][19] == 1
    assert evidence['sha256'] == tool._sha(source.read_bytes())


def test_preview_never_constructs_tcp_session(fake_session):
    result = tool.perform(endpoint(), enable_control=True)
    assert result['ok'] and result['status'] == 'preview'
    assert result['planned_mode'] == 'read-compute-write'
    assert fake_session['events'] == [] and fake_session['sessions'] == 0
    assert result['source']['parameters'][0] == .005


def test_execute_without_control_is_read_only_and_preserves_delayed_state(fake_session):
    result = tool.perform(endpoint(), execute=True, cycles=2, interval_s=.005)
    assert result['ok'] and result['status'] == 'read-only-samples'
    assert result['completed_cycles'] == 2 and fake_session['sessions'] == 1
    assert [event[0] for event in fake_session['events']] == ['connect', 'read', 'read', 'close']
    first, second = result['cycles']
    assert second['state_before'] == first['state_next']
    assert first['state_before'] == [0.] * 20
    assert second['state_next'][10] == 1
    assert result['plc_change_possible'] is False


def test_one_control_pair_is_exact_original_binary64_at28_and32(fake_session):
    result = tool.perform(endpoint(), execute=True, enable_control=True, capture_feedback=True)
    assert result['ok'] and result['status'] == 'commands-readback'
    frame = result['cycles'][0]
    assert frame['control']['mode'] == 3 and frame['control']['Pcmd'] < 0
    assert [(e[0], e[1]) for e in fake_session['events'][1:-1]] == [
        ('read', 0), ('write', 28), ('write', 32), ('read', 28), ('read', 0)]
    assert len(fake_session['memory'][28]) == len(fake_session['memory'][32]) == 4
    assert tool.modbus.decode_values(fake_session['memory'][28], 'simulator_binary64', 1) == [frame['control']['Pcmd']]
    assert tool.modbus.decode_values(fake_session['memory'][32], 'simulator_binary64', 1) == [frame['control']['Qcmd']]
    assert frame['readback']['status'] == 'matched'
    assert frame['feedback']['causal_response'] == 'unverified'
    assert result['assurance']['pq_pair_atomic'] is False


@pytest.mark.parametrize('failure,write_count', [(28, 1), (32, 2), ('readback', 2), ('mismatch', 2), ('feedback', 2)])
def test_first_uncertain_outcome_stops_pair_and_all_later_cycles(fake_session, failure, write_count):
    fake_session['fail'] = failure
    result = tool.perform(endpoint(), execute=True, enable_control=True, capture_feedback=True, cycles=5)
    assert result['status'] == 'unknown' and not result['ok']
    writes = [e for e in fake_session['events'] if e[0] == 'write']
    assert len(writes) == write_count and len(result['cycles']) == 1
    assert fake_session['sessions'] == 1 and fake_session['closed'] == 1
    assert result['retries'] == 0 and result['automatic_reconnect'] is False
    assert result['request_outcome'] == 'unknown' and result['plc_change_possible']
    if failure == 32:
        assert result['cycles'][0]['writes'][0]['status'] == 'acknowledged'
        assert result['cycles'][0]['writes'][1]['status'] == 'unknown'


@pytest.mark.parametrize('words', [[0] * 27, [0x7ff8, 0, 0, 0] + [0] * 24])
def test_bad_measurements_never_reach_a_write(fake_session, words):
    fake_session['measurement_words'] = words
    result = tool.perform(endpoint(), execute=True, enable_control=True)
    assert result['status'] == 'failed' and not result['plc_change_possible']
    assert not any(e[0] == 'write' for e in fake_session['events'])


@pytest.mark.parametrize('options', [dict(cycles=0), dict(cycles=501), dict(cycles=True),
    dict(interval_s=0), dict(interval_s=float('nan')), dict(execute=1), dict(enable_control=1),
    dict(capture_feedback=1), dict(expected_source_sha256='0' * 64)])
def test_bad_arguments_and_source_selection_never_connect(fake_session, options):
    result = tool.perform(endpoint(), **options)
    assert result['status'] == 'failed' and fake_session['sessions'] == 0


def test_real32_is_rejected_before_connect(fake_session):
    result = tool.perform(tool.modbus.Endpoint('192.0.2.1', protocol='easy521_real32_candidate'), execute=True)
    assert not result['ok'] and fake_session['sessions'] == 0


def test_changed_original_source_after_read_prevents_first_write(fake_session, tmp_path, monkeypatch):
    source = tmp_path / 'controller.py'
    source.write_bytes(tool.SOURCE.read_bytes())
    real_decode = tool.modbus.decode_values
    def decode(words, protocol, count):
        source.write_bytes(source.read_bytes() + b'\n# changed\n')
        return real_decode(words, protocol, count)
    monkeypatch.setattr(tool.modbus, 'decode_values', decode)
    result = tool.perform(endpoint(), execute=True, enable_control=True, source_path=source)
    assert result['status'] == 'failed' and not result['plc_change_possible']
    assert not any(e[0] == 'write' for e in fake_session['events'])


def test_deadline_expiry_after_read_prevents_any_write(fake_session, monkeypatch):
    clock = [0.]
    monkeypatch.setattr(tool.time, 'monotonic', lambda: clock[0])
    original = tool.modbus.decode_values
    def decode(words, protocol, count):
        clock[0] = 4.
        return original(words, protocol, count)
    monkeypatch.setattr(tool.modbus, 'decode_values', decode)
    result = tool.perform(endpoint(), execute=True, enable_control=True)
    assert result['status'] == 'failed' and 'deadline' in result['error']['message']
    assert not any(e[0] == 'write' for e in fake_session['events'])


def test_cli_existing_report_cannot_start_any_operation(tmp_path, monkeypatch):
    output = tmp_path / 'history.json'
    output.write_text('historical evidence')
    monkeypatch.setattr(tool, 'perform', lambda *a, **kw: pytest.fail('existing output reached operation'))
    assert tool.main(['--host', '192.0.2.1', '--execute', '--enable-control', '--output', str(output)]) == 1
    assert output.read_text() == 'historical evidence'


def test_cli_default_preview_has_no_network(fake_session, capsys):
    assert tool.main(['--host', '192.0.2.1']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'preview' and not fake_session['events']


def test_explicit_windows_session_factory_uses_same_global_deadline_and_control(fake_session):
    endpoint_value, captured = tool.modbus.Endpoint('192.168.5.13'), []
    def factory(endpoint, record):
        instance = tool.modbus._Session(endpoint, record)
        captured.append(instance)
        return instance
    result = tool.perform(endpoint_value, execute=True, enable_control=True, session_factory=factory,
                          transport='windows-native', source_ip='192.168.5.10')
    assert result['ok'] and result['transport'] == 'windows-native' and len(captured) == 1
    assert result['source_ip'] == '192.168.5.10' and captured[0].deadline > 0
    assert [e[1] for e in fake_session['events'] if e[0] == 'write'] == [28, 32]


@pytest.mark.parametrize('options', [dict(transport='windows-native'),
    dict(transport='windows-native', source_ip='192.168.5.10'),
    dict(transport='linux-native', source_ip='192.168.5.10'), dict(transport='other'),
    dict(session_factory=3)])
def test_transport_selection_cannot_silently_fall_back(fake_session, options):
    result = tool.perform(endpoint(), execute=True, **options)
    assert result['status'] == 'failed' and fake_session['sessions'] == 0


def test_transport_close_exception_cannot_erase_unknown_write(fake_session):
    fake_session['fail'] = 28
    def factory(endpoint, record):
        instance = tool.modbus._Session(endpoint, record)
        def close():
            raise OSError('bridge cleanup failed')
        instance.close = close
        return instance
    result = tool.perform(endpoint(), execute=True, enable_control=True, session_factory=factory)
    assert result['status'] == 'unknown' and result['plc_change_possible']
    assert not result['transport_cleanup_complete'] and result['close_error']['type'] == 'OSError'


@pytest.mark.parametrize('execute', [False, True])
def test_windows_cli_passes_explicit_permission_to_factory_without_fallback(fake_session, monkeypatch, capsys, execute):
    permissions = []
    def make_session_factory(*, execute=False, max_requests=64):
        permissions.append(execute)
        assert max_requests == (4 if execute else 1)
        return tool.modbus._Session
    monkeypatch.setitem(sys.modules, 'tools.bess_windows_tcp_socket', SimpleNamespace(make_session_factory=make_session_factory))
    argv = ['--host', '192.168.5.13', '--transport', 'windows-native', '--source-ip', '192.168.5.10']
    if execute:
        argv += ['--execute', '--enable-control']
    assert tool.main(argv) == 0
    result = json.loads(capsys.readouterr().out)
    assert permissions == [execute] and result['transport'] == 'windows-native'
    assert fake_session['sessions'] == int(execute)
    assert result['status'] == ('commands-readback' if execute else 'preview')


def test_windows_insufficient_session_budget_fails_before_connect(fake_session):
    def factory(endpoint, record):
        instance = tool.modbus._Session(endpoint, record)
        instance.max_requests = 3
        return instance
    result = tool.perform(tool.modbus.Endpoint('192.168.5.13'), execute=True, enable_control=True,
                          session_factory=factory, transport='windows-native', source_ip='192.168.5.10')
    assert not result['ok'] and 'cannot cover' in result['error']['message']
    assert not any(e[0] == 'connect' for e in fake_session['events'])


def test_windows_excess_request_budget_fails_before_session_creation(fake_session):
    result = tool.perform(tool.modbus.Endpoint('192.168.5.13'), execute=True, enable_control=True,
                          cycles=300, session_factory=tool.modbus._Session,
                          transport='windows-native', source_ip='192.168.5.10')
    assert not result['ok'] and '1024-request' in result['error']['message']
    assert fake_session['sessions'] == 0
