"""Private schema3 routing tests; no USB endpoint or Modbus connection is used."""
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('tested_private_adapter', ROOT / 'target/adapter.py')
adapter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter)


def request(operation, **options):
    return {'execute': True, 'operation': operation, 'project_dir': str(ROOT),
            'build_dir': str(ROOT / 'build'), 'options': options}


@pytest.mark.parametrize('operation', sorted(adapter.OPERATIONS))
def test_preview_is_inert(operation, monkeypatch):
    forbidden = Mock(side_effect=AssertionError('preview must not execute an operation'))
    for name in ('_cpu', '_build', '_flash', '_monitor', '_doctor'):
        monkeypatch.setattr(adapter, name, forbidden)
    result = adapter.execute(operation, {'execute': False})
    assert result['ok'] is True and result['status'] == 'preview'
    assert result['device_access'] is False
    forbidden.assert_not_called()


def setup_flash(monkeypatch, tmp_path):
    from tools import bess_native_client_deploy as deploy
    receipt = {'candidate_manifest': str(tmp_path / 'candidate/application-candidate.json'),
               'source_sha256': 'a' * 64, 'build_sha256': 'b' * 64,
               'ok': True, 'profile': adapter.PROFILE}
    monkeypatch.setattr(adapter, '_receipt', lambda *args: receipt)
    monkeypatch.setattr(deploy, 'validate_candidate', Mock(return_value={'ok': True}))
    return deploy


def test_stop_unknown_blocks_download_and_run(monkeypatch, tmp_path):
    deploy = setup_flash(monkeypatch, tmp_path)
    cpu = Mock(return_value={'ok': False, 'status': 'unknown', 'request_outcome': 'unknown'})
    monkeypatch.setattr(adapter, '_cpu', cpu)
    transfer = Mock(side_effect=AssertionError('unknown CPU write cannot be followed by download'))
    monkeypatch.setattr(deploy, 'perform', transfer)
    result = adapter.execute('flash', request('flash', run_after=True))
    assert result['ok'] is False and result['status'] == 'unknown'
    cpu.assert_called_once_with(0, {'run_after': True})
    transfer.assert_not_called()


def test_unknown_download_is_not_retried_or_followed_by_readback(monkeypatch, tmp_path):
    deploy = setup_flash(monkeypatch, tmp_path)
    cpu = Mock(return_value={'ok': True, 'cpu_state_verified': True, 'device_access': True})
    monkeypatch.setattr(adapter, '_cpu', cpu)
    transfer = Mock(return_value={'ok': False, 'status': 'unknown', 'request_outcome': 'unknown',
                                 'plc_change_possible': True, 'device_access': True})
    monkeypatch.setattr(deploy, 'perform', transfer)
    result = adapter.execute('flash', request('flash', run_after=True))
    assert result['ok'] is False and result['status'] == 'unknown'
    assert result['request_outcome'] == 'unknown' and result['plc_change_possible'] is True
    assert cpu.call_count == transfer.call_count == 1
    assert transfer.call_args.args == ('download',)


def test_flash_download_then_independent_readback_and_explicit_run(monkeypatch, tmp_path):
    deploy = setup_flash(monkeypatch, tmp_path)
    order = []
    def cpu(state, options):
        order.append(('cpu', state))
        return {'ok': True, 'cpu_state_verified': True, 'device_access': True, 'status': 'confirmed'}
    def transfer(action, **kwargs):
        order.append((action, kwargs))
        return {'ok': True, 'device_access': True, 'file_verified': action == 'readback',
                'status': 'file-verified' if action == 'readback' else 'transfer-acknowledged'}
    monkeypatch.setattr(adapter, '_cpu', cpu)
    monkeypatch.setattr(deploy, 'perform', transfer)
    result = adapter.execute('flash', request('flash', run_after=True))
    assert result['ok'] is True and result['file_verified'] is True
    assert [item[0] for item in order] == ['cpu', 'download', 'readback', 'cpu']
    assert order[0][1] == 0 and order[-1][1] == 1
    assert 'readback_dir' not in order[1][1] and 'readback_dir' in order[2][1]
    assert all(order[1][1][key] == value for key, value in adapter.PROFILE.items())
    assert result['application_execution_verified'] is False


