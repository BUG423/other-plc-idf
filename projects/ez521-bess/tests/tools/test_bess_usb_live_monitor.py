"""Serial USB observation/evidence contracts using injected readers, never PLC."""
import hashlib
import csv
import json
from pathlib import Path
import struct

import pytest

from tools import bess_usb_live_monitor as tool


class Clock:
    value = 0.
    def now(self):
        return self.value
    def sleep(self, seconds):
        self.value += seconds


def diag_words():
    values = [0]*32
    values[1] = values[31] = 9
    values[2] = 1
    values[3] = 5
    values[23] = 1
    return values


def output_words():
    return list(struct.unpack('>12H', struct.pack('>iiHffHi', 9, 2, 3, .16, .3, 1, 9)))


def context_words(generation=10, flags=7):
    """Independent wire fixture for MAIN legacy schema2 at D1060(+60WORD)."""
    words = [0]*172
    context = [0]*40
    def u32(index, value):
        context[index:index+2] = [(value >> 16) & 65535, value & 65535]
    def real(index, value):
        context[index:index+2] = struct.unpack('>2H', struct.pack('>f', value))
    u32(0, 33);u32(38, 33)
    context[2] = 2;context[3] = flags
    u32(4, generation);u32(6, 8);u32(8, 12)
    for index, value in zip(range(10, 24, 2), [.94, 1.2, .2, 1.1, .6, .1, .4]):
        real(index, value)
    real(24, .16);real(26, .3);real(28, .14);real(30, .29)
    context[32:36] = [1, 2, 1, 0]
    u32(36, 9)
    words[60:100] = context
    return words


def fixture(tmp_path, *, fail=None, torn=None, advance=0, stop_after=None):
    clock = Clock()
    calls = []
    manifest = tmp_path/'manifest.json'
    manifest.write_text('{"selected":"deployed strategy"}')
    output = tmp_path/'monitor'
    def reader(**kwargs):
        profile = kwargs['profile']
        assert kwargs['execute'] is True
        assert kwargs['transport'] == 'linux-native'
        assert kwargs['linux_device'] == '001:004'
        assert kwargs['detach_kernel_driver'] is True
        calls.append(profile)
        clock.value += advance
        report = {'ok': profile != fail, 'read_profile': profile,
            'schema': 'plcidf.usb-runtime-observation.v1' if profile == 'gcm-state' else 'plcidf.usb-memory-observation.v1',
            'target': {'linux_device': '001:004', 'vidpid': '0471:a531'},
            'request_hex': '120001', 'transport_record': {'request_hex': '120001',
                'response_hex': 'aabbcc', 'request_outcome': 'unknown' if profile == fail else 'correlated'}}
        if profile == 'gcm-state':
            report['raw_value'] = 1
        else:
            values = (output_words() if profile == 'bess-output-mailbox' else
                [0]*172 if profile == 'bess-client-io' else diag_words())
            if profile == torn:
                values[-1] += 1
            report['value_candidate'] = {'words': values}
        if stop_after == len(calls):
            (output/'STOP').touch()
        return report
    options = dict(execute=True, linux_device='001:004', manifest=manifest,
        output_dir=output, duration_s=1.1, interval_ms=500, runtime_reader=reader,
        memory_reader=reader, monotonic=clock.now, sleep=clock.sleep)
    return options, calls, clock


