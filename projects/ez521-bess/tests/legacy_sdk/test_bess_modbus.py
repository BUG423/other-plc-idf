"""Real localhost TCP protocol tests; fixtures never emulate PLC calculation.

Fixture outputs are explicit byte-level test data. Passing these tests proves
framing, transport safety and evidence handling, not Easy521 commissioning.
"""
from contextlib import contextmanager
import json
import socket
import struct
import threading
import time

import pytest

from plc_idf.bess.modbus import (Endpoint, decode_values, encode_values, load_endpoint,
                                  main, perform)
from plc_idf.bess.mailbox import (Mailbox, exercise, input_frame, load_mailbox,
                                  output_frame)

PROFILES = ('simulator_binary64', 'easy521_real32_candidate')
NORMAL = [1., .5, .2, .5, .6, 0., 0.]
REVERSE = [1., -1.2, .2, 1.1, .6, 0., 0.]


def _receive(conn, count):
    result = b''
    while len(result) < count:
        part = conn.recv(count - len(result))
        if not part:
            raise EOFError
        result += part
    return result


@contextmanager
def server(handler):
    """One real localhost connection; handler returns response PDU or None."""
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(2)
    listener.settimeout(1)
    state = {'requests': [], 'connections': 0, 'errors': []}

    def worker():
        try:
            with listener.accept()[0] as conn:
                state['connections'] += 1
                conn.settimeout(1)
                while True:
                    try:
                        header = _receive(conn, 7)
                    except EOFError:
                        break
                    transaction, protocol, length, unit = struct.unpack('>HHHB', header)
                    pdu = _receive(conn, length - 1)
                    state['requests'].append(pdu)
                    response = handler(pdu, len(state['requests']))
                    if response is None:
                        break
                    if isinstance(response, dict):
                        packet = response['packet'](header, pdu)
                        if response.get('drip'):
                            for part in packet:
                                conn.sendall(bytes([part]))
                                time.sleep(response['drip'])
                            continue
                    else:
                        packet = struct.pack('>HHHB', transaction, 0, len(response) + 1, unit) + response
                    conn.sendall(packet)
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
        thread.join(2)
        assert not thread.is_alive()
        assert not state['errors']


def read_reply(words):
    return bytes((3, 2 * len(words))) + struct.pack('>' + 'H' * len(words), *words)


def output_words(sequence=7, publication=10, pcmd=-.16855233, qcmd=0., mode=3, flags=3):
    pair = lambda n: list(struct.unpack('>HH', struct.pack('>i', n)))
    return (pair(publication) + pair(sequence) + [flags]
            + encode_values([pcmd, qcmd], PROFILES[1]) + [mode] + pair(publication))


@pytest.mark.parametrize('profile', PROFILES)
@pytest.mark.parametrize('values', [NORMAL, REVERSE, [.94, .5, .2, .5, .1, 0., .4],
                                   [1., -1.2, .2, 1.1, .9, 0., 0.]])
def test_read_only_capture_reverse_low_voltage_soc(profile, values):
    words = encode_values(values, profile)
    with server(lambda pdu, call: read_reply(words)) as (port, state):
        result = perform('read', Endpoint('127.0.0.1', port=port, protocol=profile))
    assert result['ok'] and result['status'] == 'sample'
    assert result['measurements']['Pline'] == pytest.approx(values[1], abs=1e-6)
    assert [p[0] for p in state['requests']] == [3]
    assert result['write']['attempts'] == 0
    assert result['provenance']['target_identity'] is None
    assert result['assurance']['plc_execution'] == 'unverified'


def test_preview_opens_no_socket(monkeypatch):
    monkeypatch.setattr(socket, 'socket', lambda *a, **kw: pytest.fail('preview accessed network'))
    result = perform('write', Endpoint('192.0.2.1'), pcmd=-.2, qcmd=0.)
    assert result['status'] == 'preview' and result['ok']
    assert result['write']['address'] == 28
    assert result['connection']['attempts'] == 0


def test_real32_candidate_write_refuses_unbound_mapping(monkeypatch):
    monkeypatch.setattr(socket, 'socket', lambda *a, **kw: pytest.fail('unbound map accessed network'))
    result = perform('write', Endpoint('192.0.2.1', protocol=PROFILES[1]),
                     pcmd=.1, qcmd=0., execute=True)
    assert result['status'] == 'failed' and result['stage'] == 'arguments'
    assert result['write']['attempts'] == 0


def test_combined_commands_readback_and_observed_feedback():
    memory = {}

    def handle(pdu, call):
        function, address, count = struct.unpack('>BHH', pdu[:5])
        if function == 16:
            assert address == 28 and count == 8
            assert pdu[5] == 16
            memory['words'] = list(struct.unpack('>8H', pdu[6:]))
            return pdu[:5]
        assert function == 3
        return read_reply(memory['words'] if address == 28 else encode_values(REVERSE, PROFILES[0]))

    with server(handle) as (port, state):
        result = perform('write', Endpoint('127.0.0.1', port=port), pcmd=-.2,
                         qcmd=0., execute=True, capture_feedback=True)
    assert result['ok'] and result['status'] == 'readback'
    assert [p[0] for p in state['requests']] == [16, 3, 3]
    assert state['connections'] == 1 and result['write']['attempts'] == 1
    assert result['readback']['commands']['Pcmd'] == -.2
    assert result['feedback']['measurements']['Pline'] == -1.2
    assert result['feedback']['causal_response'] == 'unverified'


