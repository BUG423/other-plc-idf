"""Finite orchestration with fake USB and actual loopback Modbus; no PLC I/O."""
import json
from pathlib import Path
import socket
import struct
import threading
import time

import pytest

from tools import bess_bench_case_runner as tool
from tools import bess_pc_simulator as simulator


def diag(state='RX_READ', p='NOT_SENT', q='NOT_SENT', error='NONE'):
    return {'engine': {'state': {'name': state}, 'p_outcome': {'name': p},
        'q_outcome': {'name': q}, 'error': {'name': error},
        'read_generation': 0, 'completed_cycles': 0}, 'control': {'submissions': 0}}


def observation(value):
    return {'ok': True, 'frames': [{'diagnostics': value}]}


class FakeEnvironment:
    """Deterministic successful USB reads and isolated server state transitions."""
    def __init__(self, control):
        self.control = control
        self.cpu_state = 0
        self.commands = []
        self.reads = []
        self.last_id = 'initial'
        self.ready_value = {'status': 'listening', 'server_run_id': 'nonce1',
            'control_id': 'initial', 'held_PQ': [0., 0.], 'read_count': 0,
            'write_count': 0, 'completed_reply_pairs': 0, 'read_paused': False,
            'command_reply_unknown': 0}
        self.time = 0.
        self.active_diag = diag()
        self.fail_run = False
        self.never_pause = False
        self.server_unknown = False
        self.active_unknown = False
        self.run_diag_count = 0
        self.uninitialized = False
        self.bad_raw_usb = False
        self.readback_values = [0., 0.]

    def ready(self):
        if self.control.exists():
            config = json.loads(self.control.read_text())
            if config['control_id'] != self.last_id:
                self.last_id = config['control_id']
                self.ready_value.update(control_id=self.last_id, held_PQ=[0., 0.],
                    completed_reply_pairs=0, read_paused=False)
        if self.server_unknown:
            self.ready_value['command_reply_unknown'] = 1
        return dict(self.ready_value)

    def read_cpu(self):
        self.reads.append('cpu')
        return {'ok': True, 'raw_value': self.cpu_state}

    def read_diag(self):
        self.reads.append('diag')
        if self.uninitialized and not self.cpu_state:
            words = [0]*32
            if self.bad_raw_usb:
                return {'ok': False, 'frames': [{'raw_report': {'ok': False,
                    'value_candidate': {'words': words}}}]}
            return {'ok': False, 'frames': [{'raw_report': {'ok': True,
                'value_candidate': {'words': words}}}]}
        if self.cpu_state:
            self.run_diag_count += 1
            config = json.loads(self.control.read_text())
            self.ready_value['read_count'] += 2
            if self.active_unknown:
                return observation(diag('UNKNOWN_LOCKED', 'UNKNOWN'))
            if config.get('values', [0])[0] > 2:
                return observation(diag('READ_BACKOFF', error='VALUE'))
            if self.run_diag_count == 1:
                # A normal P-ACK/Q-not-yet-sent transition is not a fault.
                return observation(diag('TX_Q', 'ACKNOWLEDGED', 'NOT_SENT'))
            if not self.never_pause:
                self.ready_value.update(read_paused=True,
                    completed_reply_pairs=config['pause_after_pairs'])
            return observation(diag())
        return observation(self.active_diag)

    def read_io(self):
        self.reads.append('io')
        return {'ok': True, 'read_profile': 'bess-client-io', 'data_hex': '00'*344}

    def command(self, action):
        self.commands.append(action)
        if action == 'run':
            self.cpu_state = 1
            self.run_diag_count = 0
            self.uninitialized = False
            if self.fail_run:
                return {'ok': False, 'request_outcome': 'unknown'}
        else:
            self.cpu_state = 0
        return {'ok': True, 'status': 'state-confirmed',
                'last_observed_state': self.cpu_state}

    def readback(self, host, port):
        return {'ok': True, 'held_PQ': self.readback_values,
                'scope': 'server-held commands only; not PLC ACK'}

    def sleep(self, seconds):
        self.time += max(.001, seconds)


