"""Pure host recovery-policy prototype, not a PLC/Modbus implementation.

No network, file, device, timers or controller invocation occur in this module.
Commands use this study's pu bounds only. A read-back is evidence of currently
held registers, never proof of an old write ACK or physical actuator action.
Every returned operation is a proposal for a future separately checked runner.
"""
from dataclasses import dataclass
from enum import Enum
import math


class State(str, Enum):
    READING = "READING"
    READ_BACKOFF = "READ_BACKOFF"
    UNRESOLVED = "UNRESOLVED"
    READBACK_RECONCILE = "READBACK_RECONCILE"
    WAIT_FRESH = "WAIT_FRESH"
    RESUME_NEW_GENERATION = "RESUME_NEW_GENERATION"
    MANUAL = "MANUAL"


class Outcome(str, Enum):
    NOT_SENT = "NOT_SENT"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class Command:
    p: float
    q: float

    def valid(self):
        return (all(type(v) in (int, float) and math.isfinite(v) for v in (self.p, self.q))
                and -.8 <= self.p <= .8 and 0 <= self.q <= .4
                and math.hypot(self.p, self.q) <= 1)


@dataclass(frozen=True)
class WriteJournal:
    """Immutable old transaction. Even MATCH_ATTEMPT never changes outcomes.

    Epoch is external trusted evidence if available; standard Modbus has no
    boot/session epoch. Neither journal durability nor atomic power-loss save
    is established by this in-memory prototype.
    """
    attempt_id: str
    session_id: str
    generation: int
    previous: Command
    attempted: Command
    p_outcome: Outcome
    q_outcome: Outcome
    epoch: str | None

    def __post_init__(self):
        if (not self.attempt_id or not self.session_id or self.generation <= 0
                or not self.previous.valid() or not self.attempted.valid()):
            raise ValueError("invalid retained transaction evidence")
        if Outcome.UNKNOWN not in (self.p_outcome, self.q_outcome):
            raise ValueError("this journal requires a genuinely unresolved outcome")

    @property
    def label(self):
        return "PARTIAL" if self.p_outcome == Outcome.ACKNOWLEDGED else "UNKNOWN"


@dataclass(frozen=True)
class Policy:
    """All automatic command-reconciliation permissions default to false.

    absolute_setpoints: documented command registers are absolute settings,
    not pulses/counters/start actions. That is conditional setpoint idempotence,
    not a promise of repeated physical behavior or paired-write atomicity.
    coherent_register_snapshot and exclusive_writer require real integration
    evidence; a single FC03 packet alone proves neither.
    old_sender_isolated requires independent proof that the old SEND/socket
    cannot complete or transmit later. A new read-only connection proves no
    such isolation and cannot supply this permission implicitly.
    """
    auto_resume_reconciled_absolute: bool = False
    absolute_setpoints: bool = False
    coherent_register_snapshot: bool = False
    exclusive_writer: bool = False
    trusted_epoch_available: bool = False
    old_sender_isolated: bool = False
    backoff_ms: int = 500
    read_timeout_ms: int = 1000
    max_reconcile_attempts: int = 3
    measurement_age_ms: int = 100
    baseline_age_ms: int = 500

    def __post_init__(self):
        permissions=(self.auto_resume_reconciled_absolute,self.absolute_setpoints,
                     self.coherent_register_snapshot,self.exclusive_writer,
                     self.trusted_epoch_available,self.old_sender_isolated)
        limits=(self.backoff_ms,self.read_timeout_ms,self.max_reconcile_attempts,
                self.measurement_age_ms,self.baseline_age_ms)
        if any(type(v) is not bool for v in permissions):
            raise ValueError("recovery permissions must be explicit booleans")
        if any(type(v) is not int or v <= 0 for v in limits):
            raise ValueError("recovery deadlines/attempt limits must be positive integers")


@dataclass(frozen=True)
class ReadRequest:
    address: int
    count: int
    purpose: str
    fresh_read_only_connection: bool = True
    can_write: bool = False


@dataclass(frozen=True)
class Readback:
    command: Command
    observed_ms: int
    epoch: str | None
    provenance: str = "CURRENT_REGISTER_READ_NOT_ACK"