@pytest.mark.parametrize('drop_after_ack', [False, True])
def test_write_or_readback_disconnect_remains_unknown_without_replay(drop_after_ack):
    def handle(pdu, call):
        return pdu[:5] if drop_after_ack and call == 1 else None

    with server(handle) as (port, state):
        result = perform('write', Endpoint('127.0.0.1', port=port, timeout_s=.3),
                         pcmd=.1, qcmd=0., execute=True)
    assert result['status'] == 'unknown' and not result['ok']
    assert result['write']['attempts'] == 1
    assert [p[0] for p in state['requests']] == ([16, 3] if drop_after_ack else [16])
    assert result['connection']['attempts'] == 1


def test_readback_mismatch_is_unknown():
    with server(lambda pdu, call: pdu[:5] if call == 1 else read_reply([0] * 8)) as (port, state):
        result = perform('write', Endpoint('127.0.0.1', port=port), pcmd=.1, qcmd=0., execute=True)
    assert result['status'] == 'unknown'
    assert result['readback']['status'] == 'different'
    assert [p[0] for p in state['requests']] == [16, 3]


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf')])
def test_nonfinite_payload_is_rejected_before_policy(value):
    raw = struct.pack('>7d', value, *NORMAL[1:])
    words = list(struct.unpack('>28H', raw))
    with server(lambda pdu, call: read_reply(words)) as (port, state):
        result = perform('read', Endpoint('127.0.0.1', port=port))
    assert result['status'] == 'failed' and 'nonfinite' in result['error']['message']
    assert len(state['requests']) == 1


def test_short_register_frame_is_rejected():
    with server(lambda pdu, call: read_reply([0] * 27)) as (port, state):
        result = perform('read', Endpoint('127.0.0.1', port=port))
    assert result['status'] == 'failed' and 'byte count' in result['error']['message']
    assert len(state['requests']) == 1


def test_wrong_mbap_transaction_is_rejected():
    def malformed(header, pdu):
        return struct.pack('>HHHB', 99, 0, 59, 1) + read_reply(encode_values(NORMAL, PROFILES[0]))
    with server(lambda pdu, call: {'packet': malformed}) as (port, state):
        result = perform('read', Endpoint('127.0.0.1', port=port))
    assert result['status'] == 'failed' and 'transaction' in result['error']['message']


def test_drip_response_cannot_extend_total_timeout():
    def packet(header, pdu):
        return struct.pack('>HHHB', 1, 0, 59, 1) + read_reply(encode_values(NORMAL, PROFILES[0]))
    with server(lambda pdu, call: {'packet': packet, 'drip': .03}) as (port, state):
        start = time.monotonic()
        result = perform('read', Endpoint('127.0.0.1', port=port, timeout_s=.12))
        elapsed = time.monotonic() - start
    assert not result['ok'] and elapsed < .4
    assert state['connections'] == 1


@pytest.mark.parametrize('profile,expected', [(PROFILES[0], [0x3ff0, 0, 0, 0]),
                                             (PROFILES[1], [0x3f80, 0])])
def test_known_float_word_order(profile, expected):
    assert encode_values([1.], profile) == expected
    assert decode_values(expected, profile, 1) == [1.]


@pytest.mark.parametrize('host', ['', 'example.com', '::1%eth0'])
def test_endpoint_never_resolves_an_unknown_host(host):
    with pytest.raises(ValueError):
        Endpoint(host)


