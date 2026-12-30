"""CLI routing into automatic host preparation, with no host or PLC access."""
import importlib.util
import json
from pathlib import Path

import pytest

from ez521_adapter import usb_automation


def load_tool(name):
    path = Path(__file__).parents[2] / "tools" / name
    spec = importlib.util.spec_from_file_location('_auto_cli_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def prepared(monkeypatch):
    calls = []
    monkeypatch.setattr(usb_automation, 'load_config', lambda: object())

    def host(*args, **kwargs):
        calls.append(kwargs)
        return {'ok': True, 'status': 'ready', 'linux_device': '001:004'}

    monkeypatch.setattr(usb_automation, 'manage_usb', host)
    return calls


@pytest.mark.parametrize('filename,function,profile', [
    ('read_easy521_usb_runtime.py', 'read_runtime', 'gcm-state'),
    ('read_easy521_usb_memory.py', 'read_memory', 'revision'),
])
def test_native_read_cli_preflights_then_prepares_and_invokes_once(
        filename, function, profile, prepared, monkeypatch, capsys):
    tool = load_tool(filename)
    calls = []

    def operation(**options):
        calls.append(options)
        return {'ok': True, 'status': 'observed' if options['execute'] else 'preview'}

    monkeypatch.setattr(tool, function, operation)
    assert tool.main(['--transport', 'linux-native', '--profile', profile, '--execute']) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(prepared) == 1 and len(calls) == 2
    assert calls[0]['execute'] is False and calls[0]['linux_device'] is None
    assert 'detach_kernel_driver' not in calls[0]
    assert calls[1]['execute'] is True and calls[1]['linux_device'] == '001:004'
    assert calls[1]['detach_kernel_driver'] is True
    assert result['host_prepare']['ok'] is True


def test_application_unknown_host_outcome_never_starts_cpu_writer(monkeypatch, capsys):
    tool = load_tool('easy521_application_usb.py')
    calls = []
    monkeypatch.setattr(usb_automation, 'load_config', lambda: object())
    monkeypatch.setattr(usb_automation, 'manage_usb', lambda *a, **kw:
                        {'ok': False, 'status': 'unknown', 'error': 'test interrupted host setup'})

    def cpu(**options):
        calls.append(options)
        assert options['execute'] is False
        return {'ok': True, 'status': 'preview', 'plc_change_possible': False}

    monkeypatch.setattr(tool, 'set_gcm_native', cpu)
    assert tool.main(['run', '--execute']) == 1
    result = json.loads(capsys.readouterr().out)
    assert len(calls) == 1 and result['status'] == 'unknown'
    assert result['plc_request_outcome'] == 'not-started'
    assert result['plc_change_possible'] is False


def test_bess_bad_candidate_does_not_prepare_usb(tmp_path, monkeypatch, capsys):
    tool = load_tool('bess_application_deploy.py')

    def forbidden(*args, **kwargs):
        pytest.fail('invalid local candidate reached host preparation')

    monkeypatch.setattr(usb_automation, 'manage_usb', forbidden)
    assert tool.main(['download', '--manifest', str(tmp_path / 'missing.json'),
                      '--credential-hex', '0000000000000000', '--execute']) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['device_access'] is False and result['transaction_invoked'] is False


def test_application_missing_output_rejected_before_any_host_preparation(monkeypatch, capsys):
    tool = load_tool('easy521_application_usb.py')
    monkeypatch.setattr(usb_automation, 'manage_usb', lambda *a, **kw:
                        pytest.fail('missing output reached host preparation'))
    assert tool.main(['read', '--remote-name', 'stprog.o',
                      '--credential-hex', '0000000000000000', '--execute']) == 1
    assert json.loads(capsys.readouterr().out)['device_access'] is False


def test_bess_missing_readback_destination_rejected_before_host_preparation(tmp_path, monkeypatch, capsys):
    tool = load_tool('bess_application_deploy.py')
    monkeypatch.setattr(usb_automation, 'manage_usb', lambda *a, **kw:
                        pytest.fail('missing readback destination reached host preparation'))
    with pytest.raises(SystemExit) as error:
        tool.main(['readback', '--manifest', str(tmp_path / 'missing.json'),
                   '--credential-hex', '0000000000000000', '--execute'])
    assert error.value.code == 2
    assert 'readback_dir' in capsys.readouterr().err


@pytest.mark.parametrize('filename,arguments', [
    ('read_easy521_usb_runtime.py', ['--transport', 'linux-native']),
    ('read_easy521_usb_memory.py', ['--transport', 'linux-native']),
    ('easy521_application_usb.py', ['run']),
])
def test_cli_preview_never_prepares_host(filename, arguments, monkeypatch, capsys):
    tool = load_tool(filename)

    def forbidden(*args, **kwargs):
        pytest.fail('preview reached host preparation or automatic configuration')

    monkeypatch.setattr(usb_automation, 'manage_usb', forbidden)
    monkeypatch.setattr(usb_automation, 'load_config', forbidden)
    assert tool.main(arguments) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'preview'