@dataclass(frozen=True)
class Measurement:
    generation: int
    received_ms: int
    values: tuple  # V, Pline, Qline, loading, SOC, Pess, Qess
    epoch: str | None
    storage_feedback_qualified: bool = False
    feedback_source: str = "unavailable"

    def valid(self):
        if self.generation <= 0 or len(self.values) != 7:
            return False
        limits = ((.5,1.5),(-2.5,2.5),(-2.5,2.5),(0,2),(0,1),(-1,1),(-1,1))
        return all(type(v) in (int,float) and math.isfinite(v) and lo <= v <= hi
                   for v,(lo,hi) in zip(self.values,limits))


@dataclass(frozen=True)
class NewControlProposal:
    """New computation evidence only; no FC16 transmission or ACK occurs."""
    generation: int
    computation_id: str
    command: Command
    baseline: Readback
    old_attempt_id: str | None
    historical_outcome: str | None
    business_write_performed: bool = False


class RecoveryMachine:
    """One caller-serialized recovery session with explicit monotonic ms.

    A clean read retry can resume reads. Unknown writes stay in the journal;
    an independently qualified present-state baseline can optionally authorize
    a NEW generation. It never sends the old attempted buffer again. Concrete
    HAL socket disposal, register read coherence, target identity and command
    ownership must be established outside this prototype.
    """
    def __init__(self, policy=Policy(), *, journal=None, session_id="session-1",
                 startup_may_have_unrecorded_write=False):
        self.policy, self.journal, self.session_id = policy, journal, session_id
        self.audit = (() if journal is None else (journal,))
        self.state = State.UNRESOLVED if journal else State.READING
        if startup_may_have_unrecorded_write:
            self.state = State.MANUAL
        self.reason = "retained transaction requires read-only reconciliation" if journal else "read lane ready"
        self.last_ms = -1
        self.retry_at_ms = 0
        self.deadline_ms = None
        self.read_attempts = 0
        self.baseline = None
        self.measurement = None
        self.classification = None
        self.issued_generations = set()

    def _clock(self, now):
        if type(now) is not int or now < 0 or now < self.last_ms:
            self._manual("invalid/nonmonotonic caller clock")
            raise ValueError(self.reason)
        self.last_ms = now

    def _manual(self, reason):
        self.state, self.reason = State.MANUAL, reason

    def on_read_failure(self, now, *, transport_cleanup_proven=False):
        """Read failure cannot erase a journal or waive old socket cleanup."""
        self._clock(now)
        if self.state == State.MANUAL:
            return  # A read event is not an operator-created new session.
        if self.journal:
            # A failed in-flight reconciliation must retire its local request
            # window. Otherwise a stale deadline prevents another begin while
            # UNRESOLVED is not a state whose poll can expire that deadline.
            # Discard present-state/fresh-input evidence, never the old journal.
            self.deadline_ms = None
            self.baseline = None
            self.measurement = None
            self.retry_at_ms = now + self.policy.backoff_ms
            self.state, self.reason = State.UNRESOLVED, "old write unresolved; read-only retry after backoff"
        elif transport_cleanup_proven is not True:
            self._manual("old transport/retained FB disposal not proven")
        else:
            self.state = State.READ_BACKOFF
            self.retry_at_ms = now + self.policy.backoff_ms
            self.reason = "bounded clean read-side backoff"

    def poll(self, now):
        """Return only FC03 requests, never a replay or business write."""
        self._clock(now)
        if self.state == State.READ_BACKOFF and now >= self.retry_at_ms:
            self.state = State.READING
            return ReadRequest(0,28,"fresh measurement after clean read failure")
        if (self.state == State.READBACK_RECONCILE and self.deadline_ms is not None
                and now >= self.deadline_ms):
            self.reconcile_failed(now)
        return None

    def begin_read_only_reconcile(self, now):
        """New read-only connection; FC03 28/count8 is no FC16/ACK claim."""
        self._clock(now)
        if self.state not in (State.UNRESOLVED,State.READBACK_RECONCILE):
            raise ValueError("not in an unresolved reconciliation session")
        if self.deadline_ms is not None or now < self.retry_at_ms:
            return None
        if self.read_attempts >= self.policy.max_reconcile_attempts:
            self._manual("bounded reconciliation attempts exhausted")
            return None
        self.read_attempts += 1
        self.deadline_ms = now + self.policy.read_timeout_ms
        self.state = State.READBACK_RECONCILE
        return ReadRequest(28,8,"current P/Q command registers; old ACK unknown")

    def reconcile_failed(self, now):
        self._clock(now)
        if self.state != State.READBACK_RECONCILE:
            raise ValueError("no reconciliation request")
        self.deadline_ms = None
        if self.read_attempts >= self.policy.max_reconcile_attempts:
            self._manual("command readback failed; no recovery baseline")
        else:
            self.retry_at_ms = now + self.policy.backoff_ms
            self.reason = "read-only reconciliation failed; bounded retry only"

    def observe_command_readback(self, rb, now):
        self._clock(now)
        if self.state != State.READBACK_RECONCILE or self.deadline_ms is None:
            raise ValueError("readback without an outstanding FC03")
        if (now >= self.deadline_ms or type(rb.observed_ms) is not int or rb.observed_ms < 0
                or rb.observed_ms > now
                or now-rb.observed_ms > self.policy.baseline_age_ms
                or not rb.command.valid() or rb.provenance != "CURRENT_REGISTER_READ_NOT_ACK"):
            self.reconcile_failed(now)
            return
        self.deadline_ms = None
        self.baseline = rb  # Current-state evidence, never acknowledged_p/q.
        j = self.journal
        if rb.command == j.attempted:
            self.classification = "MATCH_ATTEMPT"
        elif rb.command == j.previous:
            self.classification = "MATCH_PREVIOUS"
        elif rb.command == Command(j.attempted.p,j.previous.q):
            self.classification = "MATCH_P_ONLY"
        else:
            self.classification = "OTHER"
        if self.classification == "OTHER":
            self._manual("unexpected current settings: ownership/reset/history uncertain")
            return
        p = self.policy
        if not all((p.auto_resume_reconciled_absolute,p.absolute_setpoints,
                    p.coherent_register_snapshot,p.exclusive_writer,p.trusted_epoch_available,
                    p.old_sender_isolated)):
            self._manual("automatic new-generation permissions/evidence incomplete")
        elif not j.epoch or rb.epoch != j.epoch:
            self._manual("server restart/epoch uncertain: operator must establish a new session")
        else:
            self.state, self.reason = State.WAIT_FRESH, "current register baseline known; old ACK still unknown"

    def observe_fresh_measurement(self, measurement, now):
        """Four grid values alone cannot recover the original seven-input core."""
        self._clock(now)
        if self.state != State.WAIT_FRESH:
            raise ValueError("no accepted reconciliation baseline")
        j, rb, m = self.journal, self.baseline, measurement
        if not m.valid() or m.generation <= j.generation:
            self.reason = "invalid/held old generation; wait for fresh qualified FC03"
            return
        if (m.received_ms <= rb.observed_ms or m.received_ms > now
                or now-m.received_ms > self.policy.measurement_age_ms
                or now-rb.observed_ms > self.policy.baseline_age_ms):
            self._manual("stale/misaligned readback or measurement evidence")
        elif m.epoch != rb.epoch:
            self._manual("epoch changed while qualifying new measurement")
        elif m.storage_feedback_qualified is not True or m.feedback_source not in ("measured","approved-estimated"):
            self._manual("four grid quantities do not qualify SOC/Pess/Qess; no fabricated fallback")
        else:
            self.measurement = m
            self.state, self.reason = State.RESUME_NEW_GENERATION, "new controller calculation may be proposed"

    def propose_new_generation(self, command, computation_id, now):
        """One fresh computation proposal, not automatic resend of old bytes.

        The returned command may numerically equal an old setpoint; its proof
        is a fresh controller generation and computation identity, not equality.
        This prototype does not calculate P/Q or transmit any write.
        """
        self._clock(now)
        if self.state != State.RESUME_NEW_GENERATION:
            raise ValueError("fresh computation not authorized")
        m, j = self.measurement, self.journal
        if (not computation_id or not command.valid() or m.generation in self.issued_generations
                or now-m.received_ms > self.policy.measurement_age_ms):
            raise ValueError("invalid/stale/repeated proposal")
        self.issued_generations.add(m.generation)
        proposal = NewControlProposal(m.generation,computation_id,command,self.baseline,
                                      j.attempt_id,j.label)
        self.state = State.WAIT_FRESH
        self.reason = "proposal returned; actual write/ACK lifecycle is not implemented"
        return proposal
