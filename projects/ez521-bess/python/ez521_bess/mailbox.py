"""PC synthetic-measurement bench for the candidate PLC BESS mailbox.

This sends seven pu inputs to a PLC-server candidate and reads outputs; no
Python control policy is evaluated. The logical layout is shared with the
new plc/easy521 FB_BESS_Mailbox contract. Absolute holding-register bindings,
Modbus-server snapshot behavior and Ethernet configuration remain unverified
until separately commissioned. No address is inferred from old REAL32 tables.

Input: SeqBegin DINT (2 words), Flags INT (1), seven REAL (14), SeqEnd DINT
(2): 19 words. Flags are enable=1/reset=2/valid=4. Output: PublishBegin DINT
(2), ConsumedSeq DINT (2), Flags INT (1), Pcmd REAL (2), Qcmd REAL (2), Mode
INT (1), PublishEnd DINT (2): 12 words. Flags are ready=1/outputvalid=2.
Multiword values use big-endian bytes/words. This new candidate protocol is a
specified software contract, not a claim about existing vendor memory maps.

Only one frame may be outstanding. Each next frame must have a strictly newer
positive sequence, after the previous frame is observed consumed; do not replay
an unknown write. Matching publication guards reject observed partial frames;
actual target atomicity still needs hardware evidence. A timeout produces no
additional write, including no implicit zero command or reset.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from pathlib import Path
import struct
import time
import tomllib

from .modbus import Endpoint, _Session, decode_values, encode_values, validate_measurements

CONTRACT = 'plcidf.bess-mailbox.v1'
INPUT_WORDS = 19
OUTPUT_WORDS = 12


@dataclass(frozen=True)
class Mailbox:
    """Operator-supplied PDU bindings; no actual PLC defaults are assumed.

    Addresses are zero-based uint16 register offsets for disjoint 19/12-word
    blocks. binding_verified is an operator assertion about a deployed map;
    construction performs no network or device inspection.
    """
    input_address: int
    output_address: int
    binding_verified: bool = False

    def __post_init__(self):
        for name, value, count in (('input_address', self.input_address, INPUT_WORDS),
                                   ('output_address', self.output_address, OUTPUT_WORDS)):
            if type(value) is not int or not 0 <= value <= 65536 - count:
                raise ValueError(f'{name} must fit its complete register block in 0..65535')
        if max(self.input_address, self.output_address) < min(
                self.input_address + INPUT_WORDS, self.output_address + OUTPUT_WORDS):
            raise ValueError('input/output mailbox blocks must not overlap')
        if type(self.binding_verified) is not bool:
            raise ValueError('mailbox binding_verified must be a boolean')


def load_mailbox(path: str | Path) -> Mailbox:
    """Read required [bess.mailbox] bindings; reject omissions/unknown fields.

    Raises OSError/TOMLDecodeError/ValueError, with no network access.
    Placeholder addresses must be supplied explicitly even for offline preview.
    """
    data = tomllib.loads(Path(path).read_text(encoding='utf-8'))
    bess = data.get('bess')
    if not isinstance(bess, dict):
        raise ValueError('mailbox configuration requires a [bess] table')
    values = bess.get('mailbox')
    if not isinstance(values, dict):
        raise ValueError('mailbox operation requires an explicit [bess.mailbox] table')
    if set(values) - {'input_address', 'output_address', 'binding_verified'}:
        raise ValueError('unknown [bess.mailbox] field')
    missing = {'input_address', 'output_address'} - set(values)
    if missing:
        raise ValueError(f'[bess.mailbox] requires explicit addresses: missing {sorted(missing)}')
    return Mailbox(**values)


def input_frame(values: list[float], *, sequence: int, enable: bool = False,
                reset: bool = False, valid: bool = True) -> list[int]:
    """Encode one complete candidate frame from seven pu measurements.

    sequence is a positive DINT (1..2147483647); flags are explicit booleans.
    Finite/range validation applies even to an invalid-data test frame, so NaN
    is never sent. Raises ValueError on bad input; no network side effects.
    """
    validate_measurements(values)
    if type(sequence) is not int or not 1 <= sequence <= 2147483647:
        raise ValueError('sequence must be a new positive DINT; wrapping requires a fresh session')
    if any(type(flag) is not bool for flag in (enable, reset, valid)):
        raise ValueError('enable/reset/valid flags must be booleans')
    sequence_words = list(struct.unpack('>HH', struct.pack('>i', sequence)))
    flags = int(enable) + 2 * int(reset) + 4 * int(valid)
    return sequence_words + [flags] + encode_values(values, 'easy521_real32_candidate') + sequence_words


def output_frame(words: list[int], *, sequence: int | None = None) -> dict:
    """Decode one guarded publication, including P/Q pu and mode.

    An optional expected ``sequence`` must be a positive DINT (strict integer,
    1..2147483647); when supplied, the consumed input must match it. Without
    an expected input, a consumed sequence of zero is allowed for startup, but
    negative consumed sequences are invalid. The publication guards must be
    equal positive DINTs in either mode, following FB_BESS_Mailbox's candidate
    layout above. Raises ValueError for invalid arguments, torn/stale frames,
    flags/mode or nonfinite/out-of-bounds commands. No side effects occur.

    This validates received bytes, not PLC identity, the current application,
    execution timing, freshness, global-variable binding or simulator behavior.
    """
    if sequence is not None and (type(sequence) is not int or not 1 <= sequence <= 2147483647):
        raise ValueError('expected sequence must be a positive DINT in 1..2147483647')
    if len(words) != OUTPUT_WORDS or any(type(w) is not int or not 0 <= w <= 65535 for w in words):
        raise ValueError('expected twelve uint16 output-mailbox registers')
    begin = struct.unpack('>i', struct.pack('>HH', *words[:2]))[0]
    consumed = struct.unpack('>i', struct.pack('>HH', *words[2:4]))[0]
    end = struct.unpack('>i', struct.pack('>HH', *words[10:12]))[0]
    if begin <= 0 or begin != end:
        raise ValueError('output publication is incomplete or belongs to another input sequence')
    if consumed < 0:
        raise ValueError('consumed input sequence must be nonnegative')
    if sequence is not None and consumed != sequence:
        raise ValueError('output publication is incomplete or belongs to another input sequence')
    flags, mode = words[4], words[9]
    if flags not in range(4) or mode not in range(4):
        raise ValueError('output flags or mode are outside the mailbox contract')
    pcmd, qcmd = decode_values(words[5:9], 'easy521_real32_candidate', 2)
    # REAL32 rounding of limits 0.8/0.4 is allowed, never unbounded output.
    if not (-0.8000001 <= pcmd <= 0.8000001 and 0 <= qcmd <= 0.4000001):
        raise ValueError('PLC command exceeds candidate controller limits')
    return {'publish_sequence': begin, 'consumed_input_sequence': consumed,
            'ready': bool(flags & 1), 'output_valid': bool(flags & 2),
            'Pcmd': pcmd, 'Qcmd': qcmd, 'mode': mode}


def exercise(endpoint: Endpoint, mailbox: Mailbox, values: list[float], *, sequence: int,
             enable: bool = False, reset: bool = False, valid: bool = True,
             execute: bool = False, max_polls: int = 10, poll_interval_s: float = 0.01) -> dict:
    """Preview or send one synthetic input frame and observe remote outputs.

    Explicit execute requires operator-verified mailbox bindings; one FC16
    publishes 19 words, followed by bounded read-only FC03 polls of 12 output
    words. Each frame needs a new sequence; no write retries/reconnect/replay.
    No local control policy is evaluated. timeout_s bounds the entire session.
    max_polls is 1..50 and poll_interval_s is finite 0..0.5 seconds.

    Enabled, valid frames wait for both ready/output_valid after any startup
    reset scan. Explicit reset reports frame-consumed only, since its one-scan
    zero output may already have passed when network reads arrive. Disabled or
    invalid frames wait for output_valid=False and zero P/Q/mode.
    Returns preview/controller-feedback/frame-consumed/failed/unknown evidence. Once any write begins,
    unsuccessful completion remains unknown even after an ACK. No reset/stop/
    zero command is automatically emitted on a failure. Local API has no file
    side effects; CLI --output may persist its result.
    """
    result = {
        'schema': CONTRACT, 'ok': False, 'status': 'failed', 'stage': 'arguments',
        'timestamp_utc': datetime.now(timezone.utc).isoformat(),
        'target': {'host': endpoint.host, 'port': endpoint.port, 'unit_id': endpoint.unit_id},
        'protocol': 'easy521_real32_mailbox_candidate',
        'provenance': {key: endpoint.provenance.get(key) for key in
                       ('source_sha256', 'build_id', 'deployment_id', 'target_identity')},
        'config_sha256': endpoint.config_sha256,
        'mailbox': {'input_address': mailbox.input_address, 'output_address': mailbox.output_address,
                    'binding_verified_operator_declaration': mailbox.binding_verified},
        'timeout_s': endpoint.timeout_s, 'timeout_scope': 'whole operation',
        'retries': 0, 'automatic_reconnect': False,
        'connection': {'attempts': 0, 'established': False},
        'write': {'attempts': 0, 'status': 'not-started'}, 'packets': [], 'observations': [],
        'assurance': {'control_calculation': 'remote endpoint only; no Python policy',
                      'plc_execution': 'unverified', 'target_identity': 'unverified',
                      'register_binding': 'operator declaration only',
                      'snapshot_atomicity': 'unverified on actual target',
                      'cpu_run_stop': 'not-performed', 'application_download': 'not-performed'},
    }
    session = None
    write_started = False
    try:
        words = input_frame(values, sequence=sequence, enable=enable, reset=reset, valid=valid)
        if type(execute) is not bool:
            raise ValueError('execute must be an explicit boolean')
        if type(max_polls) is not int or not 1 <= max_polls <= 50:
            raise ValueError('max_polls must be in 1..50')
        if type(poll_interval_s) not in (float, int) or not math.isfinite(poll_interval_s) or not 0 <= poll_interval_s <= 0.5:
            raise ValueError('poll_interval_s must be finite in [0, 0.5] seconds')
        if endpoint.protocol != 'easy521_real32_candidate':
            raise ValueError('exercise requires the explicit easy521_real32_candidate profile')
        result['input'] = {'sequence': sequence, 'flags': words[2], 'measurements': dict(zip(
            ('Vpu', 'Pline', 'Qline', 'loading', 'SOC', 'Pess', 'Qess'), values)), 'words': words}
        if not execute:
            result.update(ok=True, status='preview', stage='preview')
            return result
        if not mailbox.binding_verified:
            raise ValueError('mailbox addresses are unbound; verify the deployed mapping before execution')
        result['stage'] = 'connect'
        session = _Session(endpoint, result)
        session.connect()
        result['stage'] = 'write-input'
        write_started = True
        result['write'].update(attempts=1, status='unknown')
        session.write(mailbox.input_address, words)
        result['write']['status'] = 'acknowledged'
        result['stage'] = 'observe-output'
        for poll in range(max_polls):
            observed = session.read(mailbox.output_address, OUTPUT_WORDS)
            observation = {'poll': poll + 1, 'words': observed}
            result['observations'].append(observation)
            try:
                decoded = output_frame(observed, sequence=sequence)
            except ValueError as exc:
                observation['rejected'] = str(exc)
            else:
                observation['output'] = decoded
                if enable and valid and not reset:
                    if not (decoded['ready'] and decoded['output_valid']):
                        observation['pending'] = 'frame consumed; controller output is not ready/valid yet'
                    else:
                        result.update(ok=True, status='controller-feedback', output=decoded)
                        return result
                elif reset:
                    result.update(ok=True, status='frame-consumed', output=decoded)
                    return result
                elif not decoded['output_valid'] and decoded['Pcmd'] == 0 and decoded['Qcmd'] == 0 and decoded['mode'] == 0:
                    result.update(ok=True, status='frame-consumed', output=decoded)
                    return result
                else:
                    observation['pending'] = 'disabled/invalid frame requires invalid, zero controller outputs'
            if poll + 1 < max_polls:
                time.sleep(min(poll_interval_s, session._remaining()))
        raise TimeoutError('no consistent output for the input sequence within the bounded read-only polls')
    except (Exception, KeyboardInterrupt) as exc:
        result.update(ok=False, status='unknown' if write_started else 'failed',
                      error={'type': type(exc).__name__, 'message': str(exc)})
        return result
    finally:
        if session is not None:
            session.close()
        result['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
