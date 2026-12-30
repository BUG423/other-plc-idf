"""Fixed USB writer codecs and fake C-ABI execution; no device access."""
import importlib.util
import json
from pathlib import Path
import struct

import pytest


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ROOT = Path(__file__).resolve().parents[2]
tool = load('tested_fixed_network', ROOT / 'tools/easy521_set_simulator_network.py')
base = load('fixed_network_usb_fake', Path(__file__).with_name('test_easy521_linux_usb.py'))
RAW_BEFORE = bytes.fromhex(
    '70ca4d96c9f45801a8c000ffffff0101a8c00000657468300000000000000000000000000000')


class NetworkUsb(base.ScopedDriverUsb):
    def __init__(self, *, before=RAW_BEFORE, bad_at=None, mutation=None,
                 post_stuck=False, split=False, **kwargs):
        super().__init__(**kwargs)
        self.before = before
        self.bad_at, self.mutation = bad_at, mutation
        self.post_stuck, self.split = post_stuck, split
        self.changed, self.pending, self.writes = False, bytearray(), []

    def _bulk_transfer(self, handle, endpoint, data, length, transferred, timeout):
        assert 0 < timeout <= 1000
        if endpoint == 0x02:
            request = bytes(data[:length])
            self.sent.append(request)
            self.pending.clear()
            if self.bad_at == len(self.sent) and self.mutation == 'partial-out':
                base.set_pointer(transferred, base.C.c_int, length-1)
                return 0
            base.set_pointer(transferred, base.C.c_int, length)
            return 0
        assert endpoint == 0x81 and length == 512
        request = self.sent[-1]
        if self.bad_at == len(self.sent) and self.mutation == 'timeout':
            base.set_pointer(transferred, base.C.c_int, 0)
            return -7
        if not self.pending:
            sequence = int.from_bytes(request[4:6], 'little')
            if request[8] == 1:
                assert request == tool.build_request('read-ethernet', sequence)
                snapshot = bytearray(self.before)
                if self.changed and not self.post_stuck:
                    snapshot[6:10] = bytes.fromhex('5805a8c0')
                response = bytearray(struct.pack('<HBBHHBBIII', 60, 1, 3, sequence,
                    0, 2, 0, 1, 0x06380000, 304) + snapshot)
            else:
                step = list(tool._WRITES)[len(self.writes)]
                assert request == tool.build_request(step, sequence)
                self.writes.append(step)
                self.changed = step == 'apply-ip-change'
                response = bytearray(struct.pack('<HBBHHB', 9, 1, 3, sequence, 0, 6))
            if self.bad_at == len(self.sent):
                if self.mutation == 'sequence': response[4] ^= 1
                elif self.mutation == 'selector': response[3] = 4
                elif self.mutation == 'long-ack': response.extend(b'\0'*5);response[:2]=b'\x0e\0'
                elif self.mutation == 'error':
                    response = bytearray(struct.pack('<HBBHHBBI',14,1,3,sequence,0,15,0,0))
                elif self.mutation == 'op': response[8] = 2
            self.pending.extend(response)
        amount = min(7 if self.split else 512, len(self.pending))
        for index, byte in enumerate(self.pending[:amount]): data[index] = byte
        del self.pending[:amount]
        base.set_pointer(transferred, base.C.c_int, amount)
        self.received += 1
        return 0


def execute(tmp_path, fake=None, **kwargs):
    fake = fake or NetworkUsb()
    return tool.configure_network(execute=True, linux_device='001:004',
        backend_factory=lambda: tool.application.native.Libusb1Transport(library=fake),
        lease_directory=tmp_path / 'leases', detach_kernel_driver=True, **kwargs)


def test_preview_exact_fixed_frames_and_no_transport(monkeypatch):
    monkeypatch.setattr(tool.application.native, 'Libusb1Transport',
                        lambda **kwargs: pytest.fail('preview loaded a transport'))
    result = tool.configure_network()
    assert result['ok'] and result['status'] == 'preview'
    assert not result['device_access'] and not result['plc_change_possible']
    assert [item['request_hex'] for item in result['write_preview']] == [
        '180001030162000002000100000090003806100000000100',
        '1a0001030262000002000100000030003806200000005805a8c0',
        '180001030362000002000100000090003806100000000200',
    ]


