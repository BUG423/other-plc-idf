"""Joint voltage/loading P-Q candidate for the Easy521 BESS study.

This pure-stdlib, stateless reference solves a two-variable convex piecewise
quadratic objective. It is neither an AC power-flow solver nor multi-step MPC.
The voltage coefficients start at the original SLX controller's priors; the
loading gradient is a local apparent-power approximation. Neither constitutes
identified field dynamics. Hardware timing, stability, and actuator tracking
are outside the evidence supplied by this module.

Inputs are a coherent measurement/explicit feedback estimate, the last
acknowledged P/Q commands, and an explicit update interval in seconds. Outputs
are candidates only: this module performs no I/O, advances no command history,
and never treats a candidate as an acknowledged or achieved setpoint. Estimated
feedback stays labelled. A feasible candidate may retain soft grid violations;
hard SOC/power/rate/trust constraints are never silently relaxed.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Optional


class JointControlStatus(str, Enum):
    OK = "OK"
    INVALID_INPUT = "INVALID_INPUT"
    INFEASIBLE = "INFEASIBLE"
    SOLVER_FAILURE = "SOLVER_FAILURE"


@dataclass(frozen=True)
class JointControlConfig:
    """Explicit engineering settings; P/Q and their limits use the SLX pu base.

    Rates are pu/s, trusts are pu, SOC bounds are fractions. voltage_scale and
    loading_scale normalize residuals, not their hard limits. Positive effort
    and slew weights regularize every quadratic region. The default Q range
    deliberately preserves the existing wire policy [0,.4]. An inscribed
    regular octagon conservatively enforces apparent power <= s_rated.
    """
    v_min: float = 0.95
    v_max: float = 1.05
    loading_target: float = 0.95
    voltage_scale: float = 0.02
    loading_scale: float = 0.1
    p_min: float = -0.8
    p_max: float = 0.8
    q_min: float = 0.0
    q_max: float = 0.4
    s_rated: float = 1.0
    soc_discharge_min: float = 0.12
    soc_charge_max: float = 0.88
    p_rate: float = 0.8
    q_rate: float = 0.4
    p_trust: float = 0.25
    q_trust: float = 0.15
    w_voltage: float = 1.0
    w_loading: float = 1.0
    w_effort: float = 0.005
    w_slew: float = 0.02
    s_vp: float = 0.12
    s_vq: float = 0.10
    k_p: float = 1.0
    k_q: float = 1.0
    feasibility_tolerance: float = 2e-6
    power_epsilon: float = 1e-8


@dataclass(frozen=True)
class JointMeasurement:
    """One coherent sample; no field is inferred from a previous candidate.

    v/loading/SOC are ratios. Line and feedback powers use SLX pu. p_previous
    and q_previous mean most recently acknowledged commands, whereas feedback
    means actual/explicitly estimated achieved power. dt_s is the caller's
    interval: supplying nominal time does not certify a physical slew bound.
    feedback_source must be 'measured' or 'estimated'; input_valid is explicit.
    """
    v: float
    p_line: float
    q_line: float
    loading: float
    soc: float
    p_feedback: float
    q_feedback: float
    p_previous: float
    q_previous: float
    dt_s: float
    feedback_source: str = "measured"
    input_valid: bool = True


@dataclass(frozen=True)
class JointControlResult:
    """Candidate/diagnostics; non-OK results carry no sendable P/Q values.

    Voltage/loading violations are local-model residuals, not certified field
    violations. objective is the true squared-hinge cost; candidate_count is
    the number of finite points considered before all halfspace checks.
    """
    status: JointControlStatus
    p_cmd: Optional[float] = None
    q_cmd: Optional[float] = None
    predicted_v: Optional[float] = None
    predicted_loading: Optional[float] = None
    voltage_violation: Optional[float] = None
    loading_violation: Optional[float] = None
    objective: Optional[float] = None
    feedback_source: str = "unknown"
    candidate_count: int = 0
    reason: str = ""

    @property
    def ok(self) -> bool:
        """True only for a finite hard-feasible candidate, not an I/O ACK."""
        return self.status == JointControlStatus.OK


_LIMIT = 3e30  # Shared reference/ST numerical guard, not a physical limit.
_SQRT_HALF = math.sqrt(0.5)
_OCTAGON = ((1.0, 0.0), (_SQRT_HALF, _SQRT_HALF), (0.0, 1.0),
            (-_SQRT_HALF, _SQRT_HALF), (-1.0, 0.0),
            (-_SQRT_HALF, -_SQRT_HALF), (0.0, -1.0),
            (_SQRT_HALF, -_SQRT_HALF))


def _number(value: object) -> bool:
    return (type(value) in (int, float) and abs(value) <= _LIMIT
            and math.isfinite(value))


def _configuration_error(c: JointControlConfig) -> str:
    if not isinstance(c, JointControlConfig):
        return "configuration must be JointControlConfig"
    if not all(_number(v) for v in vars(c).values()):
        return "configuration contains non-finite or unsupported numeric values"
    conditions = (
        (0.5 <= c.v_min < c.v_max <= 1.5, "voltage band"),
        (0 < c.loading_target <= 2, "loading target"),
        (c.voltage_scale > 0 and c.loading_scale > 0, "normalization scales"),
        (-0.8 <= c.p_min <= 0 < c.p_max <= 0.8, "active capability"),
        (0 <= c.q_min < c.q_max <= 0.4, "reactive wire capability"),
        (c.s_rated > 0, "apparent power capability"),
        (0 <= c.soc_discharge_min < c.soc_charge_max <= 1, "SOC guards"),
        (min(c.p_rate, c.q_rate, c.p_trust, c.q_trust) >= 0, "rates/trust"),
        (min(c.w_voltage, c.w_loading) >= 0 and c.w_effort > 0
         and c.w_slew > 0, "objective weights"),
        (0 <= c.s_vp <= 1 and 0 <= c.s_vq <= 1
         and 0 <= c.k_p <= 2 and 0 <= c.k_q <= 2, "local model coefficients"),
        (0 < c.feasibility_tolerance <= 1e-3, "feasibility tolerance"),
        (0 < c.power_epsilon <= 1e-2, "power epsilon"),
    )
    return next(("invalid " + label for valid, label in conditions if not valid), "")


def _measurement_error(m: JointMeasurement) -> str:
    if not isinstance(m, JointMeasurement):
        return "measurement must be JointMeasurement"
    fields = (m.v, m.p_line, m.q_line, m.loading, m.soc, m.p_feedback,
              m.q_feedback, m.p_previous, m.q_previous, m.dt_s)
    if not all(_number(v) for v in fields):
        return "measurement contains non-finite or unsupported numeric values"
    if m.input_valid is not True:
        return "measurement validity gate is false"
    if m.feedback_source not in ("measured", "estimated"):
        return "feedback source must be explicitly measured or estimated"
    if not (0.5 <= m.v <= 1.5 and abs(m.p_line) <= 2.5
            and abs(m.q_line) <= 2.5 and 0 <= m.loading <= 2
            and 0 <= m.soc <= 1 and abs(m.p_feedback) <= 1
            and abs(m.q_feedback) <= 1 and -0.8 <= m.p_previous <= 0.8
            and 0 <= m.q_previous <= 0.4 and 0 < m.dt_s <= 10):
        return "measurement outside explicit commissioning/time bounds"
    return ""


def _clip(x: float, lower: float, upper: float) -> float:
    return min(upper, max(lower, x))


def _feasible(p: float, q: float, constraints: list[tuple[float, float, float]],
              tolerance: float) -> bool:
    return all(a * p + b * q <= rhs + tolerance for a, b, rhs in constraints)


def solve_joint_pq(measurement: JointMeasurement,
                   config: JointControlConfig = JointControlConfig()) -> JointControlResult:
    """Solve one joint candidate with bounded two-dimensional enumeration.

    Returns INVALID_INPUT on malformed data/configuration; INFEASIBLE when the
    hard box/octagon intersection is empty; SOLVER_FAILURE for arithmetic or
    enumeration failure. OK never promises zero soft violations, physical
    actuator response, stability, or hard real time. No exceptions are used
    for normal infeasibility, no mutable history is retained, and no external
    resources are accessed. Six quadratic pieces are numerical active regions
    of ONE objective, not competing voltage/loading control modes.
    """
    m, c = measurement, config
    source = (m.feedback_source if isinstance(m, JointMeasurement)
              and m.feedback_source in ("measured", "estimated") else "unknown")
    error = _configuration_error(c) or _measurement_error(m)
    if error:
        return JointControlResult(JointControlStatus.INVALID_INPUT,
                                  feedback_source=source, reason=error)
    count = 0
    try:
        d = m.p_line * m.p_line + m.q_line * m.q_line
        if d <= c.power_epsilon:
            if m.loading > 1e-6:
                return JointControlResult(JointControlStatus.INVALID_INPUT,
                    feedback_source=source, reason="positive loading with unobservable line power")
            glp = glq = 0.0
        else:
            glp = -m.loading * c.k_p * m.p_line / d
            glq = -m.loading * c.k_q * m.q_line / d
        v0 = m.v - c.s_vp * m.p_feedback - c.s_vq * m.q_feedback
        l0 = m.loading - glp * m.p_feedback - glq * m.q_feedback
        plo = max(c.p_min, m.p_previous - c.p_rate * m.dt_s,
                  m.p_feedback - c.p_trust)
        phi = min(c.p_max, m.p_previous + c.p_rate * m.dt_s,
                  m.p_feedback + c.p_trust)
        qlo = max(c.q_min, m.q_previous - c.q_rate * m.dt_s,
                  m.q_feedback - c.q_trust)
        qhi = min(c.q_max, m.q_previous + c.q_rate * m.dt_s,
                  m.q_feedback + c.q_trust)
        if m.soc <= c.soc_discharge_min:
            phi = min(phi, 0.0)
        if m.soc >= c.soc_charge_max:
            plo = max(plo, 0.0)
        if not all(_number(x) for x in (glp, glq, v0, l0, plo, phi, qlo, qhi)):
            raise ArithmeticError("local model or hard bounds exceed numerical range")
        if plo > phi or qlo > qhi:
            return JointControlResult(JointControlStatus.INFEASIBLE,
                feedback_source=source, reason="power/SOC/rate/trust box intersection is empty")
        hard = [(1.0, 0.0, phi), (-1.0, 0.0, -plo),
                (0.0, 1.0, qhi), (0.0, -1.0, -qlo)]
        radius = c.s_rated * math.cos(math.pi / 8.0)
        hard += [(a, b, radius) for a, b in _OCTAGON]
        # This octagon is unconditional: its inequalities are equivalent to
        # bounds on |p|, |q| and |p|+|q|. The box point nearest the origin has
        # smallest component magnitudes, so failure here proves intersection
        # emptiness without mistaking a missing numerical candidate for it.
        if not _feasible(_clip(0.0, plo, phi), _clip(0.0, qlo, qhi),
                         hard, c.feasibility_tolerance):
            return JointControlResult(JointControlStatus.INFEASIBLE,
                feedback_source=source, reason="hard box and conservative apparent-power octagon do not intersect")

        def objective(p: float, q: float) -> tuple[float, float, float, float, float]:
            vhat = v0 + c.s_vp * p + c.s_vq * q
            lhat = l0 + glp * p + glq * q
            ve = max(c.v_min - vhat, 0.0, vhat - c.v_max)
            le = max(lhat - c.loading_target, 0.0)
            cost = (c.w_voltage * (ve / c.voltage_scale) ** 2
                    + c.w_loading * (le / c.loading_scale) ** 2
                    + c.w_effort * ((p / c.p_max) ** 2 + (q / c.q_max) ** 2)
                    + c.w_slew * (((p - m.p_previous) / c.p_max) ** 2
                                 + ((q - m.q_previous) / c.q_max) ** 2))
            if not all(_number(v) for v in (vhat, lhat, ve, le, cost)):
                raise ArithmeticError("objective exceeds numerical range")
            return cost, vhat, lhat, ve, le

        best = None
        for vr in (-1, 0, 1):
            for load_active in (False, True):
                constraints = list(hard)
                h11 = (c.w_effort + c.w_slew) / c.p_max ** 2
                h22 = (c.w_effort + c.w_slew) / c.q_max ** 2
                h12 = 0.0
                f1 = -c.w_slew * m.p_previous / c.p_max ** 2
                f2 = -c.w_slew * m.q_previous / c.q_max ** 2
                terms = []
                if vr < 0:
                    constraints.append((c.s_vp, c.s_vq, c.v_min - v0))
                    terms.append((c.s_vp, c.s_vq, v0 - c.v_min,
                                  c.w_voltage / c.voltage_scale ** 2))
                elif vr > 0:
                    constraints.append((-c.s_vp, -c.s_vq, v0 - c.v_max))
                    terms.append((c.s_vp, c.s_vq, v0 - c.v_max,
                                  c.w_voltage / c.voltage_scale ** 2))
                else:
                    constraints += [(c.s_vp, c.s_vq, c.v_max - v0),
                                    (-c.s_vp, -c.s_vq, v0 - c.v_min)]
                if load_active:
                    constraints.append((-glp, -glq, l0 - c.loading_target))
                    terms.append((glp, glq, l0 - c.loading_target,
                                  c.w_loading / c.loading_scale ** 2))
                else:
                    constraints.append((glp, glq, c.loading_target - l0))
                for a, b, offset, weight in terms:
                    h11 += weight * a * a
                    h12 += weight * a * b
                    h22 += weight * b * b
                    f1 += weight * a * offset
                    f2 += weight * b * offset
                det = h11 * h22 - h12 * h12
                if not all(_number(v) for v in (h11, h12, h22, f1, f2, det)) or det <= 0:
                    raise ArithmeticError("quadratic Hessian is numerically singular")
                i11, i12, i22 = h22 / det, -h12 / det, h11 / det
                p0 = -(i11 * f1 + i12 * f2)
                q0 = -(i12 * f1 + i22 * f2)
                candidates = [(p0, q0)]
                for a, b, rhs in constraints:
                    hp, hq = i11 * a + i12 * b, i12 * a + i22 * b
                    denom = a * hp + b * hq
                    if denom > 1e-20:
                        scale = (a * p0 + b * q0 - rhs) / denom
                        candidates.append((p0 - scale * hp, q0 - scale * hq))
                for n, (a, b, rhs) in enumerate(constraints):
                    for d1, e, rhs2 in constraints[n + 1:]:
                        cross = a * e - b * d1
                        if abs(cross) > 1e-12:
                            candidates.append(((rhs * e - b * rhs2) / cross,
                                               (a * rhs2 - rhs * d1) / cross))
                for p, q in candidates:
                    if not _number(p) or not _number(q):
                        continue
                    count += 1
                    # Remove only floating-point excursions beyond the hard
                    # box, then recheck every region/apparent constraint.
                    p, q = _clip(p, plo, phi), _clip(q, qlo, qhi)
                    if not _feasible(p, q, constraints, c.feasibility_tolerance):
                        continue
                    values = objective(p, q)
                    if best is None or values[0] < best[0]:
                        best = (*values, p, q)
        if best is None:
            raise ArithmeticError("hard domain exists but no quadratic-region candidate was recovered")
        cost, vhat, lhat, ve, le, p, q = best
        return JointControlResult(JointControlStatus.OK, p, q, vhat, lhat,
                                  ve, le, cost, source, count,
                                  "joint candidate; soft residuals and feedback provenance remain explicit")
    except (ArithmeticError, OverflowError, ValueError, ZeroDivisionError) as exc:
        return JointControlResult(JointControlStatus.SOLVER_FAILURE,
                                  feedback_source=source, candidate_count=count,
                                  reason=str(exc))
