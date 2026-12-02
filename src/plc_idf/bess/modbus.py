"""BESS preparation, read-only observation and bounded Modbus transactions.

Inputs are explicit endpoint/configuration and seven per-unit measurements;
outputs are JSON-compatible evidence. ``simulator_binary64`` follows
modbus_realtime.py and plc/modbus_register_map.csv (PDU addresses 0..35,
big-endian bytes and register order). ``easy521_real32_candidate`` follows
plc/easy521/modbus_register_map_real32.csv: this proposed map is NOT evidence
of D/global-variable bindings or a configured Modbus service on a real PLC.

This module runs no Python control policy, PLC task, download or RUN/STOP.
The prepare entry reuses offline commissioning conversion; observe reads only
the output mailbox, independently of synthetic-input injection. Its separate
contract is described in projects/bess_supervisor/MAILBOX_PROTOCOL.md.
FC16 acknowledgment and command-register readback do not prove application
execution or simulator response. A subsequent measurement read is an observed
sample only; causation, freshness and synchronization remain unverified.

The stdlib TCP implementation uses one connection, no retries, no reconnect and
one overall deadline (seconds). A write started with a lost/malformed reply
remains unknown. Callers must not automatically replay unknown operations.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import math
from pathlib import Path
import socket
import struct
import sys
import time
import tomllib
from typing import Any

MEASUREMENT_NAMES = ('Vpu', 'Pline', 'Qline', 'loading', 'SOC', 'Pess', 'Qess')
# Proposed commissioning ranges documented in plc/easy521/README.md. They are
# validation bounds, not evidence of actual simulator engineering-unit scaling.
MEASUREMENT_RANGES = ((0.5, 1.5), (-2.5, 2.5), (-2.5, 2.5), (0., 2.),
                      (0., 1.), (-1., 1.), (-1., 1.))
PROTOCOLS = {'simulator_binary64': ('d', 4), 'easy521_real32_candidate': ('f', 2)}
PROVENANCE_KEYS = ('source_sha256', 'build_id', 'deployment_id', 'target_identity')
SCHEMA = 'plcidf.bess-modbus.v1'


@dataclass(frozen=True)
class Endpoint:
    """Explicit TCP target and wire profile, with a total timeout in seconds.

    ``host`` is an unscoped IPv4/IPv6 literal; unit_id is 0..255. Provenance
    values are user-supplied labels, not authenticated device identity. Unknown
    fields are emitted as null. Construction validates without network access.
    """
    host: str
    port: int = 502
    unit_id: int = 1
    timeout_s: float = 3.0
    protocol: str = 'simulator_binary64'
    provenance: dict[str, str | None] = field(default_factory=dict)
    config_sha256: str | None = None
    binding_verified: bool = False

    def __post_init__(self):
        if not isinstance(self.host, str) or '%' in self.host:
            raise ValueError('host must be an explicit unscoped IP literal')
        object.__setattr__(self, 'host', str(ipaddress.ip_address(self.host)))
        for name, value, minimum, maximum in (('port', self.port, 1, 65535),
                                              ('unit_id', self.unit_id, 0, 255)):
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f'{name} must be an integer in [{minimum}, {maximum}]')
        if (type(self.timeout_s) not in (int, float) or not math.isfinite(self.timeout_s)
                or not 0 < self.timeout_s <= 30):
            raise ValueError('timeout_s must be finite in (0, 30] seconds for the whole operation')
        if type(self.binding_verified) is not bool:
            raise ValueError('binding_verified must be a boolean operator declaration')
        if self.protocol not in PROTOCOLS:
            raise ValueError(f'protocol must be one of {tuple(PROTOCOLS)}')
        if not isinstance(self.provenance, dict) or any(
                key not in PROVENANCE_KEYS or (value is not None and not isinstance(value, str))
                for key, value in self.provenance.items()):
            raise ValueError(f'provenance accepts string values for {PROVENANCE_KEYS}')
        object.__setattr__(self, 'provenance', dict(self.provenance))

    @property
    def words_per_value(self) -> int:
        """Return the wire width in uint16 registers; no side effects."""
        return PROTOCOLS[self.protocol][1]


def load_endpoint(path: str | Path) -> Endpoint:
    """Read a TOML ``[bess]`` table; return validated config without networking.

    Raises OSError, TOMLDecodeError or ValueError on unreadable/invalid input.
    Extra root tables are allowed so this can coexist with project metadata.
    Unknown keys inside [bess] are rejected to catch silent configuration typos.
    """
    raw = Path(path).read_bytes()
    data = tomllib.loads(raw.decode('utf-8'))
    values = data.get('bess')
    if not isinstance(values, dict):
        raise ValueError('configuration requires a [bess] table')
    allowed = {'host', 'port', 'unit_id', 'timeout_s', 'protocol', 'provenance',
               'binding_verified', 'mailbox'}
    if set(values) - allowed:
        raise ValueError(f'unknown [bess] keys: {sorted(set(values) - allowed)}')
    if 'host' not in values:
        raise ValueError('[bess].host is required; no device address is assumed')
    endpoint_values = {key: value for key, value in values.items() if key != 'mailbox'}
    return Endpoint(**endpoint_values, config_sha256=hashlib.sha256(raw).hexdigest())


def encode_values(values: list[float] | tuple[float, ...], protocol: str) -> list[int]:
    """Encode finite per-unit numbers as big-endian uint16 registers.

    No register/byte swaps are applied. ValueError rejects NaN, infinity,
    booleans and binary32 overflow; no network or file side effects occur.
    """
    if protocol not in PROTOCOLS:
        raise ValueError('unknown wire protocol')
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
        raise ValueError('wire values must be finite real numbers')
    try:
        raw = struct.pack('>' + PROTOCOLS[protocol][0] * len(values), *values)
    except (OverflowError, struct.error) as exc:
        raise ValueError('value cannot be represented by the wire format') from exc
    return list(struct.unpack('>' + 'H' * (len(raw) // 2), raw))


def decode_values(words: list[int], protocol: str, count: int) -> list[float]:
    """Decode exactly ``count`` finite values; reject short/invalid word lists.

    Input words are 0..65535, count is a positive integer. Raises ValueError
    for count, encoding, length or nonfinite payload errors. No side effects.
    """
    if protocol not in PROTOCOLS or type(count) is not int or count <= 0:
        raise ValueError('unknown protocol or invalid value count')
    fmt, width = PROTOCOLS[protocol]
    if (len(words) != width * count
            or any(type(word) is not int or not 0 <= word <= 65535 for word in words)):
        raise ValueError('register count or uint16 word differs from the wire contract')
    raw = struct.pack('>' + 'H' * len(words), *words)
    values = list(struct.unpack('>' + fmt * count, raw))
    if not all(math.isfinite(value) for value in values):
        raise ValueError('nonfinite measurement or command payload')
    return values


def validate_measurements(values: list[float]) -> dict[str, float]:
    """Return named, finite per-unit measurements within commissioning bounds.

    SOC/loading are ratios; other channels use the original model's pu units.
    Raises ValueError on malformed/out-of-range input; no side effects. These
    bounds do not establish data age, source identity or sample atomicity.
    """
    if len(values) != 7:
        raise ValueError('expected seven complete measurement values')
    for name, value, (low, high) in zip(MEASUREMENT_NAMES, values, MEASUREMENT_RANGES):
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f'{name} must be finite in [{low}, {high}]')
    return dict(zip(MEASUREMENT_NAMES, values))


class _Session:
    """One socket and total deadline; MBAP fields follow Modbus TCP framing."""
    def __init__(self, endpoint: Endpoint, record: dict):
        self.endpoint, self.record = endpoint, record
        self.deadline = time.monotonic() + endpoint.timeout_s
        self.transaction = 0
        self.sock: socket.socket | None = None

    def _remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('BESS operation exceeded its total deadline')
        return remaining

    def connect(self):
        self.record['connection']['attempts'] += 1
        # Explicit IP literal selects exactly one family/address, preventing
        # hostname resolution and fallback connection attempts.
        family = socket.AF_INET6 if ':' in self.endpoint.host else socket.AF_INET
        self.sock = socket.socket(family, socket.SOCK_STREAM)
        self.sock.settimeout(self._remaining())
        self.sock.connect((self.endpoint.host, self.endpoint.port))
        self.record['connection']['established'] = True

    def _receive(self, count: int) -> bytes:
        result = bytearray()
        while len(result) < count:
            self.sock.settimeout(self._remaining())
            part = self.sock.recv(count - len(result))
            if not part:
                raise ConnectionError(f'connection closed with {count - len(result)} response bytes missing')
            result.extend(part)
        return bytes(result)

    def request(self, pdu: bytes) -> bytes:
        self.transaction += 1
        packet = struct.pack('>HHHB', self.transaction, 0, len(pdu) + 1, self.endpoint.unit_id) + pdu
        self.record['packets'].append({'direction': 'send-attempt', 'hex': packet.hex()})
        self.sock.settimeout(self._remaining())
        self.sock.sendall(packet)
        header = self._receive(7)
        transaction, protocol, length, unit = struct.unpack('>HHHB', header)
        if protocol != 0 or not 2 <= length <= 254:
            self.record['packets'].append({'direction': 'received', 'hex': header.hex()})
            raise ValueError('invalid Modbus TCP protocol identifier or MBAP length')
        reply = self._receive(length - 1)
        self.record['packets'].append({'direction': 'received', 'hex': (header + reply).hex()})
        if transaction != self.transaction or unit != self.endpoint.unit_id:
            raise ValueError('Modbus transaction or unit identifier differs from request')
        if reply[0] == (pdu[0] | 0x80):
            raise ValueError(f'Modbus exception response: {reply.hex()}')
        if reply[0] != pdu[0]:
            raise ValueError('Modbus response function differs from request')
        return reply

    def read(self, address: int, count: int) -> list[int]:
        reply = self.request(struct.pack('>BHH', 3, address, count))
        if len(reply) != 2 + count * 2 or reply[1] != count * 2:
            raise ValueError('FC03 byte count or payload length differs from request')
        return list(struct.unpack('>' + 'H' * count, reply[2:]))

    def write(self, address: int, words: list[int]):
        payload = struct.pack('>' + 'H' * len(words), *words)
        reply = self.request(struct.pack('>BHHB', 16, address, len(words), len(payload)) + payload)
        if reply != struct.pack('>BHH', 16, address, len(words)):
            raise ValueError('FC16 acknowledgment address/count differs from request')

    def close(self):
        if self.sock is not None:
            self.sock.close()


def perform(action: str, endpoint: Endpoint, *, pcmd: float | None = None,
            qcmd: float | None = None, execute: bool = False,
            capture_feedback: bool = False) -> dict[str, Any]:
    """Capture one sample or preview/execute one two-command FC16 transaction.

    ``action`` is read/write. Commands are pu with |Pcmd|<=0.8 and
    0<=Qcmd<=0.4, matching original controller output limits. Write preview
    opens no socket. Explicit execute sends one FC16 for both commands, then
    FC03 command-register readback; capture_feedback adds one measurement read.
    Read accepts neither commands nor execute/capture_feedback flags.

    Return statuses: preview, sample, readback, failed (before write), unknown
    (any unsuccessful outcome once write begins). Errors are recorded; no
    retry/reconnect/replay occurs. Actual network writes require execute=True.
    The entire connection and requests share endpoint.timeout_s seconds.
    """
    result = {
        'schema': SCHEMA, 'ok': False, 'status': 'failed', 'stage': 'arguments',
        'timestamp_utc': datetime.now(timezone.utc).isoformat(), 'action': action,
        'target': {'host': endpoint.host, 'port': endpoint.port, 'unit_id': endpoint.unit_id},
        'protocol': endpoint.protocol, 'timeout_s': endpoint.timeout_s,
        'timeout_scope': 'whole operation', 'retries': 0, 'automatic_reconnect': False,
        'provenance': {key: endpoint.provenance.get(key) for key in PROVENANCE_KEYS},
        'config_sha256': endpoint.config_sha256,
        'transport_source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'connection': {'attempts': 0, 'established': False},
        'write': {'attempts': 0, 'status': 'not-started'},
        'readback': {'status': 'not-started'}, 'feedback': {'status': 'not-sampled'},
        'packets': [],
        'assurance': {
            'target_identity': 'user-supplied or unknown; not authenticated',
            'plc_execution': 'unverified', 'simulator_response': 'unverified',
            'measurement_freshness': 'unverified', 'sample_atomicity': 'unverified',
            'plc_register_binding': 'unverified', 'application_deployment': 'not-performed',
        },
    }
    session = None
    write_started = False
    try:
        if type(execute) is not bool or type(capture_feedback) is not bool:
            raise ValueError('execute and capture_feedback must be explicit booleans')
        if action not in ('read', 'write'):
            raise ValueError('action must be read or write')
        if action == 'read' and (pcmd is not None or qcmd is not None or execute or capture_feedback):
            raise ValueError('read accepts no commands, execute or capture_feedback')
        address = 7 * endpoint.words_per_value
        if action == 'write':
            words = encode_values([pcmd, qcmd], endpoint.protocol)
            if not (-0.8 <= pcmd <= 0.8 and 0 <= qcmd <= 0.4):
                raise ValueError('commands exceed controller limits: |Pcmd|<=0.8, 0<=Qcmd<=0.4 pu')
            if execute and endpoint.protocol == 'easy521_real32_candidate' and not endpoint.binding_verified:
                raise ValueError('REAL32 candidate addresses are unbound; verify the deployed register mapping first')
            result['requested_commands'] = {'Pcmd': pcmd, 'Qcmd': qcmd}
            result['write'].update(address=address, count=len(words), words=words)
            if not execute:
                result.update(ok=True, status='preview', stage='preview')
                return result
        result['stage'] = 'connect'
        session = _Session(endpoint, result)
        session.connect()
        if action == 'read':
            result['stage'] = 'measurements'
            words = session.read(0, 7 * endpoint.words_per_value)
            result['measurement_words'] = words
            result['measurements'] = validate_measurements(decode_values(words, endpoint.protocol, 7))
            result.update(ok=True, status='sample')
            return result
        result['stage'] = 'write'
        write_started = True
        result['write'].update(attempts=1, status='unknown')
        session.write(address, words)
        result['write']['status'] = 'acknowledged'
        result['stage'] = 'readback'
        result['readback']['status'] = 'unknown'
        observed = session.read(address, len(words))
        result['readback'].update(words=observed, matches=observed == words)
        if observed != words:
            result['readback']['status'] = 'different'
            raise ValueError('command-register readback differs; cause is not established')
        decoded = decode_values(observed, endpoint.protocol, 2)
        result['readback'].update(status='matched', commands=dict(zip(('Pcmd', 'Qcmd'), decoded)))
        if capture_feedback:
            result['stage'] = 'feedback'
            result['feedback']['status'] = 'unknown'
            measurement_words = session.read(0, 7 * endpoint.words_per_value)
            result['feedback']['words'] = measurement_words
            result['feedback']['measurements'] = validate_measurements(
                decode_values(measurement_words, endpoint.protocol, 7))
            result['feedback']['status'] = 'sampled'
            result['feedback']['causal_response'] = 'unverified'
        result.update(ok=True, status='readback')
        return result
    except (Exception, KeyboardInterrupt) as exc:
        result.update(ok=False, status='unknown' if write_started else 'failed',
                      error={'type': type(exc).__name__, 'message': str(exc)})
        return result
    finally:
        if session is not None:
            session.close()
        result['finished_at_utc'] = datetime.now(timezone.utc).isoformat()


def configure_parser(parser: argparse.ArgumentParser) -> None:
    """Add BESS subcommands to a standalone or plcidf argparse parser.

    Endpoint configuration uses namespace.bess_config to preserve plcidf's
    global --config. This function performs no file or network access.
    """
    subs = parser.add_subparsers(dest='action', required=True)
    for action in ('read', 'write'):
        sub = subs.add_parser(action)
        sub.add_argument('--endpoint-config', '--config', dest='bess_config', required=True,
                         help='TOML file containing [bess]')
        sub.add_argument('--output', type=Path, help='save the same JSON evidence locally')
        if action == 'write':
            sub.add_argument('--pcmd', type=float, required=True, help='active power, pu')
            sub.add_argument('--qcmd', type=float, required=True, help='reactive power, pu')
            sub.add_argument('--execute', action='store_true', help='send exactly one FC16')
            sub.add_argument('--capture-feedback', action='store_true', help='sample measurements after readback')
    exercise = subs.add_parser('exercise', help='PC injects one mailbox frame and observes remote PLC results')
    exercise.add_argument('--endpoint-config', '--config', dest='bess_config', required=True)
    exercise.add_argument('--output', type=Path)
    exercise.add_argument('--values', type=float, nargs=7, required=True,
                          metavar='PU', help='Vpu Pline Qline loading SOC Pess Qess')
    exercise.add_argument('--sequence', type=int, required=True, help='new monotonically increasing frame ID')
    exercise.add_argument('--enable', action='store_true')
    exercise.add_argument('--reset', action='store_true')
    exercise.add_argument('--invalid', action='store_true', help='publish invalid-data flag')
    exercise.add_argument('--execute', action='store_true')

    from .commissioning import configure_parser as configure_prepare
    prepare = subs.add_parser('prepare', help='convert engineering inputs and preview a mailbox frame offline')
    configure_prepare(prepare)

    observe = subs.add_parser('observe', help='read the output mailbox without publishing any input')
    observe.add_argument('--endpoint-config', '--config', dest='bess_config', required=True)
    observe.add_argument('--samples', type=int, default=1, help='bounded sample count, 1..50')
    observe.add_argument('--interval', type=float, default=0.02, help='seconds between reads, 0..0.5')
    observe.add_argument('--preview', action='store_true', help='show the read plan without connecting')
    observe.add_argument('--output', type=Path, help='save the same observation JSON locally')

    timing = subs.add_parser('timing-check', help='assess explicit timing settings offline; no WCET claim')
    for name in ('task-ms', 'measurement-ms'):
        timing.add_argument('--' + name, type=float, required=True, help='explicit configured period, milliseconds')
    for name in ('window-scans', 'dwell-scans', 'recover-scans', 'timeout-scans'):
        timing.add_argument('--' + name, type=int, required=True, help='explicit positive invocation count')
    timing.add_argument('--output', type=Path, help='save identical configured/derived JSON locally')


def validate_result_path(output: Path | None, *inputs: str | Path | None) -> None:
    """Reject an output alias of a CLI input before any network operation.

    Paths are local; symlink/hardlink aliases of existing files are included.
    Raises ValueError for a collision or OSError for inaccessible metadata.
    No file or device is modified. This guards normal use, not concurrent
    filesystem replacements between validation and writing the result.
    """
    if output is None:
        return
    destination = Path(output).resolve()
    for item in inputs:
        if item is None:
            continue
        source = Path(item).resolve()
        if source == destination or (destination.exists() and source.exists()
                                     and destination.samefile(source)):
            raise ValueError('--output must not overwrite an input/configuration file')


def emit_result(result: dict, output: Path | None = None) -> int:
    """Print JSON, optionally saving identical UTF-8 bytes; return 0/1 by ok.

    Explicit output creates parent directories and writes that local file.
    OSError propagates on persistence failure, before stdout claims success.
    Callers validate output aliases before performing device operations.
    No network access or device operation occurs in this function.
    """
    rendered = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered, encoding='utf-8')
    sys.stdout.write(rendered)
    return 0 if result['ok'] else 1


def run_args(args: argparse.Namespace) -> int:
    """Prepare locally or perform explicit BESS I/O, printing/saving evidence.

    Invalid local config raises ValueError/OSError before networking. Prepare
    never loads an endpoint; observe uses only output-mailbox reads. --output
    saves identical stdout JSON. Success returns 0, runtime failure returns 1;
    local file/config errors propagate to the calling CLI's diagnostics.
    """
    validate_result_path(args.output, getattr(args, 'bess_config', None),
                         getattr(args, 'profile', None), getattr(args, 'input', None),
                         getattr(args, 'config', None))
    if args.action == 'timing-check':
        from .timing import assess_timing
        result = assess_timing(task_ms=args.task_ms, measurement_ms=args.measurement_ms,
                               window_scans=args.window_scans, dwell_scans=args.dwell_scans,
                               recover_scans=args.recover_scans, timeout_scans=args.timeout_scans)
        return emit_result({'ok': True, 'status': 'assessed', **result}, args.output)
    if args.action == 'prepare':
        from .commissioning import preview_files
        result = preview_files(args.profile, args.input, sequence=args.sequence,
                               enable=args.enable, reset=args.reset, valid=not args.invalid)
        return emit_result(result, args.output)
    endpoint = load_endpoint(args.bess_config)
    if args.action == 'observe':
        from .mailbox import load_mailbox
        from .observe import observe
        result = observe(endpoint, load_mailbox(args.bess_config), samples=args.samples,
                         interval_s=args.interval, preview=args.preview)
    elif args.action == 'exercise':
        from .mailbox import exercise as run_exercise, load_mailbox
        mailbox = load_mailbox(args.bess_config)
        result = run_exercise(endpoint, mailbox, args.values, sequence=args.sequence,
                              enable=args.enable, reset=args.reset, valid=not args.invalid,
                              execute=args.execute)
    else:
        options = ({'pcmd': args.pcmd, 'qcmd': args.qcmd, 'execute': args.execute,
                'capture_feedback': args.capture_feedback} if args.action == 'write' else {})
        result = perform(args.action, endpoint, **options)
    return emit_result(result, args.output)


def main(argv: list[str] | None = None) -> int:
    """Standalone CLI; invalid local configuration exits 2 before networking."""
    parser = argparse.ArgumentParser(description=__doc__)
    configure_parser(parser)
    args = parser.parse_args(argv)
    try:
        return run_args(args)
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