def test_flash_default_does_not_run(monkeypatch, tmp_path):
    deploy = setup_flash(monkeypatch, tmp_path)
    cpu = Mock(return_value={'ok': True, 'cpu_state_verified': True, 'device_access': True})
    monkeypatch.setattr(adapter, '_cpu', cpu)
    monkeypatch.setattr(deploy, 'perform', Mock(return_value={'ok': True, 'file_verified': True}))
    assert adapter.execute('flash', request('flash'))['ok'] is True
    cpu.assert_called_once_with(0, {})


def test_monitor_only_calls_single_csv_reader(monkeypatch):
    from tools import monitor_device
    forbidden = Mock(side_effect=AssertionError('monitor must not control CPU'))
    monkeypatch.setattr(adapter, '_cpu', forbidden)
    run = Mock(return_value={'ok': True, 'status': 'completed', 'rows': 2})
    monkeypatch.setattr(monitor_device, 'run', run)
    assert adapter.execute('monitor', request('monitor', linux_device='001:002', duration_s=2,
                                            interval_s=.2, data_file='/tmp/ignored.csv'))['ok'] is True
    run.assert_called_once_with(linux_device='001:002', duration_s=2, interval_s=.2,
                                data_file=ROOT / 'data/plc_70ca4d96c9f4.csv')
    forbidden.assert_not_called()


def test_build_preserves_complete_native_profile(monkeypatch, tmp_path):
    from tools import compile_bess_native_client_application as compiler
    from tools import bess_native_client_deploy as deploy
    build = Mock(return_value={'ok': True})
    prepare = Mock(return_value={'source_sha256': 'a', 'build_sha256': 'b', 'source_tree_sha256': 'c'})
    monkeypatch.setattr(compiler, 'build', build)
    monkeypatch.setattr(deploy, 'prepare', prepare)
    req = request('build', strategy='legacy'); req['build_dir'] = str(tmp_path / 'build')
    result = adapter.execute('build', req)
    assert result['ok'] is True and result['device_access'] is False
    args = build.call_args.kwargs
    assert args['source'] == ROOT / 'application/main.st'
    assert args['max_cycles'] == 0 and args['enable_control'] is True
    assert args['project_dir'] == ROOT / 'target/easy521/autoshop/BESS_E521_DEV'
    assert prepare.call_args.kwargs == adapter.PROFILE
    assert (tmp_path / 'build/latest.json').is_file()


def test_invalid_options_cannot_control_cpu(monkeypatch):
    forbidden = Mock(side_effect=AssertionError('invalid request must not control CPU'))
    monkeypatch.setattr(adapter, '_cpu', forbidden)
    req = request('flash'); req['options'] = []
    assert adapter.execute('flash', req)['ok'] is False
    forbidden.assert_not_called()


def test_display_summary_excludes_transport_mirrors_without_changing_facts():
    report = {'ok': True, 'status': 'file-verified', 'request_outcome': '17-independent-files-equal',
              'raw_hex': 'f' * 50000, 'requests': [{'hex': '0' * 50000}],
              'transaction': {'transport_record': 'not a second output'},
              'readback_results': [{'file_verified': True, 'transaction': {'hex': 'f' * 5000}}
                                   for _ in range(17)]}
    result = adapter._brief(report)
    assert result == {'ok': True, 'status': 'file-verified',
                      'request_outcome': '17-independent-files-equal', 'files_verified_count': 17}
    assert len(str(result)) < 250


def test_cpu_display_summary_keeps_observed_state_not_packet_mirrors(monkeypatch):
    monkeypatch.setattr(adapter, '_cpu', lambda *args: {'ok': True, 'status': 'state-confirmed',
                        'requested_state': 1, 'cpu_state_verified': True,
                        'state_verification': {'raw_value': 1, 'request_hex': 'a' * 10000},
                        'state_observations': [{'response': 'b' * 10000}]})
    result = adapter.execute('run', request('run'))
    assert result['observed_state'] == 1 and result['cpu_state_verified'] is True
    assert 'state_observations' not in result and 'state_verification' not in result
    assert len(str(result)) < 250
