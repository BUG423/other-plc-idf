"""Check BESS routing and configuration isolation through the installed CLI.

These are local preview checks; they make no PLC or simulator connection.
Protocol and real ST execution are verified in separate integration suites.
"""
import json
import socket
import subprocess

import pytest

from plc_idf import cli


@pytest.fixture
def engineering_files(tmp_path):
    """Explicit software units and inputs, independent of any device profile."""
    profile = tmp_path / 'engineering.toml'
    sections = ['[commissioning.Vpu]', 'unit="V"', 'base=0.4', 'base_unit="kV"',
                '[commissioning.loading]', 'unit="percent"',
                '[commissioning.SOC]', 'unit="percent"']
    for name, unit in [('Pline', 'kW'), ('Qline', 'kvar'), ('Pess', 'kW'), ('Qess', 'kvar')]:
        sections.extend([f'[commissioning.{name}]', f'unit="{unit}"',
                         'base=1000', f'base_unit="{unit}"', 'sign=1',
                         'source_positive="software source"',
                         'controller_positive="software target"'])
    profile.write_text('\n'.join(sections) + '\n', encoding='utf-8')
    data = tmp_path / 'measurements.json'
    data.write_text(json.dumps({'Vpu': 400, 'Pline': -500, 'Qline': 200, 'loading': 110,
                                'SOC': 60, 'Pess': 100, 'Qess': -100}), encoding='utf-8')
    return profile, data


