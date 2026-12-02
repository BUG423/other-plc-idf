"""Real TCP loopback evidence for the read-only candidate mailbox observer.

All replies are explicit fixture words, never emulated PLC calculations. These
tests cover bounded transport, decoding and evidence retention; they establish
no real Easy521 identity, mapping, deployment, freshness or execution timing.
"""
from contextlib import contextmanager
from datetime import datetime
import json
import socket
import struct
import threading
import time

import pytest

from plc_idf.bess.mailbox import Mailbox, load_mailbox, output_frame
from plc_idf.bess.modbus import Endpoint, encode_values
from plc_idf.bess.observe import observe

PROFILE = 'easy521_real32_candidate'
MAILBOX = Mailbox(100, 200)


def _receive(connection, count):
    data = bytearray()
    while len(data) < count:
        part = connection.recv(count - len(data))
        if not part:
            raise EOFError
        data.extend(part)
    return bytes(data)


@contextmanager
def loopback(handler):
    """Count all connections/requests, including attempted reconnects.

    Handler receives a request PDU and index. A list is returned as FC03 words,
    None closes the connection, and a dictionary injects truncation/stall/drip
    transport faults. The server performs no local or external device writes.
    """
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(5)
    listener.settimeout(.03)
    stopped = threading.Event()
    state = {'connections': 0, 'requests': [], 'errors': []}

    def worker():
        try:
            while not stopped.is_set():
                try:
                    connection, _ = listener.accept()
                except socket.timeout:
                    continue
                with connection:
                    state['connections'] += 1
                    connection.settimeout(1)
                    try:
                        while not stopped.is_set():
                            try:
                                header = _receive(connection, 7)
                            except EOFError:
                                break
                            transaction, protocol, length, unit = struct.unpack('>HHHB', header)
                            assert protocol == 0 and unit == 1
                            pdu = _receive(connection, length - 1)
                            state['requests'].append(pdu)
                            response = handler(pdu, len(state['requests']))
                            if response is None:
                                break
                            options = response if isinstance(response, dict) else {'words': response}
                            if options.get('stall'):
                                stopped.wait(1)
                                break
                            words = options['words']
                            reply = bytes((3, len(words) * 2)) + struct.pack('>' + 'H' * len(words), *words)
                            packet = struct.pack('>HHHB', transaction, 0, len(reply) + 1, unit) + reply
                            packet = packet[:options.get('cut', len(packet))]
                            if options.get('drip_s'):
                                for byte in packet:
                                    connection.sendall(bytes([byte]))
                                    if stopped.wait(options['drip_s']):
                                        break
                            else:
                                connection.sendall(packet)
                            if options.get('close'):
                                break
                    except (BrokenPipeError, ConnectionResetError, socket.timeout):
                        pass
        except Exception as exc:
            state['errors'].append(exc)
        finally:
            listener.close()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1], state
    finally:
        stopped.set()
        thread.join(2)
        assert not thread.is_alive()
        assert not state['errors']


def words(*, publication=10, consumed=7, pcmd=-.2, qcmd=.1, flags=3, mode=3):
    """Construct the documented big-endian DINT/REAL32 candidate output layout."""
    pair = lambda value: list(struct.unpack('>HH', struct.pack('>i', value)))
    return (pair(publication) + pair(consumed) + [flags]
            + encode_values([pcmd, qcmd], PROFILE) + [mode] + pair(publication))


def endpoint(port, *, timeout_s=1, **kwargs):
    return Endpoint('127.0.0.1', port=port, protocol=PROFILE, timeout_s=timeout_s, **kwargs)


def assert_reads_only(state, count):
    assert state['connections'] == 1
    assert state['requests'] == [struct.pack('>BHH', 3, MAILBOX.output_address, 12)] * count


