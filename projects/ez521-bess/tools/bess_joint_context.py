#!/usr/bin/env python3
"""Read saved Easy521 joint-controller context and compare an independent golden.

Scope: D1060..1099 published by tools/bess_native_joint_client_main.c, read
through the existing D1000..1171 fixed USB profile. This module opens local
files only; it never imports a USB driver, changes a host network, writes a
PLC, or retries a request. REAL32 input/last-ACK/dt snapshots are used exactly
as published, not reconstructed from current wire data or rounded displays.
The separate Python optimizer and safety reference are recomputed; matching
values establish numerical agreement, not a transport ACK or physical action.
"""
from __future__ import annotations
# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()


import argparse
from dataclasses import asdict, replace
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'python') not in sys.path:
    sys.path.insert(0, str(ROOT / 'python'))
from ez521_bess.joint_control import (
    JointControlConfig, JointControlStatus, JointMeasurement, solve_joint_pq,
)
from ez521_bess.joint_safety import JointSafetyStatus, apply_joint_safety

SCHEMA = 'plcidf.bess-joint-context.v1'
COMPARISON_SCHEMA = 'plcidf.bess-joint-context-golden.v1'
MAIN = ROOT / 'tools/bess_native_joint_client_main.c'
PROFILES = {
    'balanced': JointControlConfig(),
    'voltage': replace(JointControlConfig(), w_voltage=10.0),
    'slew': replace(JointControlConfig(), w_slew=.2),
}
QP_CODES = {0: JointControlStatus.OK, 2: JointControlStatus.INVALID_INPUT,
            3: JointControlStatus.INFEASIBLE, 4: JointControlStatus.SOLVER_FAILURE}
SAFETY_CODES = {0: JointSafetyStatus.PASS_THROUGH,
                2: JointSafetyStatus.NO_VALID_COMMAND,
                3: JointSafetyStatus.SOC_PROTECTIVE_P_ZERO}
VALUE_NAMES = ('v', 'p_line', 'q_line', 'loading', 'soc', 'p_feedback', 'q_feedback')


def validate_source_layout(source: str | Path = MAIN) -> dict:
    """Validate this decoder against actual C publisher, returning source SHA256.

    Raises ValueError if the checked publication/flag ABI has drifted. This
    intentionally fails closed on a new layout, even if it retains version1.
    It is source validation only, never proof of the application on a device.
    """
    path = Path(source)
    raw = path.read_bytes()
    compact = re.sub(r'\s+', '', raw.decode('utf-8'))
    expected = [
        'volatileuint8_t*context=PLCIDF_CLIENT_IO+2u*(1060u-1000u);',
        'publish_u32(context,0,sequence);', 'publish_word(context,2,1);',
        'publish_word(context,3,(uint16_t)s->control.monitor.solver_status);',
        'publish_word(context,4,(uint16_t)s->control.monitor.safety_status);',
        'publish_word(context,5,flags);',
        'publish_u32(context,6,(uint32_t)s->control.monitor.last_generation);',
        'publish_real(context,8,s->control.monitor.dt_s);',
        'for(unsignedi=0;i<7;i++)publish_real(context,10+2*i,s->control.monitor.used_values[i]);',
        'publish_real(context,24,s->control.monitor.used_previous_p);',
        'publish_real(context,26,s->control.monitor.used_previous_q);',
        'publish_real(context,28,s->control.monitor.optimizer_p);',
        'publish_real(context,30,s->control.monitor.optimizer_q);',
        'publish_real(context,32,s->control.monitor.calculated_p);',
        'publish_real(context,34,s->control.monitor.calculated_q);',
        'publish_word(context,36,s->control.monitor.candidate_count);',
        'publish_word(context,37,s->control.monitor.read_transaction_id);',
        'publish_u32(context,38,sequence);',
        'uint16_tflags=(s->control.monitor.feedback_estimated?1u:0u)|'
        '(s->control.monitor.calculated_valid?2u:0u)|'
        '(s->control.monitor.last_generation&&s->control.monitor.submitted_generation==s->control.monitor.last_generation?4u:0u)|'
        '(s->control.monitor.fault_latched?8u:0u)|'
        '(s->control.use_model_feedback?16u:0u);',
        'base[2u*index]=(uint8_t)value;base[2u*index+1]=(uint8_t)(value>>8);',
        'publish_word(base,index,(uint16_t)(value>>16));publish_word(base,index+1,(uint16_t)value);',
    ]
    if any(statement not in compact for statement in expected):
        raise ValueError('joint context C publisher differs from checked D1060 v1 layout')
    return {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(),
            'scope': 'local C source layout; device application identity unverified'}