def make_runner(tmp_path, **kwargs):
    control = tmp_path/'control.json'
    manifest = tmp_path/'manifest.json'
    manifest.write_text('{"caller_manifest":"already deployed"}')
    env = FakeEnvironment(control)
    runner = tool.CaseRunner(strategy='joint-read7', manifest=manifest,
        server_dir=tmp_path/'server', control_file=control,
        output_dir=tmp_path/'evidence', pairs=2, case_timeout_s=2,
        backend=env, readback=env.readback, monotonic=lambda: env.time,
        sleep=env.sleep, **kwargs)
    runner.ready = env.ready
    runner.server_id = 'nonce1'
    return runner, env


def test_finite_single_case_stops_only_after_read_pause_and_preserves_context(tmp_path):
    runner, env = make_runner(tmp_path)
    result = runner.run(['healthy'])
    assert result['ok'] and result['status'] == 'completed'
    assert env.commands == ['run', 'stop']
    assert env.reads.count('io') >= 2
    assert all(case['status'] == 'completed' for case in result['cases'])
    assert len({case['control_id'] for case in result['cases']}) == 1
    assert json.loads(runner.control_file.read_text())['reset_commands'] is True
    paths = [Path(step['path']) for step in result['steps']]
    assert len(set(paths)) == len(paths) and all(path.is_file() for path in paths)
    assert sum('-server-zero-provision.' in path.name for path in paths) == 1
    assert (runner.output/'summary.json').is_file()


def test_multiple_independent_cases_rejected_before_any_action(tmp_path):
    runner, env = make_runner(tmp_path)
    with pytest.raises(ValueError, match='exactly1 independent case'):
        runner.run(['healthy', 'lowQ'])
    assert not env.commands and not env.reads and not runner.control_file.exists()
    assert not runner.output.exists()


@pytest.mark.parametrize('bad', [diag('UNKNOWN_LOCKED', 'UNKNOWN'),
    diag('PARTIAL_LOCKED', 'ACKNOWLEDGED', 'UNKNOWN'),
    diag('RX_Q', 'ACKNOWLEDGED', 'IN_FLIGHT'), diag('TX_P', 'IN_FLIGHT')])
def test_initial_unresolved_or_inflight_never_resets_or_commands(tmp_path, bad):
    runner, env = make_runner(tmp_path)
    env.active_diag = bad
    result = runner.run(['healthy'])
    assert result['status'] == 'blocked_unresolved'
    assert not env.commands and not runner.control_file.exists()


def test_unknown_run_is_not_retried_and_does_not_issue_cleanup_stop(tmp_path):
    runner, env = make_runner(tmp_path)
    env.fail_run = True
    result = runner.run(['healthy'])
    assert result['status'] == 'blocked_unresolved'
    assert env.commands == ['run']
    assert env.cpu_state == 1 and len(result['cases']) == 1


def test_unknown_business_write_is_not_cleared_or_stopped(tmp_path):
    runner, env = make_runner(tmp_path)
    env.active_unknown = True
    result = runner.run(['healthy'])
    assert result['status'] == 'blocked_unresolved'
    assert env.commands == ['run'] and env.cpu_state == 1


def test_case_deadline_does_not_force_stop_when_quiescence_missing(tmp_path):
    runner, env = make_runner(tmp_path)
    env.never_pause = True
    result = runner.run(['healthy'])
    assert result['status'] == 'blocked_unresolved'
    assert env.commands == ['run'] and env.cpu_state == 1


def test_initial_live_unpaused_app_cannot_be_stopped(tmp_path):
    runner, env = make_runner(tmp_path)
    env.cpu_state = 1
    # Initial diagnostics need a plain successful read, no active fixture yet.
    env.read_diag = lambda: observation(diag())
    result = runner.run(['healthy'])
    assert result['status'] == 'blocked_unresolved' and not env.commands


def test_readback_nonzero_blocks_run_without_business_zero_write(tmp_path):
    runner, env = make_runner(tmp_path)
    env.readback_values = [.1, .2]
    result = runner.run(['healthy'])
    assert result['status'] == 'blocked_unresolved' and not env.commands


def test_original_outlier_is_rejected_without_fc16_pair_requirement(tmp_path):
    runner, env = make_runner(tmp_path)
    result = runner.run(['out_of_range'])
    assert result['ok'] and env.commands == ['run', 'stop']
    case = result['cases'][0]
    assert case['completed_reply_pairs'] == 0
    assert 'pause_after_pairs' not in case['config']
    assert case['config']['values'][0] == 8604.685619067175