def test_config_and_cli_preserve_provenance_and_save_preview(tmp_path, capsys):
    config = tmp_path / 'endpoint.toml'
    config.write_text('[bess]\nhost="127.0.0.1"\nport=1502\n'
                      '[bess.provenance]\nsource_sha256="test-source"\n')
    endpoint = load_endpoint(config)
    assert endpoint.config_sha256 and endpoint.provenance['source_sha256'] == 'test-source'
    output = tmp_path / 'evidence.json'
    assert main(['write', '--endpoint-config', str(config), '--pcmd=-0.2', '--qcmd=0',
                 '--output', str(output)]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record == json.loads(output.read_text())
    assert record['status'] == 'preview' and record['provenance']['build_id'] is None


def test_mailbox_encode_sequence_flags_and_range():
    frame = input_frame(REVERSE, sequence=7, enable=True, reset=True)
    assert len(frame) == 19 and frame[:3] == [0, 7, 7] and frame[-2:] == [0, 7]
    assert decode_values(frame[3:17], PROFILES[1], 7) == pytest.approx(REVERSE)
    for bad in (0, -1, 2147483648):
        with pytest.raises(ValueError):
            input_frame(REVERSE, sequence=bad)
    with pytest.raises(ValueError):
        input_frame([float('nan')] + NORMAL[1:], sequence=1)


def test_mailbox_preview_and_unbound_execution_have_no_network(monkeypatch):
    monkeypatch.setattr(socket, 'socket', lambda *a, **kw: pytest.fail('unbound mailbox accessed network'))
    endpoint = Endpoint('192.0.2.1', protocol=PROFILES[1])
    preview = exercise(endpoint, Mailbox(100, 200), REVERSE, sequence=7, enable=True)
    rejected = exercise(endpoint, Mailbox(100, 200), REVERSE, sequence=7, execute=True)
    assert preview['status'] == 'preview' and preview['ok']
    assert rejected['status'] == 'failed' and rejected['write']['attempts'] == 0


def test_mailbox_real_tcp_synthetic_inputs_and_fixture_feedback():
    def handle(pdu, call):
        function, address, count = struct.unpack('>BHH', pdu[:5])
        if call == 1:
            assert function == 16 and address == 100 and count == 19
            words = list(struct.unpack('>19H', pdu[6:]))
            assert words == input_frame(REVERSE, sequence=7, enable=True)
            return pdu[:5]
        assert function == 3 and address == 200 and count == 12
        # These fixed outputs test transport only. No PLC algorithm is run.
        return read_reply(output_words(sequence=6 if call == 2 else 7))

    with server(handle) as (port, state):
        result = exercise(Endpoint('127.0.0.1', port=port, protocol=PROFILES[1]),
                          Mailbox(100, 200, binding_verified=True), REVERSE,
                          sequence=7, enable=True, execute=True)
    assert result['ok'] and result['output']['mode'] == 3
    assert result['output']['Pcmd'] == pytest.approx(-.16855233)
    assert [p[0] for p in state['requests']] == [16, 3, 3]
    assert result['assurance']['plc_execution'] == 'unverified'
    assert result['write']['attempts'] == 1


def test_mailbox_stale_output_stops_polling_without_rewriting():
    with server(lambda pdu, call: pdu[:5] if call == 1 else read_reply(output_words(sequence=6))) as (port, state):
        result = exercise(Endpoint('127.0.0.1', port=port, protocol=PROFILES[1]),
                          Mailbox(100, 200, binding_verified=True), NORMAL, sequence=7,
                          execute=True, max_polls=3, poll_interval_s=0)
    assert result['status'] == 'unknown' and not result['ok']
    assert [p[0] for p in state['requests']] == [16, 3, 3, 3]


def test_mailbox_torn_publication_and_invalid_output_rejected():
    words = output_words()
    words[-1] = 11
    with pytest.raises(ValueError, match='incomplete'):
        output_frame(words, sequence=7)
    words = output_words(mode=9)
    with pytest.raises(ValueError, match='mode'):
        output_frame(words, sequence=7)
    words = output_words(pcmd=1.)
    with pytest.raises(ValueError, match='limits'):
        output_frame(words, sequence=7)


def test_mailbox_rejects_overlapping_or_missing_bindings(tmp_path):
    with pytest.raises(ValueError, match='overlap'):
        Mailbox(100, 110)
    path = tmp_path / 'bad.toml'
    path.write_text('[bess]\nhost="127.0.0.1"\n')
    with pytest.raises(ValueError, match='mailbox'):
        load_mailbox(path)


def test_mailbox_waits_past_startup_reset_scan_until_output_valid():
    def handle(pdu, call):
        if call == 1:
            return pdu[:5]
        return read_reply(output_words(flags=0 if call == 2 else 3))
    with server(handle) as (port, state):
        result = exercise(Endpoint('127.0.0.1', port=port, protocol=PROFILES[1]),
                          Mailbox(100, 200, binding_verified=True), REVERSE, sequence=7,
                          enable=True, execute=True, poll_interval_s=0)
    assert result['status'] == 'controller-feedback'
    assert len(result['observations']) == 2
    assert result['observations'][0]['pending']
    assert [p[0] for p in state['requests']] == [16, 3, 3]


@pytest.mark.parametrize('options', [dict(enable=False), dict(enable=True, valid=False),
                                    dict(enable=True, reset=True)])
def test_mailbox_reset_disable_invalid_are_frame_consumption_not_control_results(options):
    def handle(pdu, call):
        return pdu[:5] if call == 1 else read_reply(output_words(flags=0, pcmd=0., qcmd=0., mode=0))
    with server(handle) as (port, state):
        result = exercise(Endpoint('127.0.0.1', port=port, protocol=PROFILES[1]),
                          Mailbox(100, 200, binding_verified=True), REVERSE,
                          sequence=7, execute=True, **options)
    assert result['ok'] and result['status'] == 'frame-consumed'
    assert not result['output']['output_valid']
    assert [p[0] for p in state['requests']] == [16, 3]
