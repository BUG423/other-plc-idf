"""Assess an explicit BESS timing contract without executing control or I/O.

Inputs describe task/measurement periods in milliseconds and positive integer
scan counts. Output is JSON-compatible configuration arithmetic and semantic
risk flags, suitable for offline review of the existing scan-driven supervisor.
It applies to no specific device: model sample times, host benchmarks and the
2026-12-01 Easy521 functional observations do not establish hardware bounds.

The existing core advances on held measurements each task scan; this module
does not change that behavior. Fresh-frame timing is an alternative arithmetic
comparison only. Scheduling, jitter, traces, clocks, transports, actuator
dynamics and real-time guarantees are deliberately not measured or implemented.
"""
from __future__ import annotations

import math


def _period(name: str, value: object) -> float:
    """Return positive finite ordinary numeric milliseconds or raise ValueError."""
    if type(value) not in (int, float):
        raise ValueError(f'{name} must be a finite positive number in milliseconds')
    try:
        period = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f'{name} must be a finite positive number in milliseconds') from exc
    if not math.isfinite(period) or period <= 0:
        raise ValueError(f'{name} must be a finite positive number in milliseconds')
    return period


def _scans(name: str, value: object) -> int:
    """Return a strictly positive integer scan count; bool and float are invalid."""
    if type(value) is not int or value <= 0:
        raise ValueError(f'{name} must be a positive integer scan count')
    return value


