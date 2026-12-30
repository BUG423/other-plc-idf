"""Independent SOC-direction supervision for joint P/Q numerical candidates.

Target: the current Easy521 study profile (P in [-.8,.8], Q in [0,.4], pu).
An infeasible optimizer result does not withdraw a previously acknowledged
setpoint. This layer can therefore propose an explicit P=0 withdrawal when
trusted SOC reaches a directional guard, even if ordinary slew/trust bounds
would prevent that move. The override is reported, never disguised as a
hard-feasible QP solution. It is a candidate requiring a fresh transport ACK,
not an achieved-power observation or an execution guarantee.

No I/O, optimizer invocation, command-history mutation, automatic replay,
physical trip, or independent BMS protection is implemented. A write whose
outcome is unresolved blocks every new proposal, including protective ones.
Estimated SOC remains labelled and does not become a measured BMS safeguard.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Optional

from .joint_control import (
    JointControlConfig, JointControlResult, JointControlStatus, JointMeasurement,
)


class JointSafetyStatus(str, Enum):
    PASS_THROUGH = "PASS_THROUGH"
    SOC_PROTECTIVE_P_ZERO = "SOC_PROTECTIVE_P_ZERO"
    NO_VALID_COMMAND = "NO_VALID_COMMAND"


@dataclass(frozen=True)
class JointSafetyResult:
    """A proposed command, its priority, and unmodified feedback provenance.

    override=True means ordinary optimizer rate/trust constraints were not
    required for this protective proposal; it does not assert that those
    constraints were actually violated. requires_ack is true for every
    proposed command. NO_VALID_COMMAND has no P/Q and makes no stop claim.
    """
    status: JointSafetyStatus
    p_cmd: Optional[float] = None
    q_cmd: Optional[float] = None
    override: bool = False
    feedback_source: str = "unknown"
    reason: str = ""
    requires_ack: bool = False

    @property
    def ok(self) -> bool:
        """True for a proposal only, never proof of transport/physical action."""
        return self.status in (JointSafetyStatus.PASS_THROUGH,
                               JointSafetyStatus.SOC_PROTECTIVE_P_ZERO)


_NUMERIC_LIMIT = 3e30


def _finite(value: object) -> bool:
    return (type(value) in (int, float) and abs(value) <= _NUMERIC_LIMIT
            and math.isfinite(value))


def _capability(p: object, q: object, c: JointControlConfig) -> bool:
    return (_finite(p) and _finite(q) and c.p_min <= p <= c.p_max
            and c.q_min <= q <= c.q_max and math.hypot(p, q) <= c.s_rated)


def apply_joint_safety(measurement: JointMeasurement,
                       candidate: Optional[JointControlResult],
                       config: JointControlConfig = JointControlConfig(), *,
                       write_unresolved: bool = False) -> JointSafetyResult:
    """Propose a capability-checked command or an explicit SOC P withdrawal.

    measurement.input_valid must attest that its SOC and last-ACK values form
    a trustworthy safety snapshot. Only those fields and feedback provenance
    are consumed; unrelated voltage/loading/model/clock fields do not inhibit
    an otherwise required withdrawal. Config validation likewise covers only
    capability and SOC guards, not optimizer weights or model coefficients.

    Priority: unresolved/invalid safety data -> no command; SOC-forbidden
    direction in old ACK or a legitimate candidate -> explicit P=0 proposal;
    otherwise legitimate candidate -> pass-through; otherwise no command.
    A missing/malformed numerical candidate is unavailable, not authorization
    to fabricate one. It does not block withdrawal of a known unsafe old P.
    Q is retained from a legitimate candidate, otherwise from the old ACK;
    no clipping or implicit reactive action is introduced. Every returned P/Q
    is checked against current capability and the true apparent-power circle.

    Protective proposals intentionally bypass ordinary slew/trust bounds.
    They still require ACK and actual power may decay with actuator inertia.
    Unknown/partial/in-flight outcomes must all set write_unresolved=True;
    only an explicit False permits a new proposal. No external side effects.
    """
    m, c = measurement, config
    source = (m.feedback_source if isinstance(m, JointMeasurement)
              and m.feedback_source in ("measured", "estimated") else "unknown")

    def blocked(reason: str) -> JointSafetyResult:
        return JointSafetyResult(JointSafetyStatus.NO_VALID_COMMAND,
                                 feedback_source=source, reason=reason)

    if write_unresolved is not False:
        return blocked("write outcome is not demonstrably resolved; no new command or replay")
    if not isinstance(m, JointMeasurement) or m.input_valid is not True:
        return blocked("SOC/last-ACK safety snapshot is not explicitly valid")
    if source == "unknown":
        return blocked("feedback provenance must be explicitly measured or estimated")
    if not isinstance(c, JointControlConfig):
        return blocked("safety configuration must be JointControlConfig")
    values = (c.p_min, c.p_max, c.q_min, c.q_max, c.s_rated,
              c.soc_discharge_min, c.soc_charge_max)
    if not all(_finite(x) for x in values):
        return blocked("non-finite or unsupported capability/SOC configuration")
    if not (-.8 <= c.p_min <= 0 < c.p_max <= .8
            and 0 <= c.q_min < c.q_max <= .4 and c.s_rated > 0
            and 0 <= c.soc_discharge_min < c.soc_charge_max <= 1):
        return blocked("invalid capability or SOC guard configuration")
    if not (all(_finite(x) for x in (m.soc, m.p_previous, m.q_previous))
            and 0 <= m.soc <= 1 and -.8 <= m.p_previous <= .8
            and 0 <= m.q_previous <= .4):
        return blocked("SOC or last acknowledged commands are outside validated safety bounds")

    valid_candidate = (isinstance(candidate, JointControlResult)
                       and candidate.status == JointControlStatus.OK
                       and _capability(candidate.p_cmd, candidate.q_cmd, c))
    candidate_p = candidate.p_cmd if valid_candidate else 0.0
    prohibit_discharge = (m.soc <= c.soc_discharge_min
                          and (m.p_previous > 0 or candidate_p > 0))
    prohibit_charge = (m.soc >= c.soc_charge_max
                       and (m.p_previous < 0 or candidate_p < 0))
    if prohibit_discharge or prohibit_charge:
        q = candidate.q_cmd if valid_candidate else m.q_previous
        if not _capability(0.0, q, c):
            return blocked("protective P=0 with retained Q does not satisfy current capability")
        direction = "discharge" if prohibit_discharge else "charge"
        return JointSafetyResult(
            JointSafetyStatus.SOC_PROTECTIVE_P_ZERO, 0.0, q, True, source,
            f"SOC forbids {direction}: propose P=0; ordinary slew/trust limits overridden; ACK still required",
            True,
        )
    if valid_candidate:
        return JointSafetyResult(JointSafetyStatus.PASS_THROUGH,
                                 candidate.p_cmd, candidate.q_cmd, False, source,
                                 "capability/SOC-checked optimizer candidate; ACK still required", True)
    return blocked("no valid optimizer candidate and no SOC-direction withdrawal condition")
