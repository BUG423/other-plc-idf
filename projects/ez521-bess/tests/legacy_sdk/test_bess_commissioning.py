"""Offline unit/direction/guard tests; no hardware or protocol evidence."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import socket

import pytest

from plc_idf.bess.commissioning import Profile, convert_measurements, load_profile, main, preview
from plc_idf.bess.mailbox import input_frame
from plc_idf.bess.modbus import decode_values


def channel_rules():
    rules = {'Vpu': {'unit': 'V', 'base': .4, 'base_unit': 'kV'},
             'loading': {'unit': 'percent'}, 'SOC': {'unit': 'percent'}}
    for name in ('Pline', 'Qline', 'Pess', 'Qess'):
        active = name.startswith('P')
        rules[name] = {'unit': 'kW' if active else 'kvar', 'base': 1.,
                       'base_unit': 'MW' if active else 'Mvar', 'sign': 1,
                       'source_positive': 'test source positive',
                       'controller_positive': 'test controller positive'}
    return rules


VALUES = {'Vpu': 400., 'Pline': 500., 'Qline': 200., 'loading': 110.,
          'SOC': 60., 'Pess': 100., 'Qess': -100.}
EXPECTED = {'Vpu': 1., 'Pline': .5, 'Qline': .2, 'loading': 1.1,
            'SOC': .6, 'Pess': .1, 'Qess': -.1}


def profile_file(tmp_path, *, provenance=False):
    blocks = []
    for name, rule in channel_rules().items():
        blocks.append(f'[commissioning.{name}]')
        blocks.extend(f'{key} = {json.dumps(value)}' for key, value in rule.items())
    if provenance:
        blocks.extend(('[provenance]', 'build_id = "offline-test"'))
    path = tmp_path / 'profile.toml'
    path.write_text('\n'.join(blocks) + '\n', encoding='utf-8')
    return path


def test_engineering_input_to_exact_existing_candidate_frame_without_socket(monkeypatch):
    def forbidden_socket(*args, **kwargs):
        raise AssertionError('offline adapter must not open a socket')

    monkeypatch.setattr(socket, 'socket', forbidden_socket)
    result = preview(Profile(channel_rules()), VALUES, sequence=257)
    assert result['status'] == 'preview'
    assert result['measurements_pu'] == pytest.approx(EXPECTED)
    assert result['engineering_input']['Vpu'] == 400  # raw engineering voltage
    assert result['mailbox']['enable'] is False
    assert result['mailbox']['flags'] == 4
    assert result['mailbox']['input_address'] is None
    assert result['mailbox']['words'] == input_frame(list(EXPECTED.values()), sequence=257)
    assert len(result['mailbox']['words']) == 19
    assert decode_values(result['mailbox']['words'][3:17], 'easy521_real32_candidate', 7) == pytest.approx(
        list(EXPECTED.values()))
    assert result['application'] == {'status': 'not-performed', 'device_write_attempts': 0}
    assert all(value is None for value in result['provenance'].values())


@pytest.mark.parametrize('name,unit,value,base_unit,base', [
    ('Vpu', 'kV', .4, 'V', 400.),
    ('Pline', 'W', 500_000., 'MW', 1.),
    ('Pline', 'MW', .5, 'kW', 1000.),
    ('Qline', 'var', 200_000., 'Mvar', 1.),
    ('Qline', 'Mvar', .2, 'kvar', 1000.),
])
def test_supported_units_and_explicit_base_units(name, unit, value, base_unit, base):
    rules, values = channel_rules(), dict(VALUES)
    rules[name].update(unit=unit, base_unit=base_unit, base=base)
    values[name] = value
    assert convert_measurements(Profile(rules), values) == pytest.approx(EXPECTED)


@pytest.mark.parametrize('name', ['Pline', 'Qline', 'Pess', 'Qess'])
def test_each_power_direction_is_independent_and_never_absolute_value(name):
    rules = channel_rules()
    rules[name]['sign'] = -1
    result = convert_measurements(Profile(rules), VALUES)
    expected = dict(EXPECTED)
    expected[name] *= -1
    assert result == pytest.approx(expected)


def test_explicit_ratio_and_percent_are_equivalent():
    rules, values = channel_rules(), dict(VALUES)
    for name in ('loading', 'SOC'):
        rules[name]['unit'] = 'ratio'
        values[name] /= 100
    assert convert_measurements(Profile(rules), values) == pytest.approx(EXPECTED)


@pytest.mark.parametrize('name,key,bad_value', [
    ('Vpu', 'unit', 'pu'), ('Vpu', 'base_unit', 'kW'),
    ('Pline', 'unit', 'kvar'), ('Qline', 'unit', 'kW'),
    ('Pess', 'base_unit', 'kVA'), ('Qess', 'base_unit', 'MW'),
    ('SOC', 'unit', '%'), ('loading', 'unit', 'TBD'),
    ('Vpu', 'base', 0), ('Pline', 'base', -1), ('Pess', 'base', True),
    ('Qess', 'base', float('inf')), ('Vpu', 'base', 10 ** 1000),
    ('Pline', 'sign', True), ('Qline', 'sign', 0), ('Pess', 'sign', 'TBD'),
    ('Qess', 'source_positive', ''), ('Pline', 'controller_positive', 'TBD'),
])
def test_invalid_units_bases_and_unsigned_conventions_fail(name, key, bad_value):
    rules = channel_rules()
    rules[name][key] = bad_value
    with pytest.raises(ValueError, match='requires configuration'):
        Profile(rules)


def test_configuration_omissions_and_typos_do_not_become_defaults():
    rules = channel_rules()
    del rules['Qline']['sign']
    rules['Vpu']['base_typo'] = 400
    with pytest.raises(ValueError, match='Qline.sign'):
        Profile(rules)
    del rules['Qline']
    with pytest.raises(ValueError, match='exactly the seven'):
        Profile(rules)


@pytest.mark.parametrize('name,value', [
    ('Vpu', 199.), ('Pline', 2501.), ('Qline', -2501.),
    ('loading', 201.), ('SOC', 101.), ('Pess', -1001.), ('Qess', 1001.),
    ('Vpu', True), ('SOC', float('nan')), ('Pline', float('inf')),
    ('Vpu', 10 ** 1000), ('Pess', '100'),
])
def test_bad_input_and_out_of_range_quantities_are_rejected_without_clipping(name, value):
    values = dict(VALUES)
    values[name] = value
    with pytest.raises(ValueError, match=name):
        convert_measurements(Profile(channel_rules()), values)


def test_missing_and_extra_measurements_are_rejected():
    values = dict(VALUES)
    del values['Qess']
    with pytest.raises(ValueError, match='exactly'):
        convert_measurements(Profile(channel_rules()), values)
    values = dict(VALUES, unexpected=123)
    with pytest.raises(ValueError, match='exactly'):
        convert_measurements(Profile(channel_rules()), values)


@pytest.mark.parametrize('options', [{'sequence': 0}, {'sequence': 2147483648},
                                     {'sequence': True}, {'sequence': 1, 'enable': 1}])
def test_candidate_sequence_and_flag_guards_are_reused(options):
    with pytest.raises(ValueError):
        preview(Profile(channel_rules()), VALUES, **options)


def test_preview_allows_explicit_enabled_invalid_reset_without_application():
    result = preview(Profile(channel_rules()), VALUES, sequence=7,
                     enable=True, reset=True, valid=False)
    assert result['mailbox']['flags'] == 3
    assert result['application']['device_write_attempts'] == 0
    assert result['assurance']['directions'] == 'configuration declarations; not field verified'


def test_cli_hashes_exact_files_and_preserves_unknown_provenance(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(socket, 'socket', lambda *args, **kwargs: pytest.fail('socket opened'))
    profile_path = profile_file(tmp_path, provenance=True)
    input_path = tmp_path / 'input.json'
    input_path.write_text(json.dumps(VALUES), encoding='utf-8')
    assert main(['--profile', str(profile_path), '--input', str(input_path), '--sequence', '1']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['profile_sha256'] == hashlib.sha256(profile_path.read_bytes()).hexdigest()
    assert result['input_sha256'] == hashlib.sha256(input_path.read_bytes()).hexdigest()
    assert result['provenance']['build_id'] == 'offline-test'
    assert result['provenance']['deployment_id'] is None
    assert result['mailbox']['enable'] is False


def test_shipped_template_requires_configuration_and_lists_pending_fields():
    root = Path(__file__).resolve().parents[3]
    with pytest.raises(ValueError, match='Vpu.base') as error:
        load_profile(root / 'projects/bess_supervisor/config/commissioning.example.toml')
    assert 'Pline.sign' in str(error.value)
    assert 'SOC.unit' in str(error.value)


@pytest.mark.parametrize('raw', [
    '{"SOC":60,"SOC":70}', '{"SOC":secret-arbitrary-content}',
    '{"Vpu":NaN}',
])
def test_cli_input_errors_do_not_echo_arbitrary_file_content(tmp_path, capsys, raw):
    path = tmp_path / 'input.json'
    path.write_text(raw, encoding='utf-8')
    with pytest.raises(SystemExit) as error:
        main(['--profile', str(profile_file(tmp_path)), '--input', str(path), '--sequence', '1'])
    assert error.value.code == 2
    assert 'secret-arbitrary-content' not in capsys.readouterr().err


def test_invalid_profile_parse_does_not_echo_content_and_rejects_credentials(tmp_path):
    path = tmp_path / 'profile.toml'
    path.write_text('secret-arbitrary-content = ???', encoding='utf-8')
    with pytest.raises(ValueError, match='invalid commissioning profile TOML') as error:
        load_profile(path)
    assert 'secret-arbitrary-content' not in str(error.value)
    with pytest.raises(ValueError, match='provenance'):
        Profile(channel_rules(), provenance={'token': 'must-not-be-accepted'})


def test_revalidate_mutated_profile_before_conversion():
    profile = Profile(deepcopy(channel_rules()))
    profile.channels['Pline']['sign'] = 'TBD'
    with pytest.raises(ValueError, match='Pline.sign'):
        convert_measurements(profile, VALUES)