@pytest.mark.parametrize('bad_usb', [False, True])
def test_uninitialized_publication_cannot_substitute_for_guarded_zero_counters(tmp_path, bad_usb):
    runner, env = make_runner(tmp_path)
    env.uninitialized, env.bad_raw_usb = True, bad_usb
    result = runner.run(['healthy'])
    assert result['status'] == 'blocked_unresolved'
    assert not env.commands and not runner.control_file.exists()


@pytest.mark.parametrize('field', ['read_generation', 'completed_cycles', 'submissions'])
def test_existing_business_counter_blocks_initial_reset_even_with_not_sent(tmp_path, field):
    runner, env = make_runner(tmp_path)
    env.active_diag['control' if field == 'submissions' else 'engine'][field] = 1
    result = runner.run(['healthy'])
    assert result['status'] == 'blocked_unresolved'
    assert not env.commands and not runner.control_file.exists()


def test_acknowledged_stopped_channels_are_not_treated_as_zero_initial_state(tmp_path):
    runner, env = make_runner(tmp_path)
    env.active_diag = diag('RX_READ', 'ACKNOWLEDGED', 'ACKNOWLEDGED')
    result = runner.run(['healthy'])
    assert result['status'] == 'blocked_unresolved'
    assert not env.commands and not runner.control_file.exists()


def test_ready_rejects_changed_nonce_and_unknown_write_reply(tmp_path):
    runner, env = make_runner(tmp_path)
    del runner.ready
    runner.server_dir.mkdir()
    path = runner.server_dir/'ready.json'
    tool.exclusive_json(path, env.ready_value)
    assert runner.ready()['server_run_id'] == 'nonce1'
    value = dict(env.ready_value, server_run_id='newnonce')
    path.write_text(json.dumps(value))
    with pytest.raises(tool.Blocked, match='restarted'):
        runner.ready()
    path.write_text(json.dumps(dict(env.ready_value, command_reply_unknown=1)))
    with pytest.raises(tool.Blocked, match='unresolved'):
        runner.ready()


def test_existing_evidence_is_never_overwritten(tmp_path):
    runner, env = make_runner(tmp_path)
    runner.output.mkdir()
    with pytest.raises(ValueError, match='must be new'):
        runner.run(['healthy'])
    assert not env.commands and not env.reads


def test_real_loopback_fc03_readback_matches_server_nonce_without_usb(tmp_path):
    server = simulator.BenchServer(host='127.0.0.1', port=0, duration_s=3,
        output_dir=tmp_path/'server', initial_config={'mode': 'fixture',
            'values': tool.CASES['healthy']['values'], 'control_id': 'initial'})
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic()+1
    while server.status == 'starting' and time.monotonic() < deadline:
        time.sleep(.005)
    try:
        report = tool.read_held_commands(*server.address, timeout_s=1)
        assert report['held_PQ'] == [0., 0.]
        assert report['plc_ack_verified'] is False
        assert struct.unpack('>HH', bytes.fromhex(report['request_hex'])[-4:]) == (28, 8)
        ready = json.loads((tmp_path/'server/ready.json').read_text())
        assert ready['server_run_id'] == server.run_id
        assert ready['write_count'] == 0
    finally:
        server.stopping = True
        thread.join(2)
        assert not thread.is_alive()


def test_explicit_usb_location_uses_existing_api_with_cdc_detach(monkeypatch):
    commands = []
    class Result:
        stdout = '{"ok":true}'
        stderr = ''
        returncode = 0
    def fake(command, **options):
        commands.append(command)
        assert options['timeout'] == 18 and options['cwd'] == tool.ROOT
        return Result()
    monkeypatch.setattr(tool.subprocess, 'run', fake)
    backend = tool.UsbCliBackend('001:004')
    backend.read_cpu(); backend.read_io(); backend.command('run'); backend.read_diag()
    assert all('detach_kernel_driver=True' in command[2] for command in commands[:3])
    assert all(command[-1] == '001:004' for command in commands[:3])
    assert '--detach-kernel-driver' in commands[-1]


def test_preview_does_not_create_output_or_touch_transport(tmp_path, capsys, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('preview must not open devices/network/files')
    monkeypatch.setattr(tool.socket, 'create_connection', forbidden)
    monkeypatch.setattr(tool.subprocess, 'run', forbidden)
    target = tmp_path/'never-created'
    assert tool.main(['--output-dir', str(target), '--cases', 'healthy', 'lowQ']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'preview' and not target.exists()
