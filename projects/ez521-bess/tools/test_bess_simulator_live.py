#!/usr/bin/env python3
"""Bounded Linux/WSL simulator read -> original Python control -> P/Q writes.

Uses the existing stdlib Modbus TCP session and the original control function,
CONTROLLER_P and delayed initial state from modbus_realtime.py. Only those AST
definitions are loaded; its imports, GUI, CSV and top-level code are not run.
Wire contract: seven big-endian binary64 values at0..27, separate FC16 P at28
and Q at32 (four registers each). This is the PC acceptance path, not PLC
execution, a deployed application, sample freshness or physical timing proof.

Default is an offline preview. --execute alone reads and computes without
writing. Both --execute and --enable-control permit each finite cycle's P/Q
pair, followed by command-register readback. One connection/overall deadline,
no reconnect/retry/replay; the first failure stops. A write with an uncertain
outcome remains unknown, including a partial P/Q pair. No automatic zero/reset
write, CPU operation, PLC download or GUI is provided.
"""
from __future__ import annotations
# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()


import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import sys
import time

ROOT = Path(__file__).absolute().parents[1]
if __package__ in (None, ''):
    sys.path.insert(0, str(ROOT / 'python'))
    sys.path.insert(0, str(ROOT))
from ez521_bess import modbus

SCHEMA = 'plcidf.bess.pc-simulator-live.v1'
SOURCE = ROOT / 'reference/modbus_realtime.py'


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _source_bytes(path):
    path = Path(path).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('controller source must not use symlinks')
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or not 1 <= before.st_size <= 1024 * 1024:
        raise ValueError('controller source must be a bounded ordinary file')
    identity = lambda s: (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        if identity(os.fstat(stream.fileno())) != identity(before):
            raise ValueError('controller source changed before read')
        raw = stream.read(1024 * 1024 + 1)
        if (len(raw) != before.st_size or identity(os.fstat(stream.fileno())) != identity(before)
                or identity(path.stat()) != identity(before)):
            raise ValueError('controller source changed during read')
    return raw


def load_controller(source_path=SOURCE):
    """Load only the original control definition and literal defaults, offline.

    source_path is a bounded local Python source. Returns function, fresh35
    parameter list, fresh20-element delayed state and source evidence. No
    module import or other top-level expression from that file is executed.
    Duplicate/missing definitions, decorators/default expressions, nonliteral
    arrays or malformed finite defaults raise ValueError before networking.
    This is source reuse, not a sandbox for untrusted controller functions.
    """
    raw = _source_bytes(source_path)
    tree = ast.parse(raw.decode('utf-8-sig'), filename=str(source_path))
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'control']
    arrays = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in ('CONTROLLER_P', 'controller_state_delayed'):
                    if target.id in arrays:
                        raise ValueError('duplicate original controller defaults')
                    arrays[target.id] = ast.literal_eval(node.value)
    if len(functions) != 1 or set(arrays) != {'CONTROLLER_P', 'controller_state_delayed'}:
        raise ValueError('requires one original control and both literal defaults')
    function = functions[0]
    if (function.decorator_list or function.args.defaults or function.args.kw_defaults
            or function.returns is not None or function.args.vararg or function.args.kwarg
            or function.args.kwonlyargs or function.args.posonlyargs
            or [a.arg for a in function.args.args] != [*modbus.MEASUREMENT_NAMES, 'state', 'p']
            or any(a.annotation is not None for a in function.args.args)):
        raise ValueError('controller signature/defaults differ from the original plain function')
    parameters, initial_state = arrays['CONTROLLER_P'], arrays['controller_state_delayed']
    for name, values, count in (('parameters', parameters, 35), ('initial state', initial_state, 20)):
        if (not isinstance(values, list) or len(values) != count
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in values)):
            raise ValueError('original ' + name + ' must be a complete finite literal list')
    namespace = {'math': math, '__builtins__': {'abs': abs, 'min': min, 'max': max}}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source_path), 'exec'), namespace)
    evidence = dict(path=str(Path(source_path).absolute()), sha256=_sha(raw),
                    function='control', parameters=parameters.copy(), initial_state=initial_state.copy(),
                    loader='selected AST function plus literal defaults; original module not imported')
    return namespace['control'], parameters.copy(), initial_state.copy(), evidence