def test_default_observation_reads_once_with_unknown_binding_and_full_evidence():
    provenance = {'source_sha256': 'source-label', 'build_id': 'build-label',
                  'deployment_id': 'deployment-label', 'target_identity': 'operator-target-label'}
    with loopback(lambda pdu, index: words()) as (port, state):
        result = observe(endpoint(port, provenance=provenance, config_sha256='config-label'), MAILBOX)
    assert_reads_only(state, 1)
    assert result['status'] == 'observed' and result['ok']
    assert result['read']['attempts'] == result['read']['responses'] == 1
    assert result['write'] == {'attempts': 0, 'status': 'not-performed'}
    assert result['connection'] == {'attempts': 1, 'established': True}
    assert result['retries'] == 0 and not result['automatic_reconnect']
    assert result['provenance'] == provenance
    assert result['config_sha256'] == 'config-label'
    assert result['mailbox'] == {'input_address': 100, 'output_address': 200,
                                  'output_words': 12, 'binding_verified_operator_declaration': False}
    assert result['timeout_scope'] == 'whole operation'
    assert len(result['observer_source_sha256']) == 64
    assert result['summary'] == {'accepted': 1, 'rejected': 0, 'read_failed': 0, 'not_sampled': 0}
    observation = result['observations'][0]
    assert observation['words'] == words() and observation['status'] == 'accepted'
    assert observation['output'] == pytest.approx({'publish_sequence': 10, 'consumed_input_sequence': 7,
                                                   'Pcmd': -.2, 'Qcmd': .1, 'mode': 3,
                                                   'ready': True, 'output_valid': True})
    assert observation['publication_progress']['status'] == 'first'
    assert result['cross_sample']['status'] == 'insufficient-samples'
    assert result['assurance']['register_binding'] == 'unknown'
    assert result['assurance']['plc_execution'] == 'unverified'
    assert result['assurance']['current_application'] == 'unknown'
    assert result['assurance']['hard_realtime'] == 'unverified'
    assert result['assurance']['measurement_freshness'] == 'unknown'
    assert 'not authenticated' in result['assurance']['target_identity']
    assert (result['started_monotonic_s'] <= observation['request_monotonic_s']
            <= observation['received_monotonic_s'] <= result['finished_monotonic_s'])
    assert datetime.fromisoformat(observation['requested_at_utc']).tzinfo is not None
    assert datetime.fromisoformat(observation['received_at_utc']).tzinfo is not None
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_preview_validates_without_constructing_socket(monkeypatch):
    monkeypatch.setattr(socket, 'socket', lambda *args, **kwargs: pytest.fail('preview opened a socket'))
    result = observe(endpoint(1502), MAILBOX, samples=50, interval_s=.5, preview=True)
    assert result['ok'] and result['status'] == 'preview'
    assert result['read']['attempts'] == result['write']['attempts'] == 0
    assert result['connection']['attempts'] == 0
    assert result['observations'] == result['packets'] == []
    assert result['summary']['not_sampled'] == 50
    assert all(value is None for value in result['provenance'].values())


@pytest.mark.parametrize('parameter,value', [
    ('samples', True), ('samples', False), ('samples', 0), ('samples', 51),
    ('samples', 1.), ('samples', float('nan')), ('samples', '2'),
    ('interval_s', True), ('interval_s', False), ('interval_s', -.01),
    ('interval_s', .5001), ('interval_s', float('nan')), ('interval_s', float('inf')),
    ('interval_s', -float('inf')), ('interval_s', '.1'),
    ('preview', 1), ('preview', None),
])
def test_bad_arguments_fail_before_network_and_remain_json_compatible(monkeypatch, parameter, value):
    monkeypatch.setattr(socket, 'socket', lambda *args, **kwargs: pytest.fail('bad arguments opened a socket'))
    result = observe(endpoint(1502), MAILBOX, **{parameter: value})
    assert result['status'] == 'failed' and not result['ok']
    assert result['stage'] == 'arguments' and result['error']['type'] == 'ValueError'
    assert result['read']['attempts'] == result['write']['attempts'] == 0
    assert result['connection']['attempts'] == 0
    json.dumps(result, allow_nan=False)


def test_wrong_wire_profile_fails_before_connect_even_in_preview(monkeypatch):
    monkeypatch.setattr(socket, 'socket', lambda *args, **kwargs: pytest.fail('wrong profile opened a socket'))
    for preview in (False, True):
        result = observe(Endpoint('127.0.0.1'), MAILBOX, preview=preview)
        assert result['status'] == 'failed' and result['stage'] == 'arguments'
        assert 'profile' in result['error']['message']


@pytest.mark.parametrize('document', [
    '', 'bess = 1\n', 'bess = []\n',
    '[bess]\n', '[bess]\nmailbox = 1\n', '[bess]\nmailbox = []\n',
    '[bess.mailbox]\n', '[bess.mailbox]\ninput_address = 100\n',
    '[bess.mailbox]\noutput_address = 200\n',
])
def test_mailbox_table_and_missing_address_errors_are_value_errors(tmp_path, monkeypatch, document):
    monkeypatch.setattr(socket, 'socket', lambda *args, **kwargs: pytest.fail('invalid config opened a socket'))
    config = tmp_path / 'invalid.toml'
    config.write_text(document, encoding='utf-8')
    with pytest.raises(ValueError, match='mailbox'):
        load_mailbox(config)