def test_serial_cycles_preserve_raw_and_decoded_live_state(tmp_path):
    options, calls, clock = fixture(tmp_path)
    result = tool.monitor(**options)
    assert result['ok'] and result['status'] == 'completed'
    assert calls == ['gcm-state', 'bess-output-mailbox', 'bess-client-diagnostics', 'bess-client-io']*3
    assert result['completed_samples'] == 3 and result['raw_reads'] == 12
    assert result['latest']['output']['Qcmd'] == pytest.approx(.3)
    assert result['latest']['diagnostics']['engine']['state']['name'] == 'RX_READ'
    output = options['output_dir']
    raw = [json.loads(line) for line in (output/'raw.jsonl').read_text().splitlines()]
    assert len(raw) == 12 and raw[0]['report']['transport_record']['response_hex'] == 'aabbcc'
    assert len((output/'samples.jsonl').read_text().splitlines()) == 3
    assert json.loads((output/'live.json').read_text()) == result
    assert json.loads((output/'latest.json').read_text()) == result
    assert json.loads((output/'summary.json').read_text()) == result
    assert result['manifest_sha256'] == hashlib.sha256(options['manifest'].read_bytes()).hexdigest()
    assert (output/'target.json').is_file()
    assert not result['network_access'] and result['business_writes'] == result['cpu_commands'] == 0
    with (output/'data.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 3 and rows[0]['timestamp_shanghai'].endswith('+08:00')
    assert rows[0]['timestamp_utc'].endswith('+00:00')
    assert rows[0]['input_status'] == 'unavailable' and rows[0]['Vpu'] == ''
    assert rows[0]['input_fresh'] == 'False'
    assert float(rows[0]['calculated_Pcmd']) == pytest.approx(.16)
    assert rows[0]['last_ack_Pcmd'] == ''


@pytest.mark.parametrize('failed,count', [('gcm-state', 1), ('bess-output-mailbox', 2), ('bess-client-diagnostics', 3), ('bess-client-io', 4)])
def test_first_transport_failure_stops_without_retry_and_preserves_complete_raw(tmp_path, failed, count):
    options, calls, clock = fixture(tmp_path, fail=failed)
    result = tool.monitor(**options)
    assert not result['ok'] and result['status'] == 'error'
    assert len(calls) == count and result['raw_reads'] == count
    assert result['completed_samples'] == 0 and result['cleanup_cpu_command_issued'] is False
    raw = [json.loads(line) for line in (options['output_dir']/'raw.jsonl').read_text().splitlines()]
    assert raw[-1]['report']['ok'] is False
    assert raw[-1]['report']['transport_record']['response_hex'] == 'aabbcc'


@pytest.mark.parametrize('profile', ['bess-output-mailbox', 'bess-client-diagnostics'])
def test_torn_publication_stops_after_saving_raw_without_guessing_values(tmp_path, profile):
    options, calls, clock = fixture(tmp_path, torn=profile)
    result = tool.monitor(**options)
    assert result['status'] == 'error' and result['completed_samples'] == 0
    assert len(calls) == (2 if profile == 'bess-output-mailbox' else 3)


def test_stop_file_between_reads_does_not_start_next_usb_request(tmp_path):
    options, calls, clock = fixture(tmp_path, stop_after=1)
    result = tool.monitor(**options)
    assert result['status'] == 'stopped' and calls == ['gcm-state']
    assert result['completed_samples'] == 0 and result['raw_reads'] == 1


def test_deadline_during_cycle_preserves_partial_and_starts_no_next_read(tmp_path):
    options, calls, clock = fixture(tmp_path, advance=.6)
    result = tool.monitor(**options)
    assert result['status'] == 'completed' and result['deadline_exceeded']
    assert calls == ['gcm-state', 'bess-output-mailbox']
    assert result['raw_reads'] == 2 and result['completed_samples'] == 0


def test_reader_exception_is_preserved_and_not_retried(tmp_path):
    options, calls, clock = fixture(tmp_path)
    def broken(**options):
        calls.append('thrown')
        raise OSError('device left during bounded read')
    options['runtime_reader'] = broken
    result = tool.monitor(**options)
    assert result['status'] == 'error' and calls == ['thrown']
    raw = json.loads((options['output_dir']/'raw.jsonl').read_text())
    assert raw['report']['request_outcome'] == 'unknown'
    assert 'device left' in raw['report']['error']


def test_output_collision_and_invalid_manifest_fail_before_usb(tmp_path):
    options, calls, clock = fixture(tmp_path)
    options['output_dir'].mkdir()
    with pytest.raises(ValueError, match='must be new'):
        tool.monitor(**options)
    assert not calls
    options['output_dir'].rmdir()
    options['manifest'].write_text('[]')
    with pytest.raises(ValueError, match='JSON object'):
        tool.monitor(**options)
    assert not calls and not options['output_dir'].exists()


@pytest.mark.parametrize('changes', [{'duration_s': 3601}, {'interval_ms': 100},
    {'interval_ms': 5001}, {'timeout_ms': 0}, {'linux_device': 'auto'}])
def test_bounds_rejected_without_device_or_output(tmp_path, changes):
    options, calls, clock = fixture(tmp_path)
    options.update(changes)
    with pytest.raises(ValueError):
        tool.monitor(**options)
    assert not calls and not options['output_dir'].exists()


def test_preview_does_not_read_manifest_or_device_or_create_output(tmp_path):
    def forbidden(**kwargs):
        raise AssertionError('preview must not call a reader')
    result = tool.monitor(execute=False, linux_device='001:004',
        manifest=tmp_path/'missing.json', output_dir=tmp_path/'uncreated',
        csv_path=tmp_path/'uncreated.csv', runtime_reader=forbidden, memory_reader=forbidden)
    assert result['status'] == 'preview' and result['ok']
    assert not (tmp_path/'uncreated').exists()
    assert not (tmp_path/'uncreated.csv').exists()


def test_csv_append_requires_exact_header_and_preserves_history(tmp_path):
    options, calls, clock = fixture(tmp_path)
    destination = tmp_path/'shared.csv'
    tool.initialize_csv(destination)
    original = destination.read_bytes()
    options['csv_path'] = destination
    result = tool.monitor(**options)
    assert result['ok']
    assert destination.read_bytes().startswith(original)
    with destination.open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 3 and all(row['monitor_run_id'] == result['monitor_run_id'] for row in rows)
    assert not (options['output_dir']/'data.csv').exists()


def test_invalid_csv_header_fails_before_creating_session_or_usb(tmp_path):
    options, calls, clock = fixture(tmp_path)
    destination = tmp_path/'bad.csv'
    destination.write_text('wrong,header\noriginal,data\n')
    options['csv_path'] = destination
    with pytest.raises(ValueError, match='header differs'):
        tool.monitor(**options)
    assert not calls and not options['output_dir'].exists()
    assert destination.read_text() == 'wrong,header\noriginal,data\n'


def test_schema2_actual_inputs_calculated_and_last_ack_are_distinct():
    context = tool.decode_legacy_context(context_words())
    assert context['input_generation'] == 10 and context['completed_cycles'] == 8
    assert context['feedback_estimated'] and context['input_valid']
    assert context['used_values'] == pytest.approx([.94, 1.2, .2, 1.1, .6, .1, .4])
    assert context['calculated_p'] == pytest.approx(.16)
    assert context['last_ack_p'] == pytest.approx(.14)
    assert context['p_outcome'] == 'ACKNOWLEDGED'
    assert context['q_outcome'] == 'IN_FLIGHT' and context['submissions'] == 9


@pytest.mark.parametrize('change', ['guard', 'unknown_flags', 'unknown_outcome', 'nan'])
def test_schema2_torn_or_malformed_data_is_never_accepted(change):
    words = context_words()
    if change == 'guard':
        words[99] += 1
    elif change == 'unknown_flags':
        words[63] = 8
    elif change == 'unknown_outcome':
        words[93] = 5
    else:
        words[70:72] = [0x7fc0, 0]
    with pytest.raises(ValueError):
        tool.decode_legacy_context(words)


def test_new_generation_only_marks_new_input_and_context_outcomes_are_separate(tmp_path):
    options, calls, clock = fixture(tmp_path)
    base_reader = options['memory_reader']
    generations = iter([10, 10, 11])
    def reader(**kwargs):
        raw = base_reader(**kwargs)
        if kwargs['profile'] == 'bess-client-io':
            raw['value_candidate']['words'] = context_words(next(generations))
        return raw
    options['memory_reader'] = reader
    result = tool.monitor(**options)
    assert result['ok']
    with (options['output_dir']/'data.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert [row['new_input_sample'] for row in rows] == ['True', 'False', 'True']
    assert [row['input_fresh'] for row in rows] == ['True', 'False', 'True']
    assert rows[0]['p_outcome'] == 'ACKNOWLEDGED' and rows[0]['q_outcome'] == 'IN_FLIGHT'
    assert float(rows[0]['calculated_Pcmd']) == pytest.approx(.16)
    assert float(rows[0]['last_ack_Pcmd']) == pytest.approx(.14)
    assert result['latest']['input_fresh'] is False  # monitor has now exited


def test_fault_never_promotes_retained_input_to_fresh_measurement(tmp_path):
    options, calls, clock = fixture(tmp_path)
    base_reader = options['memory_reader']
    def reader(**kwargs):
        raw = base_reader(**kwargs)
        if kwargs['profile'] == 'bess-client-io':
            raw['value_candidate']['words'] = context_words()
        elif kwargs['profile'] == 'bess-client-diagnostics':
            raw['value_candidate']['words'][3:5] = [13, 3]
        return raw
    options['memory_reader'] = reader
    result = tool.monitor(**options)
    assert result['ok']  # valid observation of fault, no device operation/recovery
    with (options['output_dir']/'data.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert all(row['input_fresh'] == 'False' and row['new_input_sample'] == 'False' for row in rows)
    assert all(row['Vpu'] for row in rows)  # retained, explicitly stale values
    assert all(row['engine_state'] == 'FAULT_LOCKED' for row in rows)
