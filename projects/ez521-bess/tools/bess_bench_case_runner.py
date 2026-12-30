#!/usr/bin/env python3
"""Finite isolated PC-server/Easy521 case coordinator, not a PLC downloader.

Inputs: an already deployed strategy manifest, running bess_pc_simulator, and
the existing USB tools. Outputs: fresh JSON evidence per action and one summary.
The PC provides fixture/plant values; only the PLC computes/writes commands.
NET2 uses original FC03 0/28 and separate FC16 28/4,32/4. This coordinator's
only Modbus transaction is read-only FC03 28/8 for initial held-state proof.

Execute accepts exactly one independent case per fresh deployment, issuing
one CPU RUN and STOP, never a download or business
register write. Before resetting the isolated server, CPU STOP is read back
and unresolved writes are rejected. Successful cases stop only after the
server has held the next measurement read and USB reports a nonwriting read
phase with both channels NOT_SENT. No automatic replay/recovery/cleanup STOP
is issued after uncertain USB or business outcomes. Host timestamps/cadence
do not certify the PLC physical scan clock or a complete SLX electrical model.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import secrets
import socket
import struct
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 'plcidf.bess-bench-case-runner.v1'
HISTORICAL_LOW = [.8870623427297492, 1.9578836876427383,
                  .2789434263794131, 1.6398096405721376, 0., 0., 0.]
CASES = {
    'healthy': {'mode': 'fixture', 'values': [1., .5, .2, .5, .6, 0., 0.]},
    'lowQ': {'mode': 'fixture', 'values': [.94, .5, .2, .5, .6, 0., 0.]},
    'forwardP': {'mode': 'fixture', 'values': [1., 1.2, .2, 1.1, .6, 0., 0.]},
    'reverseP': {'mode': 'fixture', 'values': [1., -1.2, .2, 1.1, .6, 0., 0.]},
    'historical_low_zero_tail': {'mode': 'fixture', 'values': HISTORICAL_LOW},
    'historical_low_soc_restored_qfeedback': {'mode': 'fixture',
        'values': HISTORICAL_LOW[:4] + [.6, 0., .4]},
    'out_of_range': {'mode': 'fixture', 'values': [8604.685619067175,
        -.23643233384706266, -27.394735458037353, 119.20774634897737, 0., 0., 0.]},
    'proxy_joint_low_overload': {'mode': 'proxy', 'scenario': 'joint-low-overload',
        'feedback': 'bess', 'timeline': False},
    'proxy_noise': {'mode': 'proxy', 'scenario': 'threshold-noise',
        'feedback': 'bess', 'timeline': False},
    'proxy_nearSOC': {'mode': 'proxy', 'scenario': 'near-soc-boundary',
        'feedback': 'bess', 'timeline': False},
}
STRATEGIES = ('legacy', 'joint-read4', 'joint-read7')
READ_STATES = {'STOPPED', 'OPEN_BEGIN', 'OPEN_POLL', 'TX_READ', 'RX_READ',
               'WAIT_CONTROL', 'READ_BACKOFF'}


class Blocked(RuntimeError):
    """An unresolved prerequisite/outcome; never implies the PLC was stopped."""


def utc():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    """Read one bounded JSON object from local evidence; raise on malformed data."""
    raw = Path(path).read_bytes()
    if not 0 < len(raw) <= 4 * 1024 * 1024:
        raise ValueError('JSON evidence must be nonempty and at most4MiB')
    value = json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(
        ValueError('nonfinite JSON number')))
    if type(value) is not dict:
        raise ValueError('JSON evidence must be an object')
    return value


def exclusive_json(path, value):
    """Write new evidence only; never overwrite a prior action/outcome."""
    with Path(path).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write('\n')


def atomic_control(path, value):
    """Replace the explicitly selected mutable server control file atomically."""
    path = Path(path)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        exclusive_json(temporary, value)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def safe_read_phase(diagnostics):
    """Return a checked read-phase predicate; missing/unknown enum data fail shut.

    The D220 v1 labels come from observe_bess_native_client_usb.py. An
    acknowledged/in-flight/unknown/rejected/partial pair is never cleared.
    """
    try:
        engine = diagnostics['engine']
        state = engine['state']['name']
        pair = (engine['p_outcome']['name'], engine['q_outcome']['name'])
        return state in READ_STATES and pair == ('NOT_SENT', 'NOT_SENT')
    except (KeyError, TypeError):
        return False


def read_held_commands(host, port, *, timeout_s=8.):
    """Perform exactly one real TCP FC03 28/8 and return raw wire/BE64 proof.

    Address/count/word order follow the original Python map and tested server.
    This confirms server-held state only, never a PLC ACK or actuator state.
    No retry, measurement request, FC16, or external command is sent.
    """
    tid = secrets.randbelow(65536)
    request = struct.pack('>HHHBBHH', tid, 0, 6, 1, 3, 28, 8)
    started = time.monotonic()
    deadline = started + timeout_s

    def exact(connection, count):
        result = bytearray()
        while len(result) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('held-state read deadline expired')
            connection.settimeout(remaining)
            block = connection.recv(count - len(result))
            if not block:
                raise OSError('held-state read ended before a complete response')
            result.extend(block)
        return bytes(result)

    with socket.create_connection((host, port), timeout=timeout_s) as connection:
        connection.sendall(request)
        header = exact(connection, 7)
        actual_tid, protocol, length, unit = struct.unpack('>HHHB', header)
        if (actual_tid, protocol, length, unit) != (tid, 0, 19, 1):
            raise ValueError('held-state response MBAP does not match FC03 28/8')
        body = exact(connection, 18)
        if body[:2] != b'\x03\x10':
            raise ValueError('held-state response function/bytecount differs')
    values = list(struct.unpack('>2d', body[2:]))
    if not all(math.isfinite(value) for value in values):
        raise ValueError('held-state response contains nonfinite commands')
    return {'ok': True, 'timestamp_utc': utc(), 'request_hex': request.hex(),
            'response_hex': (header + body).hex(), 'held_PQ': values,
            'duration_ms': (time.monotonic()-started)*1000,
            'scope': 'server-held commands only; not PLC ACK',
            'plc_ack_verified': False, 'automatic_retries': 0}


class UsbCliBackend:
    """Call existing native USB CLIs sequentially, once each, with host limits.

    Explicit linux_device avoids repeated automatic host preparation. Omitted
    location retains existing automatic preparation semantics and may greatly
    exceed the requested200ms sample spacing. No Windows Python is required.
    Every raw CLI JSON is returned to the coordinator for exclusive evidence.
    """
    def __init__(self, linux_device=None):
        self.location = ['--linux-device', linux_device] if linux_device else []

    def _call(self, script, args, *, native_api=None):
        if self.location and native_api is not None:
            # Existing fixed-reader CLIs do not expose explicit CDC detach.
            # Use their public API in a bounded child, never shell interpolation.
            command = [sys.executable, '-c', native_api, self.location[1]]
        else:
            command = [sys.executable, str(ROOT/'tools'/script), *args, *self.location]
        result = subprocess.run(command, capture_output=True, text=True,
                                cwd=ROOT, timeout=80 if not self.location else 18, check=False)
        if len(result.stdout) > 4*1024*1024 or len(result.stderr) > 65536:
            raise ValueError('USB CLI output exceeds evidence bound')
        try:
            report = json.loads(result.stdout)
        except ValueError as error:
            raise ValueError('USB CLI returned no unique JSON report') from error
        if type(report) is not dict:
            raise ValueError('USB CLI JSON must be an object')
        report['runner_subprocess'] = {'returncode': result.returncode,
            'stderr': result.stderr, 'automatic_retries': 0}
        if result.returncode != 0:
            report['ok'] = False
        return report

    def read_cpu(self):
        """Read one fixed GCM-state value; no CPU write or retry."""
        return self._call('read_easy521_usb_runtime.py', ['--transport',
            'linux-native', '--profile', 'gcm-state', '--timeout-ms', '1000', '--execute'],
            native_api="import json,sys;from tools.read_easy521_usb_runtime import read_runtime;"
            "print(json.dumps(read_runtime(execute=True,transport='linux-native',profile='gcm-state',"
            "linux_device=sys.argv[1],timeout_ms=1000,detach_kernel_driver=True)))")

    def read_diag(self):
        """Read/decode one guarded D220 snapshot; no mutation or retry."""
        return self._call('observe_bess_native_client_usb.py', ['--execute',
            '--samples', '1', '--interval-ms', '200', '--timeout-s', '10',
            '--transfer-timeout-ms', '1000', '--detach-kernel-driver'])

    def read_io(self):
        """Read fixed D1000..1171 for offline joint golden comparison."""
        return self._call('read_easy521_usb_memory.py', ['--transport',
            'linux-native', '--profile', 'bess-client-io', '--timeout-ms', '1000', '--execute'],
            native_api="import json,sys;from tools.read_easy521_usb_memory import read_memory;"
            "print(json.dumps(read_memory(execute=True,transport='linux-native',profile='bess-client-io',"
            "linux_device=sys.argv[1],timeout_ms=1000,detach_kernel_driver=True)))")

    def command(self, action):
        """Issue one RUN/STOP, then bounded read-only state confirmation."""
        if action not in ('run', 'stop'):
            raise ValueError('only RUN/STOP are available')
        return self._call('easy521_application_usb.py', [action, '--execute',
            '--wait-state', '--wait-timeout-s', '5', '--session-timeout-s', '10',
            '--timeout-ms', '1000'], native_api="import json,sys;"
            "from tools.easy521_application_usb import set_gcm_and_wait_native;"
            "print(json.dumps(set_gcm_and_wait_native(execute=True,state=" +
            ('1' if action == 'run' else '0') + ",linux_device=sys.argv[1],"
            "timeout_ms=1000,session_timeout_s=10,wait_timeout_s=5,detach_kernel_driver=True)))")


class CaseRunner:
    """Serialize finite case transitions; injectable backend is for host tests.

    Paths are explicit local files. output_dir must be new. The server nonce
    remains fixed for the entire run. Any failed/unknown operation ends the
    run without issuing a cleanup CPU command or replaying a business write.
    """
    def __init__(self, *, strategy, manifest, server_dir, control_file, output_dir,
                 host='127.0.0.1', port=1502, pairs=8, case_timeout_s=30,
                 poll_s=.2, backend=None, readback=None, monotonic=None, sleep=None,
                 capture_io=True):
        if strategy not in STRATEGIES:
            raise ValueError('unknown strategy label')
        if type(pairs) is not int or not 1 <= pairs <= 1000:
            raise ValueError('pairs must be integer1..1000')
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('port must be integer1..65535')
        if any(type(value) not in (int, float) or not math.isfinite(value)
               for value in (case_timeout_s, poll_s)) or not 1 <= case_timeout_s <= 300 or not .1 <= poll_s <= 1:
            raise ValueError('case timeout1..300s; poll interval.1..1s')
        self.strategy, self.manifest = strategy, Path(manifest)
        self.server_dir, self.control_file = Path(server_dir), Path(control_file)
        self.output = Path(output_dir)
        self.host, self.port, self.pairs = host, port, pairs
        self.timeout, self.poll = case_timeout_s, poll_s
        self.backend = backend or UsbCliBackend()
        self.readback = readback or read_held_commands
        self.clock, self.sleep = monotonic or time.monotonic, sleep or time.sleep
        self.capture_io = capture_io
        self.counter, self.server_id = 0, None
        self.report = {'schema': SCHEMA, 'ok': False, 'status': 'not-started',
            'runner_run_id': uuid.uuid4().hex, 'timestamp_utc': utc(),
            'strategy': strategy, 'cases': [], 'steps': [], 'automatic_retries': 0,
            'download_performed': False, 'pc_strategy_execution': False,
            'application_identity_verified': False, 'physical_clock_verified': False,
            'independent_cases_per_deployment': 1,
            'prerequisite': 'Root must freshly download the complete application, independently read it back, and confirm STOP before each independent case. STOP/RUN is not treated as reset proof.',
            'mode_scope': 'joint0=optimized/1=SOCprotective; not legacy mode enums',
            'host_poll_target_s': poll_s}

    def save(self, name, value):
        self.counter += 1
        path = self.output / f'{self.counter:04d}-{name}.json'
        exclusive_json(path, value)
        self.report['steps'].append({'action': name, 'path': str(path)})
        return path

    def step(self, name, call, *, mutation=False):
        self.save(name+'-intent', {'timestamp_utc': utc(), 'action': name,
            'mutation': mutation, 'outcome': 'not-yet-known', 'automatic_retries': 0})
        try:
            result = call()
        except Exception as error:
            self.save(name+'-unknown', {'ok': False, 'error': str(error),
                'outcome': 'unknown', 'plc_change_possible': mutation})
            raise Blocked(f'{name} outcome unavailable; no subsequent device command') from error
        self.save(name, result)
        if not isinstance(result, dict) or result.get('ok') is not True:
            raise Blocked(f'{name} failed/unknown; preserved without retry')
        return result

    def ready(self):
        value = read_json(self.server_dir/'ready.json')
        if value.get('status') != 'listening' or value.get('control_error'):
            raise Blocked('server is not listening with valid control')
        nonce = value.get('server_run_id')
        if not isinstance(nonce, str) or not nonce:
            raise Blocked('server run nonce is missing')
        if self.server_id is None:
            self.server_id = nonce
            self.report['server_run_id'] = nonce
        elif nonce != self.server_id:
            raise Blocked('server restarted; no case resets or CPU command permitted')
        if value.get('command_reply_unknown'):
            raise Blocked('server has an unresolved command reply; no reset/STOP/RUN permitted')
        return value

    def diagnostics(self):
        report = self.step('usb-diag', self.backend.read_diag)
        frames = report.get('frames', [])
        if len(frames) != 1 or type(frames[0].get('diagnostics')) is not dict:
            raise Blocked('one guarded USB diagnostic snapshot is required')
        diagnostics = frames[0]['diagnostics']
        engine = diagnostics.get('engine', {})
        p = engine.get('p_outcome', {}).get('name')
        q = engine.get('q_outcome', {}).get('name')
        state = engine.get('state', {}).get('name')
        if state in {'UNKNOWN_LOCKED', 'PARTIAL_LOCKED'} or 'UNKNOWN' in (p, q):
            raise Blocked('PLC reports unresolved/partial business write; no reset/STOP/RUN permitted')
        return diagnostics

    def cpu(self):
        report = self.step('usb-cpu-read', self.backend.read_cpu)
        state = report.get('raw_value')
        if type(state) is not int or state not in (0, 1):
            raise Blocked('CPU RUN/STOP readback is unknown')
        return state

    def command(self, action):
        result = self.step('usb-'+action, lambda: self.backend.command(action), mutation=True)
        if result.get('status') != 'state-confirmed' or result.get('last_observed_state') != (1 if action == 'run' else 0):
            raise Blocked(f'{action} did not receive independent state confirmation')

    def initial_quiet(self):
        state = self.cpu()
        if state != 0:
            raise Blocked('fresh independent case requires existing CPU STOP; runner does not stop a prior application')
        diagnostics = self.diagnostics()
        if not safe_read_phase(diagnostics):
            raise Blocked('initial PLC channels must both be NOT_SENT in a nonwriting read phase')
        counters = (diagnostics.get('engine', {}).get('read_generation'),
                    diagnostics.get('engine', {}).get('completed_cycles'),
                    diagnostics.get('control', {}).get('submissions'))
        if any(type(value) is not int or value != 0 for value in counters):
            raise Blocked('independent case needs guarded read_generation/completed_cycles/submissions all0; fresh download/readback required')

    def run(self, cases):
        """Execute selected finite cases; return JSON status, leaving unknown intact.

        This method creates a fresh evidence directory. No automatic cleanup
        STOP runs on failure. ``completed`` proves transport execution/quiescence,
        not golden algorithm agreement or actual plant stability.
        """
        if len(cases) != 1 or cases[0] not in CASES:
            raise ValueError('select exactly1 independent case per fresh full download/readback; STOP/RUN reset behavior is not device-verified')
        if self.output.exists() or self.output.is_symlink() or not self.output.parent.is_dir():
            raise ValueError('output directory must be new under an existing parent')
        manifest_bytes = self.manifest.read_bytes()
        if not 0 < len(manifest_bytes) <= 4*1024*1024:
            raise ValueError('manifest must be nonempty and bounded')
        read_json(self.manifest)
        self.output.mkdir()
        self.report.update(status='running', controller_manifest_path=str(self.manifest.resolve()),
            controller_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
            identity_scope='caller-selected already-downloaded manifest; device identity unverified')
        try:
            self.save('server-initial', self.ready())
            self.initial_quiet()
            for case_name in cases:
                self.run_case(case_name)
            self.report.update(ok=True, status='completed',
                outcome_scope='PLC network execution and USB quiescence; golden/plant performance separate')
        except (Exception, KeyboardInterrupt) as error:
            self.report.update(ok=False, status='blocked_unresolved', error=str(error),
                cleanup_cpu_command_issued=False,
                disposition='Preserve PLC/server state; reconcile evidence before any retry or reset.')
        exclusive_json(self.output/'summary.json', self.report)
        return self.report

    def run_case(self, name):
        if self.cpu() != 0:
            raise Blocked('case transition requires CPU STOP readback')
        self.ready()
        control_id = f'{self.report["runner_run_id"]}-{len(self.report["cases"]):02d}-{name}'
        config = {**CASES[name], 'control_id': control_id, 'reset_state': True,
                  'reset_commands': True}
        invalid = name == 'out_of_range'
        if not invalid:
            config['pause_after_pairs'] = self.pairs
        case = {'case': name, 'control_id': control_id, 'status': 'running',
            'strategy': self.strategy, 'server_run_id': self.server_id,
            'expected': 'invalid measurement rejected without FC16' if invalid else 'P/Q pairs followed by held read',
            'counterfactual': name == 'historical_low_soc_restored_qfeedback', 'config': config}
        self.report['cases'].append(case)
        self.save('case-control', config)
        atomic_control(self.control_file, config)
        deadline = self.clock()+self.timeout
        while True:
            ready = self.ready()
            if ready.get('control_id') == control_id:
                break
            if self.clock() >= deadline:
                raise Blocked('server did not acknowledge the new control ID')
            self.sleep(self.poll)
        baseline_reads = ready.get('read_count', 0)
        baseline_writes = ready.get('write_count', 0)
        self.save('case-server-initial', ready)
        zero = self.step('server-held-readback', lambda: self.readback(self.host, self.port))
        if zero.get('held_PQ') != [0., 0.]:
            raise Blocked('isolated server held commands are not independently read back as zero')
        zero_ready = self.ready()
        if (zero_ready.get('control_id') != control_id or zero_ready.get('held_PQ') != [0., 0.]
                or zero_ready.get('write_count', 0) != baseline_writes):
            raise Blocked('server control/write state changed during zero-state proof')
        self.save('server-zero-provision', {'server_run_id': self.server_id,
            'control_id': control_id, 'server_ready': zero_ready, 'readback': zero,
            'provisioning_scope': 'isolated PC-server initial state; never fabricated PLC ACK'})
        self.command('run')
        samples = 0
        while self.clock() < deadline:
            sample_start = self.clock()
            ready = self.ready()
            if ready.get('control_id') != control_id:
                raise Blocked('control ID changed during an active case')
            diag = self.diagnostics()
            samples += 1
            self.save('case-server-sample', ready)
            if self.capture_io and self.strategy != 'legacy':
                self.step('usb-client-io', self.backend.read_io)
            if invalid:
                rejected = ready.get('read_count', 0)-baseline_reads >= self.pairs
                no_writes = ready.get('write_count', 0) == baseline_writes
                error = diag.get('engine', {}).get('error', {}).get('name')
                if not no_writes:
                    raise Blocked('out-of-range case unexpectedly wrote a command')
                quiet = rejected and error == 'VALUE' and safe_read_phase(diag)
                case['quiesce_scope'] = 'immutable invalid fixture and USB VALUE/read-only recovery; no accepted sample can trigger writes'
            else:
                quiet = (ready.get('read_paused') is True and
                    ready.get('completed_reply_pairs', 0) >= self.pairs and safe_read_phase(diag))
            if quiet:
                # Re-read immediately before the single STOP. The server holds
                # FC03 so a successful case cannot enter a fresh write phase.
                final = self.diagnostics()
                if not safe_read_phase(final):
                    raise Blocked('final pre-STOP snapshot left the nonwriting read phase')
                self.ready()
                self.command('stop')
                case.update(status='completed', samples=samples,
                    completed_reply_pairs=ready.get('completed_reply_pairs'),
                    final_diagnostics=final, stopped_state_readback=0)
                self.save('case-complete', case)
                return
            self.sleep(max(0, self.poll-(self.clock()-sample_start)))
        raise Blocked('case deadline reached without proven quiescence; no automatic STOP')


def main(argv=None):
    """Preview without I/O; explicit execute permits only the documented actions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--strategy', choices=STRATEGIES, default='legacy')
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--server-dir', type=Path)
    parser.add_argument('--control-file', type=Path)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=1502)
    parser.add_argument('--cases', nargs='+', choices=tuple(CASES), default=['healthy'])
    parser.add_argument('--pairs', type=int, default=8)
    parser.add_argument('--case-timeout-s', type=float, default=30)
    parser.add_argument('--poll-s', type=float, default=.2)
    parser.add_argument('--linux-device')
    parser.add_argument('--no-capture-io', action='store_true')
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({'schema': SCHEMA, 'ok': True, 'status': 'preview',
            'strategy': args.strategy, 'cases': args.cases, 'device_access': False,
            'network_access': False, 'automatic_retries': 0,
            'execute_requires_exactly_one_case_per_fresh_deployment': True}, ensure_ascii=False))
        return 0
    try:
        if any(value is None for value in (args.manifest, args.server_dir, args.control_file, args.output_dir)):
            raise ValueError('execute requires manifest, server-dir, control-file and output-dir')
        if args.linux_device is not None and re.fullmatch(r'[0-9]+:[0-9]+', args.linux_device) is None:
            raise ValueError('linux-device must be explicit BUS:ADDRESS')
        runner = CaseRunner(strategy=args.strategy, manifest=args.manifest,
            server_dir=args.server_dir, control_file=args.control_file,
            output_dir=args.output_dir, host=args.host, port=args.port, pairs=args.pairs,
            case_timeout_s=args.case_timeout_s, poll_s=args.poll_s,
            backend=UsbCliBackend(args.linux_device),
            capture_io=not args.no_capture_io)
        report = runner.run(args.cases)
    except (OSError, ValueError) as error:
        report = {'schema': SCHEMA, 'ok': False, 'status': 'failed-arguments',
                  'error': str(error), 'device_access': False}
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if report.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