def test_three_independent_acknowledgements_then_exact_readback(tmp_path):
    fake = NetworkUsb()
    result = execute(tmp_path, fake)
    assert result['ok'] and result['network_readback_verified']
    assert result['control_writes_started'] == result['control_writes_acknowledged'] == 3
    assert len(fake.sent) == 5
    assert fake.writes == list(tool._WRITES)
    assert len({request[4:6] for request in fake.sent}) == 5
    assert fake.driver_active == {0: 1, 1: 1}
    assert result['release_rc'] == result['kernel_driver_reattach_rc'] == 0
    assert not result['net2_physical_binding_verified']


@pytest.mark.parametrize('field,replacement', [
    (slice(0, 6), b'\0'*6), (slice(6, 10), bytes.fromhex('5805a8c0')),
    (slice(10, 14), bytes.fromhex('0000ffff')), (slice(18, 20), b'\x01\0'),
])
def test_preflight_mismatch_sends_only_the_read(tmp_path, field, replacement):
    raw = bytearray(RAW_BEFORE);raw[field] = replacement
    fake = NetworkUsb(before=bytes(raw))
    result = execute(tmp_path, fake)
    assert not result['ok'] and not result['plc_change_possible']
    assert len(fake.sent) == 1 and fake.writes == []


@pytest.mark.parametrize('bad_at', [2, 3, 4])
@pytest.mark.parametrize('mutation', ['timeout', 'partial-out', 'sequence', 'selector',
                                    'long-ack', 'error', 'op'])
def test_uncertain_or_error_write_never_sends_following_write_or_rollback(
        tmp_path, bad_at, mutation):
    fake = NetworkUsb(bad_at=bad_at, mutation=mutation)
    result = execute(tmp_path, fake)
    assert not result['ok'] and result['status'] == 'unknown'
    assert result['plc_change_possible'] and len(fake.sent) == bad_at
    assert result['control_writes_started'] == bad_at-1
    assert result['control_writes_acknowledged'] == bad_at-2
    assert not result['rollback_attempted'] and result['automatic_retries'] == 0
    assert fake.driver_active == {0: 1, 1: 1}


def test_fragmented_write_ack_uses_one_out(tmp_path):
    fake = NetworkUsb()
    # Split only writes: the fixed four-chunk bound intentionally rejects a
    # 60-byte read split into >4 artificial USB chunks.
    original = fake._bulk_transfer

    def split_write(handle, endpoint, data, length, transferred, timeout):
        fake.split = endpoint == 0x81 and fake.sent[-1][8] == 2
        return original(handle, endpoint, data, length, transferred, timeout)

    fake._bulk_transfer = split_write
    result = execute(tmp_path, fake)
    assert result['ok'] and len(fake.sent) == 5
    assert all(len(record['read_calls']) == 2 for record in result['requests'][1:4])


def test_ack_success_does_not_substitute_for_final_network_confirmation(tmp_path, monkeypatch):
    monkeypatch.setattr(tool.time, 'sleep', lambda duration: None)
    fake = NetworkUsb(post_stuck=True)
    result = execute(tmp_path, fake)
    assert not result['ok'] and result['status'] == 'unknown'
    assert result['control_writes_acknowledged'] == 3
    assert len(fake.sent) == 4 + tool.POST_READ_LIMIT
    assert not result['network_readback_verified']


def test_restore_failure_preserves_successful_snapshot_and_reports_incomplete_cleanup(tmp_path):
    result = execute(tmp_path, NetworkUsb(reattach_rc=-6))
    assert not result['ok'] and result['status'] == 'unknown'
    assert result['network_readback_verified'] and result['control_writes_acknowledged'] == 3
    assert result['cleanup_errors']


@pytest.mark.parametrize('step,sequence', [('arbitrary-address', 1), ('stage-fixed-ip', True),
                                          ('apply-ip-change', 65536)])
def test_no_arbitrary_writer_or_sequence(step, sequence):
    with pytest.raises(ValueError): tool.build_request(step, sequence)


def test_existing_output_rejected_before_automatic_host_preparation(tmp_path, monkeypatch, capsys):
    from ez521_adapter import usb_automation
    monkeypatch.setattr(usb_automation, 'automatic_native_operation',
                        lambda *args, **kwargs: pytest.fail('prepared host before local path validation'))
    path = tmp_path / 'existing.json';path.write_text('preserved')
    assert tool.main(['--execute', '--output', str(path)]) == 1
    assert path.read_text() == 'preserved'
    assert json.loads(capsys.readouterr().out)['device_access'] is False
