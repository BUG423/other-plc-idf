#!/usr/bin/env python3
"""Finite read-only USB monitor for the existing Easy521 BESS native client.

Inputs: explicit current Linux BUS:ADDRESS and caller-selected deployed manifest.
Outputs: atomic live.json/latest.json, data.csv, samples.jsonl, raw.jsonl, target/binding
and final summary under one new directory. Each cycle serially reads CPU GCM,
D200..211 output mailbox, D220..251 diagnostics and D1000..1171 IO using existing APIs
with explicit scoped CDC detach/restore. It never prepares/reconnects USB,
writes a PLC variable, changes CPU mode, downloads, or opens a network socket.
USB OUT packets encode fixed READ requests; they are not Modbus business writes.

The first failed read/decode stops and preserves raw evidence without retry.
Legacy context schema2 publishes seven actual controller inputs in guarded IO
D1060..1099. Older applications leave CSV inputs unavailable. D200 calculated
commands, PLC-reported ACKs and server-received FC16 values are separate facts.
Manifest SHA binds caller provenance, not independently verified PLC identity.
Host sampling/deadlines do not establish physical scan timing or source age.
"""
from __future__ import annotations
# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()


import argparse
from contextlib import ExitStack
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys
import time
import uuid
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'python'))
from tools.read_easy521_usb_runtime import read_runtime
from tools.read_easy521_usb_memory import read_memory
from tools.observe_bess_native_client_usb import decode_diagnostics, OUTCOMES, CONTROL_ERRORS
from ez521_bess.mailbox import output_frame

SCHEMA = 'plcidf.bess-usb-live-monitor.v1'
SHANGHAI = ZoneInfo('Asia/Shanghai')
CSV_FIELDS = ('timestamp_shanghai', 'timestamp_utc', 'monitor_run_id', 'sample_index',
    'monitor_status', 'cpu_state', 'input_status', 'input_generation', 'read_generation',
    'completed_cycles', 'input_generation_changed', 'new_input_sample', 'input_fresh',
    'input_feedback_estimated', 'Vpu', 'Pline', 'Qline', 'loading', 'SOC', 'Pess', 'Qess',
    'calculated_Pcmd', 'calculated_Qcmd', 'calculated_mode', 'calculated_valid',
    'last_ack_Pcmd', 'last_ack_Qcmd', 'p_outcome', 'q_outcome',
    'engine_state', 'engine_error', 'mailbox_Pcmd', 'mailbox_Qcmd',
    'mailbox_output_valid', 'context_publish_sequence', 'manifest_sha256')


def utc():
    return datetime.now(timezone.utc).isoformat()


def timestamps():
    """Return one host instant as UTC and Shanghai ISO8601(+08:00); not PLC time."""
    instant = datetime.now(timezone.utc)
    return {'timestamp_utc': instant.isoformat(),
            'timestamp_shanghai': instant.astimezone(SHANGHAI).isoformat()}


def initialize_csv(path):
    """Create a new CSV header only. This helper performs no USB/network action."""
    with Path(path).open('x', newline='', encoding='utf-8') as stream:
        csv.writer(stream).writerow(CSV_FIELDS)