def decode_context(data: bytes | bytearray | list[int] | tuple[int, ...]) -> dict:
    """Decode 80 context bytes/40 WORDs or a full 344-byte/172-WORD IO image.

    WORD bytes are little endian; DWORD/REAL32 use the high WORD first, as
    publish_word/u32/real specify in the checked C source. P/Q use original pu
    units, SOC is a fraction, dt seconds. Guards/schema/flags/generation/TID,
    bounded candidate count and finite values are checked. Uncomputed results
    and torn snapshots raise ValueError. Failed-QP numeric placeholders are
    retained only under an explicitly named placeholder field, never as P/Q.
    No external or mutable state is changed.
    """
    source = validate_source_layout()
    if isinstance(data, (bytes, bytearray)):
        if len(data) == 344:
            data = data[120:200]
        if len(data) != 80:
            raise ValueError('context requires 80 bytes or the full 344-byte IO image')
        words = list(struct.unpack('<40H', data))
    elif type(data) in (list, tuple):
        words = list(data)
        if len(words) == 172:
            words = words[60:100]
        if len(words) != 40 or any(type(w) is not int or not 0 <= w <= 65535 for w in words):
            raise ValueError('context requires exactly 40 uint16 WORDs or full 172-WORD IO image')
    else:
        raise ValueError('context input must be raw bytes or numeric WORDs')

    def u32(i):
        return (words[i] << 16) | words[i + 1]

    def real(i):
        value = struct.unpack('>f', struct.pack('>I', u32(i)))[0]
        if not math.isfinite(value):
            raise ValueError(f'non-finite REAL32 at D{1060+i}')
        return value

    sequence = u32(0)
    if not 0 < sequence <= 0x7fffffff or sequence != u32(38):
        raise ValueError('joint context guards torn or uninitialized')
    if words[2] != 1:
        raise ValueError('unsupported joint context schema version')
    flags = words[5]
    if flags & ~31 or not flags & 2:
        raise ValueError('joint context unknown flags or uncomputed/invalid safety output')
    if flags & 16 and not flags & 1:
        raise ValueError('model feedback cannot be labelled measured')
    if words[3] not in QP_CODES or words[4] not in SAFETY_CODES:
        raise ValueError('joint context has uncomputed/unknown solver or safety status')
    if words[4] == 2 or (words[4] == 0 and words[3] != 0):
        raise ValueError('joint context safety-valid flag conflicts with statuses')
    generation = u32(6)
    if not generation or not words[37]:
        raise ValueError('joint context lacks computed generation or read transaction ID')
    dt = real(8)
    if not 0 < dt <= .20000001:
        raise ValueError('joint context dt outside current adapter nominal (0,.2] seconds')
    if words[36] > 726 or (words[3] == 0 and not words[36]):
        raise ValueError('joint context candidate count outside checked solver bound')
    values = {name: real(10+2*i) for i, name in enumerate(VALUE_NAMES)}
    values.update(p_previous=real(24), q_previous=real(26), dt_s=dt,
                  feedback_source='estimated' if flags & 1 else 'measured', input_valid=True)
    optimizer_values = {'p_cmd': real(28), 'q_cmd': real(30)}
    optimizer = {'code': words[3], 'status': QP_CODES[words[3]].value,
                 'valid': words[3] == 0, 'candidate_count': words[36]}
    if optimizer['valid']:
        optimizer.update(optimizer_values)
    else:
        optimizer.update(p_cmd=None, q_cmd=None, numeric_placeholders=optimizer_values)
    return {
        'schema': SCHEMA, 'schema_version': 1, 'publish_sequence': sequence,
        'read_generation_low32': generation, 'read_transaction_id': words[37],
        'flags': {'raw': flags, 'feedback_estimated': bool(flags & 1),
                  'calculated_valid': True, 'submitted': bool(flags & 4),
                  'fault_latched': bool(flags & 8), 'model_feedback': bool(flags & 16)},
        'measurement': values, 'optimizer': optimizer,
        'safety': {'code': words[4], 'status': SAFETY_CODES[words[4]].value,
                   'valid': True, 'p_cmd': real(32), 'q_cmd': real(34)},
        'words': words, 'layout_source': source,
        'scope': 'last computed source frame; submitted flag is not ACK or achieved power',
        'clock_scope': 'scan-derived receive interval, capped .2s; physical timing unverified',
    }


