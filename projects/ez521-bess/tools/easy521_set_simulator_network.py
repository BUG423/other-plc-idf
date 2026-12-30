"""Fixed USB profile: set the known PLC primary/shared IPv4 to 192.168.5.88.

Default preview is local only. Execute first checks the fixed 38-byte _Ethernet
snapshot (MAC 70ca4d96c9f4, IP 192.168.1.88, /24, command0), then writes exactly
IPCommand1 -> IPAddress -> IPCommand2 with independent sequences and ACKs.
No arbitrary address, value, IP, CPU control, download or rollback is exposed.

Opaque addresses follow SysVarDef/SysDataType order and the independently read
2026-12-02 raw snapshot. WriteMemoryEx H530Communicate VA10013534..10013565
builds count/address/bits/data, selector3/op2. Simulator mp_core.dll SHA256
6b163ef884ec6eb2d00e36ddbc127820f839c8616d76f67565f81f3255614cc8:
mem_write VA65902fbf returns op6/length1 (9-byte outer frame); mem_input
VA659051e4 returns op15/length6 (14-byte error). The ACK has NO address echo.
This does not establish permanent CPU identity, NET2 physical routing, target
program identity, or firmware compatibility beyond the actual returned data.
"""
from __future__ import annotations
# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()


import argparse
import ctypes as C
import importlib.util
import json
import math
import os
from pathlib import Path
import secrets
import struct
import sys
import time