def perform(endpoint, *, execute=False, enable_control=False, cycles=1, interval_s=.02,
            capture_feedback=False, source_path=SOURCE, expected_source_sha256=None,
            session_factory=None, transport='linux-native', source_ip=None):
    """Preview or perform1..500 finite PC cycles on one explicit TCP endpoint.

    endpoint must use simulator_binary64 and supplies a total timeout<=30s.
    interval_s is0.005..1 seconds between cycle starts, without catch-up bursts.
    Both execution/control booleans are required for writes; read-only execution
    still evaluates the unchanged control and retains its delayed state. Every
    P/Q write is separately acknowledged, then eight command words are compared.
    Optional feedback is a subsequent measurement sample, without a causality
    claim. Original source bytes are rechecked before every cycle and before
    its first write. Failure stops immediately, with no follow-up write/retry.
    Returns JSON evidence; argument/source/transport failures are captured.
    session_factory(endpoint, record) may inject a compatible bounded session;
    the default is the existing Linux stdlib session. windows-native requires
    an explicit fixed192.168.5.10 source, the bridge's5.13:502/unit1 peer and a
    factory supplied by its CLI. This selector never changes system routing.
    """
    started, session = time.monotonic(), None
    write_started = False
    result = dict(schema=SCHEMA, ok=False, status='failed', stage='arguments',
                  timestamp_utc=datetime.now(timezone.utc).isoformat(), execute=execute,
                  enable_control=enable_control, device_access=False, plc_change_possible=False,
                  transport=transport, source_ip=source_ip,
                  request_outcome='not_sent', retries=0, automatic_reconnect=False,
                  connection=dict(attempts=0, established=False), packets=[], cycles=[],
                  completed_cycles=0, wire=dict(protocol='simulator_binary64', byte_order='big',
                  register_order='big', read_address=0, read_count=28,
                  writes=[dict(address=28, count=4), dict(address=32, count=4)]),
                  assurance=dict(controller='original Python control, defaults and delayed initial state',
                  plc_execution='not-performed', target_identity='unknown', measurement_freshness='unverified',
                  sample_atomicity='unverified', simulator_response='unverified', physical_timing='unverified',
                  pq_pair_atomic=False))
    try:
        if (not isinstance(endpoint, modbus.Endpoint) or endpoint.protocol != 'simulator_binary64'
                or any(type(flag) is not bool for flag in (execute, enable_control, capture_feedback))):
            raise ValueError('requires binary64 Endpoint and explicit boolean permissions')
        if transport not in ('linux-native', 'windows-native') or (session_factory is not None and not callable(session_factory)):
            raise ValueError('transport must select a supported session and factory must be callable')
        if transport == 'windows-native':
            if (source_ip != '192.168.5.10' or (endpoint.host, endpoint.port, endpoint.unit_id) != ('192.168.5.13', 502, 1)
                    or session_factory is None):
                raise ValueError('windows-native requires explicit source192.168.5.10, peer192.168.5.13:502/unit1 and its session factory')
        elif source_ip is not None:
            raise ValueError('linux-native does not implement source binding; source-ip is only for windows-native')
        if type(cycles) is not int or not 1 <= cycles <= 500:
            raise ValueError('cycles must be integer1..500')
        request_budget = cycles * (4 + int(capture_feedback) if enable_control else 1)
        if transport == 'windows-native' and request_budget > 1024:
            raise ValueError('selected Windows cycles exceed its1024-request bound; choose fewer cycles')
        if type(interval_s) not in (int, float) or not math.isfinite(interval_s) or not .005 <= interval_s <= 1:
            raise ValueError('interval_s must be finite0.005..1 seconds')
        control, parameters, state, source = load_controller(source_path)
        if expected_source_sha256 is not None and expected_source_sha256 != source['sha256']:
            raise ValueError('selected original controller source SHA256 differs')
        result.update(source=source, target=dict(host=endpoint.host, port=endpoint.port, unit_id=endpoint.unit_id),
                      configured_cycles=cycles, interval_s=interval_s, timeout_s=endpoint.timeout_s,
                      planned_request_count=request_budget,
                      controller_nominal_step_s=parameters[0], timing_scope='host pacing; parameter vector unchanged')
        if not execute:
            result.update(ok=True, status='preview', stage='preview',
                          planned_mode='read-compute-write' if enable_control else 'read-compute-only')
            return result
        deadline = started + endpoint.timeout_s
        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise TimeoutError('whole-operation deadline exhausted; no next operation started')
            return seconds
        def source_recheck():
            if _sha(_source_bytes(source_path)) != source['sha256']:
                raise ValueError('original controller source changed; no next write started')
        remaining(); source_recheck()
        session = (modbus._Session if session_factory is None else session_factory)(endpoint, result)
        session.deadline = deadline
        if transport == 'windows-native' and getattr(session, 'max_requests', request_budget) < request_budget:
            raise ValueError('Windows session request budget cannot cover all planned cycles; no connection started')
        result['stage'] = 'connect'
        result['device_access'] = True
        session.connect()
        for index in range(cycles):
            remaining(); source_recheck()
            cycle_started = time.monotonic()
            frame = dict(index=index, started_s=cycle_started - started, writes=[], readback=dict(status='not-started'))
            result['cycles'].append(frame)
            result['stage'] = 'measurements'
            words = session.read(0, 28)
            values = modbus.decode_values(words, 'simulator_binary64', 7)
            frame.update(measurement_words=words, measurements=modbus.validate_measurements(values), state_before=state.copy())
            result['stage'] = 'control'
            output = control(*values, state.copy(), parameters.copy())
            if not isinstance(output, tuple) or len(output) != 9:
                raise ValueError('original controller returned an unexpected result shape')
            pcmd, qcmd, mode, next_state, svp, svq, kp, kq, confidence = output
            numeric = [pcmd, qcmd, mode, svp, svq, kp, kq, confidence]
            if (not isinstance(next_state, list) or len(next_state) != 20
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in numeric + next_state)
                    or not -.8 <= pcmd <= .8 or not 0 <= qcmd <= .4 or mode not in (0, 1, 2, 3)):
                raise ValueError('controller result is nonfinite or outside original command limits')
            remaining()
            command_words = [modbus.encode_values([pcmd], 'simulator_binary64'),
                             modbus.encode_values([qcmd], 'simulator_binary64')]
            frame.update(control=dict(Pcmd=pcmd, Qcmd=qcmd, mode=mode, sVP=svp, sVQ=svq,
                                      kP=kp, kQ=kq, confidence=confidence), state_next=next_state.copy(),
                         planned_words=dict(Pcmd=command_words[0], Qcmd=command_words[1]))
            if enable_control:
                remaining(); source_recheck()
                result['stage'] = 'write'
                for address, payload in zip((28, 32), command_words):
                    remaining()
                    write = dict(address=address, count=4, words=payload, status='unknown', attempts=1)
                    frame['writes'].append(write)
                    write_started = True
                    result.update(plc_change_possible=True, request_outcome='unknown')
                    session.write(address, payload)
                    write['status'] = 'acknowledged'
                result['stage'] = 'readback'
                frame['readback']['status'] = 'unknown'
                observed = session.read(28, 8)
                matches = observed == command_words[0] + command_words[1]
                frame['readback'].update(words=observed, matches=matches, status='matched' if matches else 'different')
                if not matches:
                    raise ValueError('command-register bytes differ after acknowledged P/Q writes')
                if capture_feedback:
                    result['stage'] = 'feedback'
                    feedback_words = session.read(0, 28)
                    frame['feedback'] = dict(words=feedback_words,
                        measurements=modbus.validate_measurements(modbus.decode_values(feedback_words, 'simulator_binary64', 7)),
                        causal_response='unverified')
                remaining()
            state = next_state.copy()
            frame['finished_s'] = time.monotonic() - started
            result['completed_cycles'] += 1
            if index + 1 < cycles:
                delay = max(0., interval_s - (time.monotonic() - cycle_started))
                if delay >= remaining():
                    raise TimeoutError('whole-operation deadline would expire before next cycle')
                if delay:
                    time.sleep(delay)
        result.update(ok=True, status='commands-readback' if enable_control else 'read-only-samples',
                      stage='complete', request_outcome='finite-command-pairs-acknowledged-and-readback' if enable_control else 'read-only-samples',
                      final_state=state.copy())
        return result
    except (Exception, KeyboardInterrupt) as exc:
        result.update(ok=False, status='unknown' if write_started else 'failed',
                      error=dict(type=type(exc).__name__, message=str(exc)))
        if write_started:
            result['request_outcome'] = 'unknown'
        return result
    finally:
        if session is not None:
            try:
                session.close()
                result['transport_cleanup_complete'] = True
            except (Exception, KeyboardInterrupt) as exc:
                # Cleanup failure cannot erase an uncertain write or trigger
                # a new connection. Already recorded ACK/readback stays visible.
                result['transport_cleanup_complete'] = False
                result['close_error'] = dict(type=type(exc).__name__, message=str(exc))
        result.update(elapsed_s=time.monotonic() - started, finished_at_utc=datetime.now(timezone.utc).isoformat())


