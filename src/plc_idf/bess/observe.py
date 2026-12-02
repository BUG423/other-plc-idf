"""Read-only, bounded observation of the candidate BESS output mailbox.

Input is an explicit Endpoint and Mailbox binding plus a finite sampling plan;
output is JSON-compatible evidence, with raw registers and independent decode
results. The twelve-word FC03 layout and big-endian DINT/REAL32 encoding come
from mailbox.py and plc/easy521/FB_BESS_Mailbox_body.st. Absolute addresses and
the configured server's mapping still require target-specific evidence. This
observer can read an unverified binding, but labels its assurance unknown.

One TCP connection and one total deadline cover connect, reads and intervals.
No input registers, write commands, retries, reconnects, reset, zero command,
RUN/STOP, download or firmware operations are performed. Accepted bytes and
changing publication guards do not prove PLC identity, the current program,
hard real-time execution, snapshot atomicity or fresh measurements. Host clocks
record when bytes were observed, never when the PLC acquired or computed them.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import time

from .mailbox import CONTRACT, Mailbox, OUTPUT_WORDS, output_frame
from .modbus import Endpoint, PROVENANCE_KEYS, _Session

SCHEMA = 'plcidf.bess-mailbox-observe.v1'


def observe(endpoint: Endpoint, mailbox: Mailbox, *, samples: int = 1,
            interval_s: float = 0.02, preview: bool = False) -> dict:
    """Preview or read ``samples`` output frames from one bounded connection.

    ``samples`` is a strict integer in 1..50; ``interval_s`` is finite in
    0..0.5 seconds, excluding bool. Intervals are host delays between responses
    and subsequent requests, not PLC task periods. ``preview`` is an explicit
    bool, default False, so normal invocation performs FC03 reads just as the
    existing read action does. Preview validates the plan without networking.
    Endpoint must select easy521_real32_candidate; no verified-write-binding
    declaration is required. No input mailbox or other register is read.

    Status is preview (valid offline plan), observed (every requested frame
    accepted), partial (some accepted, with rejection/incomplete collection),
    rejected (all responses decoded as invalid), or failed (argument/transport
    failure with no accepted sample). ``ok`` is True only for preview/observed;
    it expresses complete format-valid collection, not device assurance. A
    regressing counter is reported as regressed without assuming counter wrap.
    Cross-sample anomalies and consumed-input regressions are separate evidence;
    they do not change the per-frame format acceptance or ``ok`` definition.
    Each accepted frame is compared only with the previous accepted frame;
    rejected samples retain their own raw words and never receive cached output.

    Decode failures are retained without retry and the planned reads continue.
    Transport/framing failure stops collection because the stream may no longer
    be synchronized. Remaining requests are counted as not_sampled; no replay
    or reconnect occurs. Exceptions/interruptions are recorded in the result.
    The API writes no files; its only network side effects are connect and
    at most ``samples`` FC03 requests, with zero writes on every exit path.
    """
    started = time.monotonic()
    deadline = started + endpoint.timeout_s
    result = {
        'schema': SCHEMA, 'mailbox_contract': CONTRACT, 'action': 'observe',
        'ok': False, 'status': 'failed', 'stage': 'arguments',
        'ok_scope': 'all requested frames are format-valid; cross-sample consistency remains separate',
        'timestamp_utc': datetime.now(timezone.utc).isoformat(),
        'started_monotonic_s': started,
        'target': {'host': endpoint.host, 'port': endpoint.port, 'unit_id': endpoint.unit_id},
        'protocol': 'easy521_real32_mailbox_candidate',
        'provenance': {key: endpoint.provenance.get(key) for key in PROVENANCE_KEYS},
        'config_sha256': endpoint.config_sha256,
        'observer_source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'mailbox': {'input_address': mailbox.input_address,
                    'output_address': mailbox.output_address, 'output_words': OUTPUT_WORDS,
                    'binding_verified_operator_declaration': mailbox.binding_verified},
        'timeout_s': endpoint.timeout_s, 'timeout_scope': 'whole operation',
        'samples_requested': None, 'interval_s': None,
        'interval_scope': 'host delay after a response; not a PLC task period',
        'retries': 0, 'automatic_reconnect': False,
        'connection': {'attempts': 0, 'established': False},
        'read': {'attempts': 0, 'responses': 0, 'address': mailbox.output_address,
                 'count': OUTPUT_WORDS},
        'write': {'attempts': 0, 'status': 'not-performed'},
        'packets': [], 'observations': [],
        'summary': {'accepted': 0, 'rejected': 0, 'read_failed': 0,
                    'not_sampled': None},
        'publication_summary': {'first': 0, 'unchanged': 0, 'advanced': 0,
                                'regressed': 0, 'candidate_wrap_boundary_matches': 0},
        'consumed_sequence_summary': {'first': 0, 'unchanged': 0, 'advanced': 0, 'regressed': 0},
        'cross_sample': {'status': 'insufficient-samples', 'anomaly_samples': 0,
                         'anomalies': {'payload_changed_without_publication': 0,
                                       'publication_regressed_without_candidate_boundary': 0,
                                       'consumed_sequence_regressed': 0}},
        'assurance': {
            'target_identity': 'user-supplied or unknown; not authenticated',
            'plc_execution': 'unverified', 'current_application': 'unknown',
            'register_binding': 'operator declaration only' if mailbox.binding_verified else 'unknown',
            'snapshot_atomicity': 'unverified on actual target',
            'measurement_freshness': 'unknown', 'hard_realtime': 'unverified',
            'publication_counter_wrap': 'not assumed; lower values are reported as regressed',
            'timestamps': 'host observations only; no device acquisition timestamps',
            'cpu_run_stop': 'not-performed', 'application_download': 'not-performed',
            'system_firmware_replacement': 'not-performed',
        },
    }
    session = None
    previous = None
    try:
        if type(samples) is not int or not 1 <= samples <= 50:
            raise ValueError('samples must be an integer in 1..50')
        if (type(interval_s) not in (int, float) or not math.isfinite(interval_s)
                or not 0 <= interval_s <= 0.5):
            raise ValueError('interval_s must be finite in [0, 0.5] seconds')
        if type(preview) is not bool:
            raise ValueError('preview must be an explicit boolean')
        if endpoint.protocol != 'easy521_real32_candidate':
            raise ValueError('observe requires the explicit easy521_real32_candidate profile')
        result.update(samples_requested=samples, interval_s=interval_s)
        result['summary']['not_sampled'] = samples
        if preview:
            result.update(ok=True, status='preview', stage='preview')
            return result

        result['stage'] = 'connect'
        session = _Session(endpoint, result)
        # _Session normally starts its deadline at construction. Include plan
        # validation and evidence setup in the same operation budget as well.
        session.deadline = deadline
        session.connect()
        for index in range(samples):
            if index:
                result['stage'] = 'interval'
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('BESS observation exceeded its total deadline')
                time.sleep(min(interval_s, remaining))
                if time.monotonic() >= deadline:
                    raise TimeoutError('BESS observation exceeded its total deadline during interval')

            result['stage'] = 'observe-output'
            observation = {
                'sample': index + 1, 'status': 'read-failed',
                'requested_at_utc': datetime.now(timezone.utc).isoformat(),
                'request_monotonic_s': time.monotonic(),
            }
            result['observations'].append(observation)
            result['read']['attempts'] += 1
            result['summary']['not_sampled'] -= 1
            try:
                words = session.read(mailbox.output_address, OUTPUT_WORDS)
            except (Exception, KeyboardInterrupt) as exc:
                observation.update(
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    finished_monotonic_s=time.monotonic(),
                    error={'type': type(exc).__name__, 'message': str(exc)})
                result['summary']['read_failed'] += 1
                raise
            observation.update(words=words, received_at_utc=datetime.now(timezone.utc).isoformat(),
                               received_monotonic_s=time.monotonic())
            result['read']['responses'] += 1
            try:
                decoded = output_frame(words)
            except ValueError as exc:
                observation.update(status='rejected', rejected=str(exc),
                                   publication_progress={'status': 'unknown',
                                                         'reason': 'sample rejected'})
                result['summary']['rejected'] += 1
                continue

            observation.update(status='accepted', output=decoded)
            result['summary']['accepted'] += 1
            anomalies = []
            if previous is None:
                progress = {'status': 'first', 'previous_accepted_sample': None,
                            'previous_sequence': None, 'delta': None,
                            'payload_changed': None, 'matches_candidate_wrap_boundary': False}
                consumed_progress = {'status': 'first', 'previous_accepted_sample': None,
                                     'previous_sequence': None, 'delta': None}
            else:
                delta = decoded['publish_sequence'] - previous['output']['publish_sequence']
                progress = {
                    'status': 'advanced' if delta > 0 else 'regressed' if delta < 0 else 'unchanged',
                    'previous_accepted_sample': previous['sample'],
                    'previous_sequence': previous['output']['publish_sequence'],
                    'delta': delta, 'payload_changed': words[2:10] != previous['words'][2:10],
                }
                # FB_BESS_Mailbox_body.st resets publication to 1 at >=2147483646.
                # Record a matching boundary, but never identify the deployed
                # application or infer a real counter wrap from bytes alone.
                boundary_match = (previous['output']['publish_sequence'] >= 2147483646
                                  and decoded['publish_sequence'] == 1)
                progress['matches_candidate_wrap_boundary'] = boundary_match
                if boundary_match:
                    result['publication_summary']['candidate_wrap_boundary_matches'] += 1
                elif delta < 0:
                    anomalies.append('publication_regressed_without_candidate_boundary')
                if delta == 0 and progress['payload_changed']:
                    progress['warning'] = 'payload changed without a changed publication guard; cause unknown'
                    anomalies.append('payload_changed_without_publication')
                consumed_delta = (decoded['consumed_input_sequence']
                                  - previous['output']['consumed_input_sequence'])
                consumed_progress = {
                    'status': 'advanced' if consumed_delta > 0 else 'regressed' if consumed_delta < 0 else 'unchanged',
                    'previous_accepted_sample': previous['sample'],
                    'previous_sequence': previous['output']['consumed_input_sequence'],
                    'delta': consumed_delta,
                }
                if consumed_delta < 0:
                    anomalies.append('consumed_sequence_regressed')
            observation['publication_progress'] = progress
            observation['consumed_sequence_progress'] = consumed_progress
            observation['anomalies'] = anomalies
            result['publication_summary'][progress['status']] += 1
            result['consumed_sequence_summary'][consumed_progress['status']] += 1
            if anomalies:
                result['cross_sample']['anomaly_samples'] += 1
                for anomaly in anomalies:
                    result['cross_sample']['anomalies'][anomaly] += 1
            previous = observation

        accepted = result['summary']['accepted']
        result.update(ok=accepted == samples,
                      status='observed' if accepted == samples else 'partial' if accepted else 'rejected',
                      stage='complete')
        return result
    except (Exception, KeyboardInterrupt) as exc:
        result.update(ok=False, status='partial' if result['summary']['accepted'] else 'failed',
                      error={'type': type(exc).__name__, 'message': str(exc)})
        return result
    finally:
        if session is not None:
            session.close()
        result['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
        result['finished_monotonic_s'] = time.monotonic()
        result['elapsed_s'] = result['finished_monotonic_s'] - started
        if result['summary']['accepted'] > 1:
            result['cross_sample']['status'] = ('anomalies-observed' if result['cross_sample']['anomaly_samples']
                                                else 'no-anomaly-observed')