def test_finite_multisample_plan_uses_one_connection_and_records_counter_transitions():
    publications = [10, 10, 12, 4]
    consumed = [7, 7, 9, 2]
    with loopback(lambda pdu, index: words(publication=publications[index - 1],
                                         consumed=consumed[index - 1])) as (port, state):
        result = observe(endpoint(port), MAILBOX, samples=4, interval_s=0)
    assert_reads_only(state, 4)
    assert result['status'] == 'observed' and result['ok']
    assert [entry['publication_progress']['status'] for entry in result['observations']] == [
        'first', 'unchanged', 'advanced', 'regressed']
    assert [entry['consumed_sequence_progress']['status'] for entry in result['observations']] == [
        'first', 'unchanged', 'advanced', 'regressed']
    assert result['publication_summary']['regressed'] == 1
    assert result['consumed_sequence_summary']['regressed'] == 1
    assert result['cross_sample']['status'] == 'anomalies-observed'
    assert result['observations'][-1]['anomalies'] == [
        'publication_regressed_without_candidate_boundary', 'consumed_sequence_regressed']
    assert not result['observations'][-1]['publication_progress']['matches_candidate_wrap_boundary']
    assert 'format-valid' in result['ok_scope']


def test_matching_candidate_wrap_boundary_is_evidence_without_inferred_restart_or_wrap():
    with loopback(lambda pdu, index: words(publication=2147483646 if index == 1 else 1)) as (port, state):
        result = observe(endpoint(port), MAILBOX, samples=2, interval_s=0)
    assert_reads_only(state, 2)
    progress = result['observations'][1]['publication_progress']
    assert progress['status'] == 'regressed' and progress['matches_candidate_wrap_boundary']
    assert result['publication_summary']['candidate_wrap_boundary_matches'] == 1
    assert result['assurance']['publication_counter_wrap'].startswith('not assumed')
    assert result['assurance']['current_application'] == 'unknown'


def test_changed_payload_with_same_publication_is_an_explicit_cross_sample_anomaly():
    with loopback(lambda pdu, index: words(pcmd=-.2 if index == 1 else -.3)) as (port, state):
        result = observe(endpoint(port), MAILBOX, samples=2, interval_s=0)
    assert_reads_only(state, 2)
    second = result['observations'][1]
    assert second['status'] == 'accepted'
    assert second['publication_progress']['status'] == 'unchanged'
    assert second['publication_progress']['payload_changed']
    assert second['anomalies'] == ['payload_changed_without_publication']
    assert result['cross_sample']['anomaly_samples'] == 1
    assert result['cross_sample']['anomalies']['payload_changed_without_publication'] == 1


def test_torn_and_illegal_samples_are_retained_without_retry_or_old_output():
    torn = words(publication=11)
    torn[-1] = 12
    negative = words(publication=12, consumed=-1)
    responses = [words(publication=10), torn, negative, words(publication=15)]
    with loopback(lambda pdu, index: responses[index - 1]) as (port, state):
        result = observe(endpoint(port), MAILBOX, samples=4, interval_s=0)
    assert_reads_only(state, 4)
    assert not result['ok'] and result['status'] == 'partial'
    assert result['summary'] == {'accepted': 2, 'rejected': 2, 'read_failed': 0, 'not_sampled': 0}
    assert [entry['status'] for entry in result['observations']] == ['accepted', 'rejected', 'rejected', 'accepted']
    for index in (1, 2):
        rejected = result['observations'][index]
        assert rejected['words'] == responses[index]
        assert rejected['rejected'] and 'output' not in rejected
        assert rejected['publication_progress']['status'] == 'unknown'
    assert result['observations'][3]['publication_progress']['previous_accepted_sample'] == 1
    assert result['observations'][3]['publication_progress']['delta'] == 5


@pytest.mark.parametrize('invalid', [
    words(publication=0), words(publication=-1), words(consumed=-1),
    words(flags=4), words(mode=4), words(pcmd=1.), words(qcmd=-.1),
    words()[:5] + [0x7fc0, 0] + words()[7:],
])
def test_all_invalid_frames_report_rejected_and_complete_requested_sampling(invalid):
    with loopback(lambda pdu, index: invalid) as (port, state):
        result = observe(endpoint(port), MAILBOX, samples=2, interval_s=0)
    assert_reads_only(state, 2)
    assert result['status'] == 'rejected' and not result['ok']
    assert result['summary'] == {'accepted': 0, 'rejected': 2, 'read_failed': 0, 'not_sampled': 0}
    assert all(entry['status'] == 'rejected' for entry in result['observations'])