def validate_csv_append(path):
    """Require an existing exact header before append; never truncate history."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError('csv-path must be an existing ordinary nonsymlink header file')
    with path.open(newline='', encoding='utf-8') as stream:
        if next(csv.reader(stream), None) != list(CSV_FIELDS):
            raise ValueError('csv-path header differs from current monitor CSV contract')


def decode_legacy_context(words):
    """Decode only the agreed legacy telemetry schema in D1060..1099.

    A previous application without this schema is explicitly unavailable;
    network receive-buffer residue is never substituted for controller input.
    Schema2 is tools/bess_native_client_main.c publish(): w0/38 guards,
    w3 flags(valid/model/snapshot bits0/1/2), w4 input-generation, w6 cycles,
    w8 consumed-sequence, w10..23 actual held/core seven REAL32 inputs,
    w24/26 calculatedP/Q, w28/30 lastACK P/Q, w32mode, w33/34 outcomes,
    w35controlerror, w36 submissions. WORD bytes are little endian in USB;
    DWORD/REAL pairs use high WORD first. No measurement timestamp is provided.
    Recognized-but-torn/malformed telemetry raises ValueError, stopping reads.
    """
    if (type(words) is not list or len(words) != 172 or
            any(type(value) is not int or not 0 <= value <= 65535 for value in words)):
        raise ValueError('IO requires exactly172 uint16 WORDs')
    context = words[60:100]
    if context[2] != 2:
        return {'status': 'unavailable', 'schema_version': context[2],
            'input_valid': False, 'scope': 'old/other application; no stable legacy input context'}
    def u32(index):
        return (context[index] << 16) | context[index+1]
    def real(index):
        value = struct.unpack('>f', struct.pack('>HH', *context[index:index+2]))[0]
        if not math.isfinite(value):
            raise ValueError('legacy telemetry contains nonfinite REAL32')
        return value
    guard = u32(0)
    if not 0 < guard <= 0x7fffffff or guard != u32(38):
        raise ValueError('legacy telemetry publication guards are torn or uninitialized')
    flags = context[3]
    if flags & ~7 or context[32] not in range(4) or context[33] >= len(OUTCOMES) or context[34] >= len(OUTCOMES) or context[35] >= len(CONTROL_ERRORS):
        raise ValueError('legacy telemetry flags/mode/outcome/error enum differs from schema2')
    generation = u32(4)
    values = [real(index) for index in range(10, 24, 2)]
    p, q, ap, aq = (real(index) for index in (24, 26, 28, 30))
    if not (-.8000001 <= p <= .8000001 and 0 <= q <= .4000001 and
            -.8000001 <= ap <= .8000001 and 0 <= aq <= .4000001):
        raise ValueError('legacy telemetry P/Q exceeds existing controller limits')
    return {'status': 'available' if generation else 'awaiting_first_input',
        'schema_version': 2, 'publish_sequence': guard, 'input_generation': generation,
        'completed_cycles': u32(6), 'consumed_input_sequence': u32(8),
        'feedback_estimated': bool(flags & 2), 'input_valid': bool(flags & 4) and generation > 0,
        'used_values': values if generation else None, 'calculated_p': p, 'calculated_q': q,
        'calculated_valid': bool(flags & 1), 'last_ack_p': ap, 'last_ack_q': aq,
        'mode': context[32], 'p_outcome': OUTCOMES[context[33]],
        'q_outcome': OUTCOMES[context[34]], 'control_error': CONTROL_ERRORS[context[35]],
        'submissions': u32(36),
        'counter_scope': 'published low32 only; no reset/wrap extension inferred',
        'ack_scope': 'per-channel last acknowledged values, initial0 before first ACK; not physical execution',
        'snapshot_scope': 'actual old-ST held4 and core3 used before current model step; not reconstructed from RX buffer'}


def csv_row(sample, report):
    """Flatten one observation; a CSV row is not evidence of a new business write."""
    context = sample.get('input_context', {})
    engine = sample.get('diagnostics', {}).get('engine', {})
    mailbox = sample.get('output', {})
    values = context.get('used_values') or [None]*7
    return dict(zip(CSV_FIELDS, (
        sample.get('timestamp_shanghai'), sample.get('timestamp_utc'), report['monitor_run_id'],
        sample['sample_index'], report['status'], sample.get('cpu', {}).get('name'),
        context.get('status', 'unavailable'), context.get('input_generation'),
        engine.get('read_generation'), context.get('completed_cycles', engine.get('completed_cycles')),
        sample.get('input_generation_changed', False), sample.get('new_input_sample', False),
        sample.get('input_fresh', False), context.get('feedback_estimated'), *values,
        context.get('calculated_p', mailbox.get('Pcmd')),
        context.get('calculated_q', mailbox.get('Qcmd')), context.get('mode', mailbox.get('mode')),
        context.get('calculated_valid', mailbox.get('output_valid')),
        context.get('last_ack_p'), context.get('last_ack_q'),
        context.get('p_outcome', engine.get('p_outcome', {}).get('name')),
        context.get('q_outcome', engine.get('q_outcome', {}).get('name')),
        engine.get('state', {}).get('name'), engine.get('error', {}).get('name'),
        mailbox.get('Pcmd'), mailbox.get('Qcmd'), mailbox.get('output_valid'),
        context.get('publish_sequence'), report['manifest_sha256'])))


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def new_json(path, value):
    """Create evidence exclusively; collisions never overwrite earlier reports."""
    with Path(path).open('x', encoding='utf-8') as stream:
        stream.write(encode(value)+'\n')


def atomic_json(path, value):
    """Replace only the designated mutable live-state file atomically."""
    path = Path(path)
    temporary = path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        new_json(temporary, value)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def monitor(*, execute=False, linux_device=None, manifest=None, output_dir=None,
            duration_s=300, interval_ms=1000, timeout_ms=1000, stop_file=None,
            csv_path=None, runtime_reader=None, memory_reader=None, monotonic=None, sleep=None):
    """Read fixed USB profiles sequentially for a finite host interval.

    duration_s: .1..3600 host seconds; interval_ms:500..5000 between cycle
    starts; timeout_ms:1..5000 per existing transfer budget. Existing session
    setup/cleanup can overrun the cooperative deadline; no new read starts
    after it. A stop-file check occurs before every read and between cycles.
    Explicit BUS:ADDRESS is mandatory for execute; no auto-discovery/preparation.
    Optional dependencies support host-only tests and never add real retries.
    Returns status preview/completed/stopped/error; failure preserves raw/last
    valid values and issues no cleanup CPU command. csv_path optionally appends
    to an existing exact header; all session evidence still uses a new directory.
    """
    if type(execute) is not bool:
        raise ValueError('execute must be boolean')
    if type(duration_s) not in (int, float) or not math.isfinite(duration_s) or not .1 <= duration_s <= 3600:
        raise ValueError('duration-s must be finite in.1..3600')
    if type(interval_ms) is not int or not 500 <= interval_ms <= 5000:
        raise ValueError('interval-ms must be integer500..5000')
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= 5000:
        raise ValueError('timeout-ms must be integer1..5000')
    if linux_device is not None and (not isinstance(linux_device, str) or re.fullmatch(r'[0-9]+:[0-9]+', linux_device) is None):
        raise ValueError('linux-device must be explicit BUS:ADDRESS')
    report = {'schema': SCHEMA, 'ok': True, 'status': 'preview',
        'monitor_run_id': uuid.uuid4().hex, **timestamps(),
        'requested_linux_device': linux_device, 'duration_s': duration_s,
        'interval_ms': interval_ms, 'transfer_timeout_ms': timeout_ms,
        'automatic_retries': 0, 'device_access_attempted': False,
        'cpu_commands': 0, 'business_writes': 0, 'downloads': 0,
        'network_access': False, 'host_usb_prepare': False,
        'application_identity_verified': False, 'physical_clock_verified': False,
        'input7_source': 'guarded legacy schema2 actual-used values; older applications unavailable',
        'scope': 'USB output/diagnostic software reports; not physical actuator response or plant stability',
        'completed_samples': 0, 'raw_reads': 0}
    if not execute:
        return report
    if linux_device is None or manifest is None or output_dir is None:
        raise ValueError('execute requires linux-device, manifest and new output-dir')
    path, manifest_path = Path(output_dir), Path(manifest)
    if path.exists() or path.is_symlink() or not path.parent.is_dir():
        raise ValueError('output-dir must be new under an existing parent')
    manifest_raw = manifest_path.read_bytes()
    if not 0 < len(manifest_raw) <= 4*1024*1024:
        raise ValueError('manifest must be a nonempty JSON object at most4MiB')
    manifest_value = json.loads(manifest_raw)
    if type(manifest_value) is not dict:
        raise ValueError('manifest must be a JSON object')
    if csv_path is not None:
        validate_csv_append(csv_path)
    # No files are made until all local inputs have been checked.
    path.mkdir()
    destination_csv = Path(csv_path) if csv_path else path/'data.csv'
    if csv_path is None:
        initialize_csv(destination_csv)
    stop_path = Path(stop_file) if stop_file else path/'STOP'
    clock, pause = monotonic or time.monotonic, sleep or time.sleep
    runtime, memory = runtime_reader or read_runtime, memory_reader or read_memory
    started = clock()
    deadline = started+float(duration_s)
    report.update(status='running', output_dir=str(path.resolve()),
        stop_file=str(stop_path.resolve()), manifest_path=str(manifest_path.resolve()),
        manifest_sha256=hashlib.sha256(manifest_raw).hexdigest(),
        monitor_source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        csv_path=str(destination_csv.resolve()),
        manifest_scope='caller-selected deployment provenance; target application not authenticated')
    new_json(path/'binding.json', report)
    atomic_json(path/'live.json', report)
    atomic_json(path/'latest.json', report)
    target_saved = False
    operation = None
    sample = None
    previous_generation = None

    def finish_sample_status():
        if stop_path.exists():
            return 'stopped'
        if clock() >= deadline:
            return 'completed'
        return None

    try:
        with ExitStack() as stack:
            raw_stream = stack.enter_context((path/'raw.jsonl').open('x', encoding='utf-8'))
            sample_stream = stack.enter_context((path/'samples.jsonl').open('x', encoding='utf-8'))
            csv_stream = stack.enter_context(destination_csv.open('a', newline='', encoding='utf-8'))
            csv_writer = csv.DictWriter(csv_stream, fieldnames=CSV_FIELDS)
            while True:
                finished = finish_sample_status()
                if finished:
                    report.update(status=finished)
                    break
                cycle_started = clock()
                sample = {'sample_index': report['completed_samples']+1,
                    **timestamps(), 'host_elapsed_s': clock()-started}
                for operation, profile in (('gcm', 'gcm-state'),
                    ('output', 'bess-output-mailbox'), ('diagnostics', 'bess-client-diagnostics'),
                    ('io', 'bess-client-io')):
                    finished = finish_sample_status()
                    if finished:
                        report.update(status=finished, partial_sample=sample)
                        break
                    budget_ms = min(timeout_ms, max(1, int((deadline-clock())*1000/3)))
                    options = dict(execute=True, transport='linux-native', profile=profile,
                        linux_device=linux_device, timeout_ms=budget_ms,
                        detach_kernel_driver=True)
                    report['device_access_attempted'] = True
                    began = utc()
                    try:
                        raw = (runtime if operation == 'gcm' else memory)(**options)
                    except Exception as error:
                        raw = {'ok': False, 'error': str(error), 'request_outcome': 'unknown',
                            'scope': 'reader exception; no retry or follow-up USB operation'}
                    evidence = {'sample_index': sample['sample_index'], 'operation': operation,
                        'started_utc': began, 'finished_utc': utc(), 'report': raw}
                    raw_stream.write(encode(evidence)+'\n');raw_stream.flush()
                    report['raw_reads'] += 1
                    if operation == 'gcm' and not target_saved:
                        new_json(path/'target.json', {'requested_linux_device': linux_device,
                            'first_read_target': raw.get('target') if isinstance(raw, dict) else None,
                            'first_raw_report': raw, 'permanent_cpu_identity_verified': False})
                        target_saved = True
                    if not isinstance(raw, dict) or raw.get('ok') is not True:
                        raise OSError(f'{operation} read failed; see full raw.jsonl; no retry')
                    expected_schema = 'plcidf.usb-runtime-observation.v1' if operation == 'gcm' else 'plcidf.usb-memory-observation.v1'
                    if raw.get('schema') != expected_schema or raw.get('read_profile') != profile:
                        raise ValueError('fixed USB report schema/profile does not match request')
                    observed_target = raw.get('target', {}).get('linux_device')
                    if observed_target is not None and tuple(map(int, observed_target.split(':'))) != tuple(map(int, linux_device.split(':'))):
                        raise ValueError('reader target location differs from explicit BUS:ADDRESS')
                    if operation == 'gcm':
                        state = raw.get('raw_value')
                        if type(state) is not int or state not in (0, 1):
                            raise ValueError('unknown GCM-state value')
                        sample['cpu'] = {'raw_value': state, 'name': 'RUN' if state else 'STOP',
                            'scope': 'vendor static mapping; separate from application identity'}
                    else:
                        words = raw.get('value_candidate', {}).get('words')
                        if operation == 'io':
                            sample['input_context'] = decode_legacy_context(words)
                        else:
                            sample[operation] = output_frame(words) if operation == 'output' else decode_diagnostics(words)
                if report['status'] != 'running':
                    break
                report['completed_samples'] += 1
                context = sample.get('input_context', {})
                generation = context.get('input_generation')
                engine = sample.get('diagnostics', {}).get('engine', {})
                healthy = (sample.get('cpu', {}).get('raw_value') == 1 and
                    engine.get('error', {}).get('name') == 'NONE' and
                    engine.get('state', {}).get('name') not in
                        {'STOPPED', 'UNBOUND', 'READ_BACKOFF', 'FAULT_LOCKED', 'UNKNOWN_LOCKED', 'PARTIAL_LOCKED'} and
                    context.get('input_valid') is True and context.get('control_error') == 'OK' and
                    context.get('p_outcome') not in {'UNKNOWN', 'REJECTED'} and
                    context.get('q_outcome') not in {'UNKNOWN', 'REJECTED'})
                sample['input_generation_changed'] = generation is not None and generation != previous_generation
                sample['new_input_sample'] = bool(healthy and generation and
                    (previous_generation is None or generation > previous_generation))
                sample['input_fresh'] = sample['new_input_sample']
                sample['input_freshness_scope'] = 'new published PLC input generation and healthy sampled communication; source acquisition age unknown'
                if generation is not None:
                    previous_generation = generation
                sample['host_duration_s'] = clock()-cycle_started
                sample_stream.write(encode(sample)+'\n');sample_stream.flush()
                report['latest'] = sample
                report['elapsed_s'] = clock()-started
                csv_writer.writerow(csv_row(sample, report));csv_stream.flush()
                atomic_json(path/'live.json', report)
                atomic_json(path/'latest.json', report)
                pause(max(0, min(interval_ms/1000-(clock()-cycle_started), deadline-clock())))
    except (Exception, KeyboardInterrupt) as error:
        report.update(ok=False, status='error', failed_operation=operation,
            partial_sample=sample, error=str(error), cleanup_cpu_command_issued=False,
            disposition='Stopped reading immediately; preserve evidence and end this process before programming.')
    report.update(elapsed_s=max(0, clock()-started),
        deadline_exceeded=clock()>deadline, finished_utc=utc())
    if report.get('latest'):
        report['latest']['input_fresh'] = False
        report['latest']['new_input_sample'] = False
        report['latest']['freshness_after_monitor_exit'] = False
    atomic_json(path/'live.json', report)
    atomic_json(path/'latest.json', report)
    new_json(path/'summary.json', report)
    return report


def main(argv=None):
    """Preview by default. Execute is bounded, foreground and strictly read-only."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--linux-device')
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--duration-s', type=float, default=300)
    parser.add_argument('--interval-ms', type=int, default=1000)
    parser.add_argument('--timeout-ms', type=int, default=1000)
    parser.add_argument('--stop-file', type=Path)
    parser.add_argument('--csv-path', type=Path, help='append only to an existing exact CSV header; never overwrite')
    args = parser.parse_args(argv)
    try:
        report = monitor(**vars(args))
    except (OSError, ValueError) as error:
        report = {'schema': SCHEMA, 'ok': False, 'status': 'failed-arguments',
            'error': str(error), 'device_access_attempted': False}
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if report.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