def forbid_external_access(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('offline CLI accessed a device or external process')
    monkeypatch.setattr(socket, 'socket', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(subprocess, 'run', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)


@pytest.mark.parametrize("option", ["--endpoint-config", "--config"])
def test_bess_preview_uses_endpoint_config_without_network(tmp_path, monkeypatch, capsys, option):
    endpoint = tmp_path / "endpoint.toml"
    endpoint.write_text('[bess]\nhost = "127.0.0.1"\nport = 15020\n')

    def forbidden(*args, **kwargs):
        raise AssertionError("preview accessed the network")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    seen_configs = []
    original = cli.load_config

    def tracked_load(path):
        seen_configs.append(path)
        return original(path)

    monkeypatch.setattr(cli, "load_config", tracked_load)
    assert cli.main(["bess", "write", option, str(endpoint), "--pcmd", "-0.2", "--qcmd", "0.1"]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["status"] == "preview"
    assert seen_configs == [None]


def test_bess_missing_endpoint_is_a_local_error(tmp_path, capsys):
    assert cli.main(["bess", "read", "--endpoint-config", str(tmp_path / "missing.toml")]) == 1
    assert "文件不存在" in capsys.readouterr().err


def test_prepare_routes_separate_global_config_and_saves_identical_json(
        tmp_path, engineering_files, monkeypatch, capsys):
    forbid_external_access(monkeypatch)
    profile, data = engineering_files
    global_config = tmp_path / 'bridge.toml'
    global_config.write_text('[bridge]\npowershell_exe="/intentionally/absent"\n')
    output = tmp_path / 'new-directory' / 'preview.json'
    seen = []
    original = cli.load_config

    def tracked_load(path):
        seen.append(path)
        return original(path)

    monkeypatch.setattr(cli, 'load_config', tracked_load)
    assert cli.main(['--config', str(global_config), 'bess', 'prepare',
                     '--profile', str(profile), '--input', str(data), '--sequence', '40',
                     '--output', str(output)]) == 0
    printed = capsys.readouterr().out
    result = json.loads(printed)
    assert output.read_text(encoding='utf-8') == printed
    assert seen == [str(global_config)]
    assert result['measurements_pu'] == pytest.approx(
        {'Vpu': 1, 'Pline': -.5, 'Qline': .2, 'loading': 1.1, 'SOC': .6, 'Pess': .1, 'Qess': -.1})
    assert result['mailbox']['flags'] == 4 and result['mailbox']['sequence'] == 40
    assert result['application']['device_write_attempts'] == 0


@pytest.mark.parametrize('flags,expected', [(['--enable'], 5),
                                          (['--enable', '--reset', '--invalid'], 3)])
def test_prepare_flags_only_change_offline_candidate(engineering_files, monkeypatch, capsys, flags, expected):
    forbid_external_access(monkeypatch)
    profile, data = engineering_files
    assert cli.main(['bess', 'prepare', '--profile', str(profile), '--input', str(data),
                     '--sequence', '40', *flags]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['mailbox']['flags'] == expected
    assert result['application']['status'] == 'not-performed'


@pytest.mark.parametrize('alias', ['profile', 'input', 'symlink', 'hardlink'])
def test_prepare_output_cannot_replace_an_input(tmp_path, engineering_files, monkeypatch, capsys, alias):
    forbid_external_access(monkeypatch)
    profile, data = engineering_files
    before = (profile.read_bytes(), data.read_bytes())
    output = profile if alias == 'profile' else data
    if alias in ('symlink', 'hardlink'):
        output = tmp_path / 'alias.json'
        if alias == 'symlink':
            output.symlink_to(data)
        else:
            output.hardlink_to(data)
    assert cli.main(['bess', 'prepare', '--profile', str(profile), '--input', str(data),
                     '--sequence', '40', '--output', str(output)]) == 2
    streams = capsys.readouterr()
    assert not streams.out and 'must not overwrite' in streams.err
    assert before == (profile.read_bytes(), data.read_bytes())


def test_existing_write_rejects_config_output_alias_before_connect(tmp_path, monkeypatch, capsys):
    forbid_external_access(monkeypatch)
    config = tmp_path / 'endpoint.toml'
    config.write_text('[bess]\nhost="127.0.0.1"\n')
    before = config.read_bytes()
    assert cli.main(['bess', 'write', '--endpoint-config', str(config), '--pcmd', '0',
                     '--qcmd', '0', '--execute', '--output', str(config)]) == 2
    assert config.read_bytes() == before
    assert 'must not overwrite' in capsys.readouterr().err


def test_prepare_output_protects_implicitly_loaded_global_config(
        tmp_path, engineering_files, monkeypatch, capsys):
    forbid_external_access(monkeypatch)
    profile, data = engineering_files
    config = tmp_path / 'implicit.toml'
    config.write_text('[bridge]\nenabled=false\n')
    before = config.read_bytes()
    monkeypatch.setenv('PLCIDF_CONFIG', str(config))
    assert cli.main(['bess', 'prepare', '--profile', str(profile), '--input', str(data),
                     '--sequence', '40', '--output', str(config)]) == 2
    assert config.read_bytes() == before
    assert 'must not overwrite' in capsys.readouterr().err


def test_prepare_bad_input_has_no_output_file_or_success_json(
        tmp_path, engineering_files, monkeypatch, capsys):
    forbid_external_access(monkeypatch)
    profile, data = engineering_files
    data.write_text('{"SOC":60,"SOC":70}', encoding='utf-8')
    output = tmp_path / 'result.json'
    assert cli.main(['bess', 'prepare', '--profile', str(profile), '--input', str(data),
                     '--sequence', '40', '--output', str(output)]) == 2
    streams = capsys.readouterr()
    assert not streams.out and 'duplicate input JSON key' in streams.err
    assert not output.exists()


def test_prepare_persistence_failure_is_not_success(
        tmp_path, engineering_files, monkeypatch, capsys):
    forbid_external_access(monkeypatch)
    profile, data = engineering_files
    assert cli.main(['bess', 'prepare', '--profile', str(profile), '--input', str(data),
                     '--sequence', '40', '--output', str(tmp_path)]) == 1
    streams = capsys.readouterr()
    assert not streams.out and '文件或进程操作失败' in streams.err


def test_observe_preview_uses_mailbox_and_never_connects(tmp_path, monkeypatch, capsys):
    forbid_external_access(monkeypatch)
    config = tmp_path / 'endpoint.toml'
    config.write_text('[bess]\nhost="127.0.0.1"\nprotocol="easy521_real32_candidate"\n'
                      '[bess.mailbox]\ninput_address=100\noutput_address=200\n')
    output = tmp_path / 'observe.json'
    assert cli.main(['bess', 'observe', '--config', str(config), '--preview',
                     '--samples', '3', '--interval', '0.01', '--output', str(output)]) == 0
    printed = capsys.readouterr().out
    result = json.loads(printed)
    assert output.read_text() == printed
    assert result['status'] == 'preview'
    assert result['connection']['attempts'] == 0
    assert result['write']['attempts'] == 0


@pytest.mark.parametrize('mailbox', ['output_address=200', 'input_address=100',
                                    'input_address=100\noutput_address="bad"'])
def test_observe_malformed_mailbox_is_a_local_cli_error(tmp_path, monkeypatch, capsys, mailbox):
    forbid_external_access(monkeypatch)
    config = tmp_path / 'endpoint.toml'
    config.write_text('[bess]\nhost="127.0.0.1"\nprotocol="easy521_real32_candidate"\n'
                      '[bess.mailbox]\n' + mailbox + '\n')
    assert cli.main(['bess', 'observe', '--config', str(config), '--preview']) == 2
    streams = capsys.readouterr()
    assert not streams.out and '参数或配置无效' in streams.err


def test_observe_transport_failure_preserves_identical_runtime_evidence(
        tmp_path, monkeypatch, capsys):
    config = tmp_path / 'endpoint.toml'
    config.write_text('[bess]\nhost="127.0.0.1"\nprotocol="easy521_real32_candidate"\n'
                      '[bess.mailbox]\ninput_address=100\noutput_address=200\n')
    from plc_idf.bess.modbus import _Session

    def refused(self):
        self.record['connection']['attempts'] += 1
        raise ConnectionRefusedError('test connection refused; no actual connection')

    monkeypatch.setattr(_Session, 'connect', refused)
    output = tmp_path / 'failure.json'
    assert cli.main(['bess', 'observe', '--config', str(config), '--output', str(output)]) == 1
    printed = capsys.readouterr().out
    result = json.loads(printed)
    assert output.read_text() == printed
    assert result['ok'] is False and result['status'] == 'failed'
    assert result['error']['type'] == 'ConnectionRefusedError'
    assert result['write']['attempts'] == 0


def test_timing_check_is_offline_and_reports_risk_without_claiming_measurement(
        tmp_path, monkeypatch, capsys):
    forbid_external_access(monkeypatch)
    output = tmp_path / 'timing.json'
    assert cli.main(['bess', 'timing-check', '--task-ms', '5', '--measurement-ms', '20',
                     '--window-scans', '10', '--dwell-scans', '10', '--recover-scans', '10',
                     '--timeout-scans', '20', '--output', str(output)]) == 0
    printed = capsys.readouterr().out
    result = json.loads(printed)
    assert output.read_text() == printed
    assert result['status'] == 'assessed' and result['hard_real_time_proved'] is False
    assert result['device_access_performed'] is False
    assert all(value is None for value in result['measured'].values())
    assert any(risk['code'] == 'MEASUREMENT_SLOWER_THAN_TASK' for risk in result['risks'])


def test_timing_check_bad_period_rejected_before_result_write(tmp_path, monkeypatch, capsys):
    forbid_external_access(monkeypatch)
    output = tmp_path / 'timing.json'
    assert cli.main(['bess', 'timing-check', '--task-ms', 'nan', '--measurement-ms', '20',
                     '--window-scans', '10', '--dwell-scans', '10', '--recover-scans', '10',
                     '--timeout-scans', '20', '--output', str(output)]) == 2
    assert not output.exists()
    assert 'task_ms' in capsys.readouterr().err