def _adjacent(name):
    spec = importlib.util.spec_from_file_location('_fixed_network_' + name,
                                                Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


application = _adjacent('easy521_application_usb')
memory = _adjacent('easy521_memory_protocol')
PROFILE = 'primary-shared-192.168.5.88'
TRANSFER_TIMEOUT_MS = 1000
SESSION_TIMEOUT_S = 15.0
POST_READ_LIMIT = 4
EXPECTED_MAC = bytes.fromhex('70ca4d96c9f4')
OLD_IP = 0xC0A80158
NEW_IP = 0xC0A80558
MASK = 0xFFFFFF00
_WRITES = {
    'prepare-ip-change': (0x06380090, 16, b'\x01\x00'),
    'stage-fixed-ip': (0x06380030, 32, bytes.fromhex('5805a8c0')),
    'apply-ip-change': (0x06380090, 16, b'\x02\x00'),
}


def build_request(step: str, sequence: int) -> bytes:
    """Build only the fixed Ethernet read or three allowlisted writes.

    sequence is an explicit u16 correlation value, not authentication. Raises
    ValueError for any other step, bool or out-of-range sequence; no I/O.
    """
    if type(sequence) is not int or not 0 <= sequence <= 65535:
        raise ValueError('sequence must be an integer u16')
    if step == 'read-ethernet':
        return memory.build_read_request(profile='ethernet-status', sequence=sequence)
    if step not in _WRITES:
        raise ValueError('only the fixed Ethernet read and three fixed writes are allowed')
    address, bits, data = _WRITES[step]
    return struct.pack('<HBBHHBBIII', 22 + len(data), 1, 3, sequence, 0, 2, 0,
                       1, address, bits) + data


def decode_response(frame: bytes, *, step: str, sequence: int) -> dict:
    """Strictly correlate the fixed read, 9B no-echo ACK, or 14B error.

    Errors remain errors including error code0. No alternate ACK length,
    request echo, extra bytes, selector, sequence, reserved bits or opcode is
    accepted. A write ACK proves protocol acknowledgement, not applied IP.
    """
    request = build_request(step, sequence)
    if step == 'read-ethernet':
        result = memory.parse_read_response(frame, request=request, profile='ethernet-status')
        if result['reserved_u16'] or result['flags_u8']:
            raise ValueError('nonzero memory reply reserved/flags')
        return result
    if type(frame) is not bytes or len(frame) not in (9, 14):
        raise ValueError('fixed write reply must be exactly9B ACK or14B error')
    size, version, selector, observed_seq, reserved, operation = struct.unpack_from('<HBBHHB', frame)
    if (size != len(frame) or version != 1 or selector != 3
            or observed_seq != sequence or reserved):
        raise ValueError('uncorrelated fixed memory reply header')
    if len(frame) == 9 and operation == 6:
        return {'ok': True, 'status': 'memory-write-acknowledged', 'sequence': sequence,
                'ack_scope': 'selector/sequence/opcode only; no address/value echo'}
    if len(frame) == 14 and operation == 15 and frame[9] == 0:
        return {'ok': False, 'status': 'device-error', 'sequence': sequence,
                'error_code_u32': int.from_bytes(frame[10:14], 'little')}
    raise ValueError('unsupported fixed memory write operation/flags/length')


def decode_snapshot(data: bytes) -> dict:
    """Decode exactly38 bytes using the pinned _Ethernet member order.

    MAC is the raw six bytes; IP/mask/gateway are native little-endian DINTs,
    command a little-endian INT at byte18. This is the primary/shared structure,
    not independent NET2-address or physical-routing evidence. No I/O.
    """
    if type(data) is not bytes or len(data) != 38:
        raise ValueError('Ethernet snapshot must be exactly38 bytes')
    return {'mac_hex': data[:6].hex(), 'ip_u32': int.from_bytes(data[6:10], 'little'),
            'mask_u32': int.from_bytes(data[10:14], 'little'),
            'gateway_u32': int.from_bytes(data[14:18], 'little'),
            'ip_command': int.from_bytes(data[18:20], 'little'), 'data_hex': data.hex(),
            'net2_physical_binding_verified': False}


class _FixedNetworkSession(application._Session):
    """Reuse USB acquisition/cleanup, with a declared fixed-memory allowlist.

    Unlike the base application's exchange, this method accepts a named step,
    not caller-provided raw bytes. It sends once, collects at most four chunks,
    and checks the dedicated strict codec above without relaxing old codecs.
    """
    def exchange(self, step, *, sequence):
        request = build_request(step, sequence)
        writing = step in _WRITES
        if writing and not self.writing:
            raise ValueError('read-only fixed session refuses a write')
        record = {'step': step, 'sequence': sequence, 'request_hex': request.hex(),
                  'request_outcome': 'not_sent', 'write_calls': 0, 'read_calls': []}
        self.report['requests'].append(record)
        request_buffer = (C.c_ubyte * len(request)).from_buffer_copy(request)
        transferred = C.c_int()
        self.report['stage'] = step
        timeout = self._remaining()
        record.update(write_calls=1, request_outcome='unknown')
        self.report['request_outcome'] = 'unknown'
        if writing:
            self.report['plc_change_possible'] = True
            self.report['control_writes_started'] += 1
        rc = self.lib.libusb_bulk_transfer(self.handle, 0x02, request_buffer,
                                          len(request), C.byref(transferred), timeout)
        record.update(out_rc=rc, out_transferred=transferred.value)
        self._check(rc, 'send fixed memory request')
        if transferred.value != len(request):
            raise ValueError('partial fixed memory request; unknown, no replay')
        received = bytearray()
        receive_deadline = min(self.deadline, time.monotonic() + TRANSFER_TIMEOUT_MS / 1000)
        for _ in range(4):
            remaining = min(TRANSFER_TIMEOUT_MS,
                            math.ceil((receive_deadline - time.monotonic()) * 1000))
            if remaining <= 0:
                raise ValueError('fixed memory reply deadline expired')
            chunk, transferred = (C.c_ubyte * 512)(), C.c_int()
            rc = self.lib.libusb_bulk_transfer(self.handle, 0x81, chunk, 512,
                                              C.byref(transferred), remaining)
            record['read_calls'].append({'rc': rc, 'transferred': transferred.value})
            if not 0 <= transferred.value <= 512:
                raise ValueError('invalid USB reply byte count')
            received.extend(bytes(chunk[:transferred.value]))
            record['response_hex'] = received.hex()
            self._check(rc, 'receive fixed memory reply')
            if not transferred.value or len(received) > (14 if writing else 60):
                raise ValueError('empty or oversized fixed memory reply')
            if len(received) >= 2:
                expected = int.from_bytes(received[:2], 'little')
                if expected not in ((9, 14) if writing else (14, 60)):
                    raise ValueError('unsupported declared fixed memory reply size')
                if len(received) >= expected:
                    if len(received) != expected:
                        raise ValueError('trailing bytes in fixed memory reply')
                    decoded = decode_response(bytes(received), step=step, sequence=sequence)
                    record['decoded'] = decoded
                    if not decoded['ok']:
                        record['request_outcome'] = 'device_error_response'
                        self.report['request_outcome'] = 'device_error_response'
                        raise ValueError('fixed memory device error; no following write or rollback')
                    record['request_outcome'] = 'correlated_response'
                    self.report['request_outcome'] = 'correlated_response'
                    if writing:
                        self.report['control_writes_acknowledged'] += 1
                    return decoded
        raise ValueError('fixed memory reply incomplete after four chunks')


def configure_network(*, profile=PROFILE, execute=False, linux_device=None,
                      backend_factory=None, lease_directory=None,
                      detach_kernel_driver=False) -> dict:
    """Preview or execute only the fixed three-write USB network transaction.

    Execute opens one leased USB session after host preparation (CLI), checks
    MAC/old IP/mask/cmd before any write, then demands one ACK per write and a
    bounded final readback. Unknown/error after any write stops subsequent
    writes; no retry, reconnect, rollback, CPU or application operation exists.
    backend_factory/lease_directory inject offline tests, never CLI addresses.
    All protocol timeouts are explicit fixed limits; cleanup restores only the
    CDC interface owned by this session. Returns raw transaction evidence;
    protocol ACK and final snapshot do not prove independent NET2 routing.
    """
    report = {'schema': 'plcidf.fixed-usb-network-change.v1', 'profile': profile,
              'ok': False, 'status': 'failed', 'stage': 'arguments', 'device_access': False,
              'requests': [], 'request_outcome': 'not_sent', 'plc_change_possible': False,
              'control_writes_started': 0, 'control_writes_acknowledged': 0,
              'transfer_timeout_ms': TRANSFER_TIMEOUT_MS, 'session_timeout_s': SESSION_TIMEOUT_S,
              'automatic_retries': 0, 'reconnects': 0, 'rollback_attempted': False,
              'network_readback_verified': False, 'net2_physical_binding_verified': False,
              'cpu_identity_verified': False, 'application_identity_verified': False,
              'diagnostics': [],
              'side_effects': 'Primary/shared IPCommand1 -> IPAddress192.168.5.88 -> IPCommand2; mask/gateway not written; bounded USB driver claim/restore',
              'write_preview': [{'step': name, 'request_hex': build_request(name, 0x6201+i).hex()}
                                for i, name in enumerate(_WRITES)]}
    try:
        if profile != PROFILE or type(execute) is not bool or type(detach_kernel_driver) is not bool:
            raise ValueError('choose the fixed profile and explicit boolean execution flags')
        if not execute:
            return {**report, 'ok': True, 'status': 'preview', 'stage': 'preview'}
        bus, address = application.native._location(linux_device)
        sequence = secrets.randbits(16)

        def exchange(session, step):
            nonlocal sequence
            sequence = (sequence + 1) & 0xffff
            return session.exchange(step, sequence=sequence)

        deadline = time.monotonic() + SESSION_TIMEOUT_S
        with application.native.ResourceLease(f'device:linux-usb:{bus}:{address}',
                directory=lease_directory, purpose='fixed primary/shared PLC IP change') as lease:
            report['lease_token'] = lease.record['token']
            report['device_access'] = True
            with _FixedNetworkSession(device=linux_device, timeout_ms=TRANSFER_TIMEOUT_MS,
                    deadline=deadline, report=report, writing=True,
                    backend_factory=backend_factory, detach_kernel_driver=detach_kernel_driver) as session:
                before = decode_snapshot(bytes.fromhex(exchange(session, 'read-ethernet')['data_hex']))
                report['before'] = before
                if (before['mac_hex'] != EXPECTED_MAC.hex() or before['ip_u32'] != OLD_IP
                        or before['mask_u32'] != MASK or before['ip_command'] != 0):
                    raise ValueError('fixed preflight MAC/old IP /24/command0 mismatch; no control write')
                for step in _WRITES:
                    exchange(session, step)
                report['write_sequence_outcome'] = 'three-correlated-acks-no-address-echo'
                report['post_readbacks'] = []
                for index in range(POST_READ_LIMIT):
                    after = decode_snapshot(bytes.fromhex(exchange(session, 'read-ethernet')['data_hex']))
                    report['post_readbacks'].append(after)
                    if (after['mac_hex'] == before['mac_hex'] and after['ip_u32'] == NEW_IP
                            and after['mask_u32'] == before['mask_u32']
                            and after['gateway_u32'] == before['gateway_u32']
                            and after['ip_command'] == 0):
                        report['network_readback_verified'] = True
                        break
                    if index + 1 < POST_READ_LIMIT:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise ValueError('final network readback deadline expired')
                        time.sleep(min(.05, remaining))
                if not report['network_readback_verified']:
                    raise ValueError('bounded final snapshot did not confirm fixed new IP /24/command0')
            if (report.get('cleanup_errors') or report.get('release_rc') != 0
                    or ('kernel_driver_reattach_rc' in report
                        and report['kernel_driver_reattach_rc'] != 0)):
                raise ValueError('USB cleanup failed; transaction evidence retained')
        report.update(ok=True, status='network-readback-verified', stage='complete')
    except (Exception, KeyboardInterrupt) as error:
        report.update(status='unknown' if report['plc_change_possible'] else 'failed')
        report['diagnostics'].append({'stage': report['stage'], 'message': str(error)})
        if isinstance(error, KeyboardInterrupt):
            report['interrupted'] = True
    return report


def main(argv=None):
    """Fixed-profile CLI; preview never prepares host or accesses a device."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=[PROFILE], default=PROFILE)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--output', type=Path, help='new JSON result path; never overwrite')
    args = parser.parse_args(argv)
    output, report = None, None
    try:
        if args.output is not None:
            if not args.output.parent.is_dir():
                raise ValueError('output parent must already exist')
            descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                  getattr(os, 'O_NOFOLLOW', 0), 0o600)
            output = os.fdopen(descriptor, 'w', encoding='utf-8')
        from ez521_adapter.usb_automation import automatic_native_operation

        def operation(**options):
            return configure_network(profile=args.profile, **options)

        report = automatic_native_operation(operation, execute=args.execute)
        text = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        if output is not None:
            output.write(text + '\n')
            output.flush()
        print(text)
        return 0 if report['ok'] else 1
    except (OSError, ValueError, KeyboardInterrupt) as error:
        if report is None:
            report = {'schema': 'plcidf.fixed-usb-network-change.v1',
                      'device_access': False, 'plc_change_possible': False,
                      'requests': [], 'diagnostics': []}
        report.update(ok=False, status='unknown' if report.get('plc_change_possible') else 'failed')
        report['diagnostics'].append({'stage': 'output-or-arguments', 'message': str(error)})
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
        return 1
    finally:
        if output is not None:
            output.close()


if __name__ == '__main__':
    raise SystemExit(main())