def assess_timing(*, task_ms: float, measurement_ms: float, window_scans: int,
                  dwell_scans: int, recover_scans: int,
                  timeout_scans: int) -> dict[str, object]:
    """Derive nominal timings and risks for an explicitly supplied contract.

    ``task_ms`` and ``measurement_ms`` are finite positive numbers in ms.
    ``window_scans``, ``dwell_scans``, ``recover_scans`` and ``timeout_scans``
    are strictly positive integers; bool, floating scan counts, and missing
    arguments are not defaults. Count durations N*task_ms are nominal sums of
    invocation periods, not measured event-to-action latency. For an otherwise
    uninterrupted counter starting at zero, the first to Nth qualifying call
    spans (N-1)*task_ms; initial event phase is additional and unknown. The
    estimator window instead starts from its initialization/previous anchor.

    Returns JSON-compatible inputs, derivations, risk descriptions and unknown
    measurement placeholders. A ceil-based held-scan estimate assumes ideal
    periodic operation; it is not a bound under jitter, loss or delayed frames.
    N*measurement_ms compares a potential fresh-frame counter design and never
    changes the existing scan-driven controller. Raises ValueError for invalid
    values or nonrepresentable arithmetic; missing arguments raise TypeError.
    No filesystem, network, control-state or device side effects occur.
    """
    task = _period('task_ms', task_ms)
    measurement = _period('measurement_ms', measurement_ms)
    counts = {
        'window': _scans('window_scans', window_scans),
        'dwell': _scans('dwell_scans', dwell_scans),
        'recover': _scans('recover_scans', recover_scans),
    }
    timeout = _scans('timeout_scans', timeout_scans)
    try:
        ratio = measurement / task
        durations = {
            name: {
                'scans': count,
                'nominal_accumulated_task_ms': count * task,
                'first_to_nth_qualifying_call_span_ms': (count - 1) * task,
                'candidate_fresh_frame_accumulated_ms': count * measurement,
            }
            for name, count in counts.items()
        }
        ttl = timeout * task
        margin = ttl - measurement
        derived = {
            'task_hz': 1000.0 / task,
            'measurement_hz': 1000.0 / measurement,
            'measurement_period_over_task_period': ratio,
            'counts': durations,
            'timeout_nominal_ms': ttl,
            'timeout_margin_over_measurement_ms': margin,
            'timeout_margin_scans': margin / task,
        }
        finite_values = [
            derived['task_hz'], derived['measurement_hz'], ratio, ttl, margin,
            derived['timeout_margin_scans'],
            *(item[key] for item in durations.values() for key in (
                'nominal_accumulated_task_ms',
                'first_to_nth_qualifying_call_span_ms',
                'candidate_fresh_frame_accumulated_ms')),
        ]
        if (not all(math.isfinite(value) for value in finite_values)
                or ratio <= 0):
            raise ValueError('unrepresentable timing arithmetic')
    except (OverflowError, ZeroDivisionError, ValueError) as exc:
        raise ValueError('timing arithmetic must remain finite and representable') from exc

    # A tiny absolute tolerance avoids a spurious noninteger flag for e.g.
    # 0.3/0.1. It is an arithmetic tolerance, not a scheduling/measurement limit.
    nearest_integer = round(ratio)
    integral_ratio = nearest_integer > 0 and math.isclose(
        ratio, nearest_integer, rel_tol=0.0, abs_tol=1e-12)
    opportunities = nearest_integer if integral_ratio else math.ceil(ratio)
    derived['estimated_task_opportunities_per_measurement'] = opportunities
    derived['estimated_held_scans_per_measurement'] = max(0, opportunities - 1)

    risks = []
    if measurement > task:
        risks.append({
            'code': 'MEASUREMENT_SLOWER_THAN_TASK', 'severity': 'warning',
            'message': 'The existing core can advance scan counters on repeated '
                       'held measurements; invocation counts are not fresh-sample counts.',
        })
    elif measurement < task:
        risks.append({
            'code': 'MEASUREMENT_FASTER_THAN_TASK', 'severity': 'warning',
            'message': 'Some source samples may not reach the core unless the '
                       'actual acquisition/transport buffering contract preserves them.',
        })
    if not integral_ratio:
        risks.append({
            'code': 'NONINTEGER_PERIOD_RATIO', 'severity': 'warning',
            'message': 'Task and measurement phases can change the number of '
                       'calls using each sample; the ceil estimate is not a measured bound.',
        })
    if margin <= 0:
        risks.append({
            'code': 'TTL_NOT_ABOVE_MEASUREMENT_PERIOD', 'severity': 'warning',
            'message': 'The nominal timeout has no positive margin over the '
                       'measurement period; source age, phases, jitter and transport are unbudgeted.',
        })
    elif margin < task:
        risks.append({
            'code': 'TTL_MARGIN_BELOW_ONE_TASK_PERIOD', 'severity': 'warning',
            'message': 'The positive nominal margin is smaller than one task '
                       'period; this is a configuration risk, not proof of a timeout.',
        })

    return {
        'schema_version': 1,
        'kind': 'bess-timing-contract-assessment',
        'evidence_type': 'configured-and-derived-not-measured',
        'inputs': {
            'task_ms': task, 'measurement_ms': measurement,
            'window_scans': window_scans, 'dwell_scans': dwell_scans,
            'recover_scans': recover_scans, 'timeout_scans': timeout_scans,
        },
        'derived': derived,
        'risks': risks,
        'notes': [
            'N*task_ms is a nominal accumulated invocation-period duration, '
            'not exact event-to-output latency.',
            '(N-1)*task_ms spans the first to Nth uninterrupted qualifying '
            'call from zero; event sampling phase and scheduling are separate.',
            'The estimator window is anchored at initialization or its previous '
            'update and needs N subsequent increments; dwell can decrement '
            'rather than reset when a condition is absent.',
            'Held-scan estimates assume ideal periodic delivery, no loss or '
            'jitter, and one new-frame acceptance opportunity; actual counts are unknown.',
            'Candidate N*measurement_ms assumes counters advance only on new '
            'frames without losses; this tool does not implement that candidate.',
            'TTL starts at frame acceptance, not physical acquisition; a '
            'positive nominal margin does not establish freshness or a field deadline.',
        ],
        'measured': {
            'wcet_ms': None, 'jitter_ms': None, 'end_to_end_ms': None,
        },
        'device_access_performed': False,
        'hard_real_time_proved': False,
    }