def compare_golden(context: dict, profile: str = 'balanced', *, tolerance: float = 4e-4) -> dict:
    """Recompute QP and safety from one decoded actual-input context, locally.

    profile selects explicit ST default variants (balanced; voltage weight10;
    slew weight.2). Absolute REAL32 command tolerance defaults4e-4, matching
    independent ST tests; every compared component reports signed difference.
    Candidate counts are bounded diagnostics, not required identical across
    REAL32/double enumeration. Failed QP outputs are never compared as commands.
    Historical fault/submission flags are reported; neither creates ACK proof.
    Raises ValueError for foreign/tampered contexts, unknown profile or tolerance.
    """
    if type(context) is not dict or context.get('schema') != SCHEMA:
        raise ValueError('compare_golden requires decoded joint context')
    actual = decode_context(context.get('words'))
    if actual != context:
        raise ValueError('decoded context was altered or local layout source changed')
    if profile not in PROFILES:
        raise ValueError('unknown joint profile')
    if type(tolerance) not in (int, float) or not math.isfinite(tolerance) or not 0 < tolerance <= 1e-3:
        raise ValueError('command tolerance must be finite in (0,.001] pu')
    config = PROFILES[profile]
    measurement = JointMeasurement(**actual['measurement'])
    qp = solve_joint_pq(measurement, config)
    # This snapshot records the invocation before its first SEND; WAIT_CONTROL
    # excludes a prior unresolved write. A later fault flag does not rewrite
    # that historical input to the safety function or authorize any replay.
    safe = apply_joint_safety(measurement, qp, config, write_unresolved=False)

    def comparison(observed, expected):
        status_match = observed['status'] == expected.status.value
        valid_match = observed['valid'] == expected.ok
        command = {}
        if observed['valid'] and expected.ok:
            for name in ('p_cmd', 'q_cmd'):
                reference = getattr(expected, name)
                difference = observed[name] - reference
                command[name] = {'observed': observed[name], 'golden': reference,
                                 'difference': difference, 'absolute_difference': abs(difference),
                                 'within_tolerance': abs(difference) <= tolerance}
        ok = status_match and valid_match and all(row['within_tolerance'] for row in command.values())
        return {'ok': ok, 'observed_status': observed['status'], 'golden_status': expected.status.value,
                'status_match': status_match, 'valid_match': valid_match,
                'commands_compared': bool(command), 'commands': command,
                'golden_reason': expected.reason}

    qp_comparison, safety_comparison = comparison(actual['optimizer'], qp), comparison(actual['safety'], safe)
    return {'schema': COMPARISON_SCHEMA, 'ok': qp_comparison['ok'] and safety_comparison['ok'],
            'profile': profile, 'config': asdict(config), 'absolute_command_tolerance_pu': tolerance,
            'context': actual, 'qp': qp_comparison, 'safety': safety_comparison,
            'candidate_count': {'observed': actual['optimizer']['candidate_count'],
                                'golden': qp.candidate_count, 'exact_match_required': False},
            'read_only': True, 'device_access': False, 'plc_writes': 0,
            'scope': 'saved numerical-context agreement only; no new transmission, ACK or physical verification'}


def contexts_from_json(value: object) -> list[dict]:
    """Extract saved fixed-profile IO/context images, rejecting malformed frames.

    Accept a direct 40/172-WORD list, a {words:[...]} or {data_hex:...} object,
    or nested successful bess-client-io reader reports. Identical raw images
    within one file are deduplicated; no source freshness is inferred.
    """
    found, seen = [], set()

    def add(data):
        decoded = decode_context(data)
        key = tuple(decoded['words'])
        if key not in seen:
            seen.add(key)
            found.append(decoded)

    def visit(node, depth=0, direct=False):
        if depth > 64:
            raise ValueError('saved JSON nesting exceeds bounded inspection')
        if type(node) is list:
            if direct and len(node) in (40, 172) and all(type(w) is int for w in node):
                add(node)
            else:
                for item in node:
                    visit(item, depth+1)
        elif type(node) is dict:
            fixed = node.get('read_profile', node.get('profile')) == 'bess-client-io' and node.get('ok') is True
            if 'data_hex' in node and (direct or fixed):
                if direct and ('ok' in node and node['ok'] is not True):
                    raise ValueError('failed/unknown saved read cannot supply a valid context')
                if direct and any(key in node for key in ('read_profile', 'profile')) and not fixed:
                    raise ValueError('saved reader profile must be successful bess-client-io')
                if type(node['data_hex']) is not str:
                    raise ValueError('data_hex must be a string')
                add(bytes.fromhex(node['data_hex']))
                return
            if direct and 'words' in node:
                if 'ok' in node and node['ok'] is not True:
                    raise ValueError('failed/unknown saved read cannot supply valid WORDs')
                add(node['words'])
                return
            for item in node.values():
                if type(item) in (dict, list):
                    visit(item, depth+1)
        elif direct:
            raise ValueError('local JSON must contain WORDs or saved IO/context objects')

    visit(value, direct=True)
    if not found:
        raise ValueError('no checked joint-context image found in local JSON')
    return found


def main(argv=None) -> int:
    """Read a bounded local JSON file and print evidence JSON; no device access."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='saved context WORDs or USB bess-client-io JSON')
    parser.add_argument('--profile', choices=tuple(PROFILES), default='balanced')
    args = parser.parse_args(argv)
    try:
        if args.input.stat().st_size > 16 * 1024 * 1024:
            raise ValueError('saved JSON exceeds16MiB local inspection bound')
        raw = args.input.read_bytes()
        results = [compare_golden(c, args.profile) for c in contexts_from_json(json.loads(raw))]
        report = {'schema': COMPARISON_SCHEMA, 'ok': all(r['ok'] for r in results),
                  'input_path': str(args.input), 'input_sha256': hashlib.sha256(raw).hexdigest(),
                  'read_only': True, 'device_access': False, 'plc_writes': 0, 'results': results}
    except (ValueError, OSError) as exc:
        report = {'schema': COMPARISON_SCHEMA, 'ok': False, 'status': 'invalid-local-evidence',
                  'error': str(exc), 'read_only': True, 'device_access': False, 'plc_writes': 0}
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if report['ok'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