def test_startup_consumed_zero_is_accepted_independently_of_output_ready_flags():
    with loopback(lambda pdu, index: words(consumed=0, flags=0, pcmd=0., qcmd=0., mode=0)) as (port, state):
        result = observe(endpoint(port), MAILBOX)
    assert_reads_only(state, 1)
    assert result['ok'] and result['observations'][0]['output']['consumed_input_sequence'] == 0
    assert not result['observations'][0]['output']['ready']


@pytest.mark.parametrize('expected', [True, False, 0, -1, 1., '7', 2147483648, float('nan')])
def test_optional_expected_sequence_rejects_nonpositive_or_nonstrict_dint(expected):
    with pytest.raises(ValueError, match='expected sequence'):
        output_frame(words(), sequence=expected)


def test_optional_expected_sequence_keeps_exercise_matching_behavior():
    assert output_frame(words(), sequence=7)['consumed_input_sequence'] == 7
    with pytest.raises(ValueError, match='another input sequence'):
        output_frame(words(), sequence=8)
    with pytest.raises(ValueError, match='nonnegative'):
        output_frame(words(consumed=-1))


@pytest.mark.parametrize('fault', ['disconnect', 'partial', 'stall', 'short-frame'])
@pytest.mark.parametrize('accepted_first', [False, True])
def test_transport_failure_stops_without_reconnect_retry_or_extra_packet(fault, accepted_first):
    def handle(pdu, index):
        if accepted_first and index == 1:
            return words()
        if fault == 'disconnect':
            return None
        if fault == 'partial':
            return {'words': words(), 'cut': 11, 'close': True}
        if fault == 'stall':
            return {'stall': True}
        return words()[:-1]

    with loopback(handle) as (port, state):
        result = observe(endpoint(port, timeout_s=.15), MAILBOX, samples=4, interval_s=0)
    attempted = 2 if accepted_first else 1
    assert_reads_only(state, attempted)
    assert result['status'] == ('partial' if accepted_first else 'failed')
    assert not result['ok'] and result['write']['attempts'] == 0
    assert result['read']['attempts'] == attempted
    assert result['summary'] == {'accepted': int(accepted_first), 'rejected': 0,
                                  'read_failed': 1, 'not_sampled': 4 - attempted}
    assert result['observations'][-1]['status'] == 'read-failed'
    assert 'output' not in result['observations'][-1]
    assert result['observations'][-1]['error'] == result['error']
    assert result['connection']['attempts'] == 1


def test_drip_response_obeys_whole_operation_deadline():
    with loopback(lambda pdu, index: {'words': words(), 'drip_s': .03}) as (port, state):
        start = time.monotonic()
        result = observe(endpoint(port, timeout_s=.12), MAILBOX, samples=3, interval_s=0)
        elapsed = time.monotonic() - start
    assert_reads_only(state, 1)
    assert result['status'] == 'failed' and not result['ok']
    assert result['error']['type'] == 'TimeoutError'
    assert elapsed < .35 and result['summary']['not_sampled'] == 2


def test_inter_sample_delay_shares_deadline_and_does_not_start_another_request():
    with loopback(lambda pdu, index: words()) as (port, state):
        start = time.monotonic()
        result = observe(endpoint(port, timeout_s=.12), MAILBOX, samples=3, interval_s=.5)
        elapsed = time.monotonic() - start
    assert_reads_only(state, 1)
    assert result['status'] == 'partial' and not result['ok']
    assert result['stage'] == 'interval' and 'deadline' in result['error']['message']
    assert result['summary'] == {'accepted': 1, 'rejected': 0, 'read_failed': 0, 'not_sampled': 2}
    assert elapsed < .35


def test_multiple_read_responses_share_one_deadline():
    with loopback(lambda pdu, index: {'words': words(publication=index), 'drip_s': .001}) as (port, state):
        start = time.monotonic()
        result = observe(endpoint(port, timeout_s=.18), MAILBOX, samples=10, interval_s=.035)
        elapsed = time.monotonic() - start
    assert state['connections'] == 1
    assert all(pdu == struct.pack('>BHH', 3, MAILBOX.output_address, 12) for pdu in state['requests'])
    assert 1 < len(state['requests']) < 10
    assert result['status'] == 'partial' and not result['ok']
    assert result['summary']['accepted'] > 0 and result['summary']['not_sampled'] > 0
    assert elapsed < .4


def test_full_upper_sample_bound_is_finite_and_sends_exactly_fifty_reads():
    with loopback(lambda pdu, index: words(publication=index)) as (port, state):
        result = observe(endpoint(port, timeout_s=2), MAILBOX, samples=50, interval_s=0)
    assert_reads_only(state, 50)
    assert result['ok'] and result['summary']['accepted'] == 50
    assert result['publication_summary']['advanced'] == 49
