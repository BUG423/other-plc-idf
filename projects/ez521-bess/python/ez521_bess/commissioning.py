"""Offline engineering quantities -> seven BESS pu inputs and mailbox preview.

The profile explicitly supplies source/base units, positive bases and P/Q sign
conventions. ``Vpu`` names a target channel: its input is engineering voltage,
not a pu value. SOC/loading input units are ratio or percent. No device address,
register decoder, vendor multiplier or transport is inferred or implemented.

The 19-word candidate frame reuses mailbox.input_frame, whose contract is
documented in projects/bess_supervisor/MAILBOX_PROTOCOL.md. Preview is software
evidence only; direction/provenance declarations do not establish device
identity, freshness, deployed application or physical direction. This module
opens no sockets, writes no devices, and evaluates no control policy. The CLI
only reads local profile/input files and prints JSON to stdout.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import tomllib

from .mailbox import CONTRACT, input_frame
from .modbus import MEASUREMENT_NAMES, PROVENANCE_KEYS, validate_measurements

SCHEMA = 'plcidf.bess-commissioning-preview.v1'
_POWER = ('Pline', 'Qline', 'Pess', 'Qess')
# SI prefixes only; these are unit conversions, not device scaling factors.
_VOLTAGE = {'V': 1., 'kV': 1000.}
_ACTIVE = {'W': 1., 'kW': 1000., 'MW': 1_000_000.}
_REACTIVE = {'var': 1., 'kvar': 1000., 'Mvar': 1_000_000.}
_RATIO = {'ratio': 1., 'percent': 0.01}


def _factors(name: str) -> dict[str, float]:
    if name == 'Vpu':
        return _VOLTAGE
    return _ACTIVE if name.startswith('P') else _REACTIVE


def _number(value) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _rules(channels: dict) -> dict[str, dict]:
    """Validate a complete profile without echoing arbitrary file contents."""
    if not isinstance(channels, dict) or set(channels) != set(MEASUREMENT_NAMES):
        raise ValueError('commissioning requires exactly the seven measurement channel tables')
    errors = []
    for name in MEASUREMENT_NAMES:
        rule = channels[name]
        if not isinstance(rule, dict):
            errors.append(f'{name}: a channel table is required')
            continue
        ratio = name in ('SOC', 'loading')
        fields = {'unit'} if ratio else {'unit', 'base', 'base_unit'}
        if name in _POWER:
            fields |= {'sign', 'source_positive', 'controller_positive'}
        if set(rule) != fields:
            errors.append(f'{name}: requires exactly {", ".join(sorted(fields))}')
        units = _RATIO if ratio else _factors(name)
        if not isinstance(rule.get('unit'), str) or rule['unit'] not in units:
            errors.append(f'{name}.unit: choose {", ".join(units)}')
        if not ratio:
            if not _number(rule.get('base')) or rule['base'] <= 0:
                errors.append(f'{name}.base: configure a finite positive engineering base')
            if not isinstance(rule.get('base_unit'), str) or rule['base_unit'] not in units:
                errors.append(f'{name}.base_unit: choose {", ".join(units)}')
        if name in _POWER:
            if type(rule.get('sign')) is not int or rule['sign'] not in (-1, 1):
                errors.append(f'{name}.sign: explicitly configure integer +1 or -1')
            for key in ('source_positive', 'controller_positive'):
                if not isinstance(rule.get(key), str) or not rule[key].strip() or rule[key].strip().upper() == 'TBD':
                    errors.append(f'{name}.{key}: describe the declared positive direction')
    if errors:
        raise ValueError('commissioning profile requires configuration: ' + '; '.join(errors))
    return {name: dict(channels[name]) for name in MEASUREMENT_NAMES}


@dataclass(frozen=True)
class Profile:
    """Explicit offline unit/direction rules and optional provenance labels.

    ``channels`` contains exactly seven channel dictionaries. Voltage and P/Q
    need source ``unit`` plus positive ``base`` in ``base_unit``. P/Q also need
    integer ``sign`` (+1 preserves, -1 reverses) and two positive-direction
    descriptions. SOC/loading need ``unit`` ratio or percent only. Construction
    raises ValueError for missing/unknown/invalid fields without file/network
    access. Provenance accepts only the four existing BESS metadata labels;
    absent/unknown values remain None and are never authenticated here.
    """
    channels: dict[str, dict]
    provenance: dict[str, str | None] = field(default_factory=dict)
    config_sha256: str | None = None

    def __post_init__(self):
        object.__setattr__(self, 'channels', _rules(self.channels))
        if not isinstance(self.provenance, dict) or any(
                key not in PROVENANCE_KEYS or (value is not None and not isinstance(value, str))
                for key, value in self.provenance.items()):
            raise ValueError('provenance accepts only source_sha256/build_id/deployment_id/target_identity labels')
        object.__setattr__(self, 'provenance', dict(self.provenance))


def load_profile(path: str | Path) -> Profile:
    """Read TOML [commissioning] channel tables and optional [provenance].

    Returns validated rules plus the SHA-256 of the exact profile bytes.
    Raises OSError/UnicodeError/ValueError for local read/format/configuration
    errors. Unconfigured example values fail before conversion. Extra root
    tables are rejected to catch a mistaken endpoint/profile file; no writes.
    """
    raw = Path(path).read_bytes()
    try:
        data = tomllib.loads(raw.decode('utf-8'))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError('invalid commissioning profile TOML') from exc
    if set(data) - {'commissioning', 'provenance'}:
        raise ValueError('unknown commissioning profile root table')
    return Profile(data.get('commissioning'), data.get('provenance', {}),
                   hashlib.sha256(raw).hexdigest())


def convert_measurements(profile: Profile, measurements: dict[str, float]) -> dict[str, float]:
    """Convert seven engineering input numbers into validated named pu values.

    Keys match MEASUREMENT_NAMES; source units are exclusively profile-declared.
    Voltage/P/Q use ``input * source_unit_factor / (base * base_unit_factor)``;
    P/Q additionally multiply by declared sign. Percent divides by 100; ratios
    pass through. No clipping/absolute-value/scaling guesses occur. Returns
    finite values within validate_measurements bounds. ValueError rejects
    malformed/nonfinite/range/quantity errors. No file, network or write effects.
    """
    rules = _rules(profile.channels)
    if not isinstance(measurements, dict) or set(measurements) != set(MEASUREMENT_NAMES):
        raise ValueError('input requires exactly Vpu/Pline/Qline/loading/SOC/Pess/Qess numbers')
    converted = []
    for name in MEASUREMENT_NAMES:
        value = measurements[name]
        if not _number(value):
            raise ValueError(f'{name}: input must be a finite real number')
        rule = rules[name]
        if name in ('SOC', 'loading'):
            value *= _RATIO[rule['unit']]
        else:
            factors = _factors(name)
            value = (value / rule['base']) * (factors[rule['unit']] / factors[rule['base_unit']])
            value *= rule.get('sign', 1)
        converted.append(value)
    return validate_measurements(converted)


def preview(profile: Profile, measurements: dict[str, float], *, sequence: int,
            enable: bool = False, reset: bool = False, valid: bool = True,
            input_sha256: str | None = None) -> dict:
    """Return JSON-compatible engineering/pu/frame evidence before application.

    Sequence is a positive DINT; enable/reset/valid are booleans, with enable
    false by default. input_sha256 optionally identifies exact local JSON bytes,
    not device identity or acquisition freshness. Raises ValueError for invalid
    input/profile/sequence/flags. No device access, filesystem writes, absolute
    register address, Modbus packet or execution mechanism is provided.
    """
    converted = convert_measurements(profile, measurements)
    words = input_frame(list(converted.values()), sequence=sequence, enable=enable,
                        reset=reset, valid=valid)
    return {
        'schema': SCHEMA, 'ok': True, 'status': 'preview',
        'previewed_at_utc': datetime.now(timezone.utc).isoformat(),
        'provenance': {key: profile.provenance.get(key) for key in PROVENANCE_KEYS},
        'profile_sha256': profile.config_sha256, 'input_sha256': input_sha256,
        'adapter_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'engineering_input': dict(measurements), 'conversion_rules': _rules(profile.channels),
        'measurements_pu': converted,
        'mailbox': {'contract': CONTRACT, 'sequence': sequence,
                    'enable': enable, 'reset': reset, 'valid': valid,
                    'flags': words[2], 'words': words, 'input_address': None},
        'application': {'status': 'not-performed', 'device_write_attempts': 0},
        'assurance': {
            'evidence_scope': 'offline conversion and candidate frame only',
            'directions': 'configuration declarations; not field verified',
            'target_identity': 'user-supplied or unknown; not authenticated',
            'measurement_freshness': 'unverified', 'sample_atomicity': 'unverified',
            'device_register_decode': 'not-implemented',
            'engineering_command_writeback': 'not-implemented',
            'register_binding': 'unverified', 'plc_execution': 'unverified',
        },
    }


def configure_parser(parser: argparse.ArgumentParser) -> None:
    """Add offline preparation arguments to an existing parser, without I/O.

    The profile has its own namespace, so PLC-IDF's global --config cannot be
    mistaken for engineering-unit rules. Flags affect the preview only.
    """
    parser.add_argument('--profile', required=True, type=Path)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--sequence', required=True, type=int)
    parser.add_argument('--enable', action='store_true', help='set preview enable flag (default false)')
    parser.add_argument('--reset', action='store_true')
    parser.add_argument('--invalid', action='store_true', help='set preview valid flag false')
    parser.add_argument('--output', type=Path, help='save the same preview JSON locally')


def preview_files(profile_path: str | Path, input_path: str | Path, *, sequence: int,
                  enable: bool = False, reset: bool = False, valid: bool = True) -> dict:
    """Read explicit local TOML/JSON and return one offline candidate preview.

    Parameters and units follow preview(); input_path contains the seven raw
    engineering measurements. Duplicate JSON keys and malformed/nonfinite
    quantities are rejected. Returns the preview plus exact file hashes.
    Raises OSError or ValueError without echoing malformed file contents.
    Reads the two local inputs and adapter source; writes no files or devices.
    """
    try:
        profile = load_profile(profile_path)
        raw = Path(input_path).read_bytes()
    except UnicodeError as exc:
        raise ValueError('input files require UTF-8') from exc

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate input JSON key')
            result[key] = value
        return result

    try:
        measurements = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)
    except UnicodeError as exc:
        raise ValueError('input files require UTF-8') from exc
    except json.JSONDecodeError as exc:
        raise ValueError('invalid measurement input JSON') from exc
    return preview(profile, measurements, sequence=sequence, enable=enable,
                   reset=reset, valid=valid, input_sha256=hashlib.sha256(raw).hexdigest())


def main(argv: list[str] | None = None) -> int:
    """Print/save local preview JSON; return 0 or exit 2 on invalid inputs.

    --enable affects the preview only; no execute flag or network access exists.
    The standalone entry and plcidf bess prepare use the same preparation and
    output logic. An output path cannot replace either input file.
    """
    from .modbus import emit_result, validate_result_path
    parser = argparse.ArgumentParser(description=__doc__)
    configure_parser(parser)
    args = parser.parse_args(argv)
    try:
        validate_result_path(args.output, args.profile, args.input)
        result = preview_files(args.profile, args.input, sequence=args.sequence,
                               enable=args.enable, reset=args.reset, valid=not args.invalid)
        return emit_result(result, args.output)
    except (OSError, UnicodeError, ValueError, TypeError, OverflowError) as exc:
        parser.error(str(exc) if not isinstance(exc, UnicodeError) else 'input files require UTF-8')


if __name__ == '__main__':
    raise SystemExit(main())