def main(argv=None):
    """CLI with explicit IP and permissions; optional evidence never overwrites."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True, help='explicit simulator IP; no hostname/fallback discovery')
    parser.add_argument('--transport', choices=('linux-native', 'windows-native'), default='linux-native')
    parser.add_argument('--source-ip', help='windows-native requires explicit fixed192.168.5.10 source binding')
    parser.add_argument('--port', type=int, default=502)
    parser.add_argument('--unit-id', type=int, default=1)
    parser.add_argument('--timeout-s', type=float, default=3, help='total connection/cycles deadline, seconds<=30')
    parser.add_argument('--cycles', type=int, default=1)
    parser.add_argument('--interval-s', type=float, default=.02)
    parser.add_argument('--execute', action='store_true', help='connect and read; by itself permits no writes')
    parser.add_argument('--enable-control', action='store_true', help='together with execute permits original P/Q writes')
    parser.add_argument('--capture-feedback', action='store_true')
    parser.add_argument('--expected-source-sha256')
    parser.add_argument('--output', type=Path, help='new JSON evidence file under an existing directory')
    args, stream = vars(parser.parse_args(argv)), None
    try:
        output = args.pop('output')
        if output is not None:
            stream = output.open('x', encoding='utf-8')
        endpoint = modbus.Endpoint(args.pop('host'), port=args.pop('port'), unit_id=args.pop('unit_id'),
                                   timeout_s=args.pop('timeout_s'), protocol='simulator_binary64')
        if args['transport'] == 'windows-native':
            from tools.bess_windows_tcp_socket import make_session_factory
            count = args['cycles'] * (4 + int(args['capture_feedback']) if args['enable_control'] else 1)
            args['session_factory'] = make_session_factory(execute=args['execute'], max_requests=max(1, min(1024, count)))
        result = perform(endpoint, **args)
        rendered = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        if stream is not None:
            stream.write(rendered)
        sys.stdout.write(rendered)
        return 0 if result['ok'] else 1
    except (OSError, ValueError, TypeError, ImportError) as exc:
        sys.stdout.write(json.dumps(dict(schema=SCHEMA, ok=False, status='failed', error=str(exc))) + '\n')
        return 1
    finally:
        if stream is not None:
            stream.close()


if __name__ == '__main__':
    raise SystemExit(main())
