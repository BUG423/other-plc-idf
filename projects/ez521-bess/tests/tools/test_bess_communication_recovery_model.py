"""Deterministic policy tests, no device/network/production module import."""
from dataclasses import FrozenInstanceError, replace
import pytest
from tools.bess_communication_recovery_model import (Command,Measurement,Outcome,Policy,Readback,
                            RecoveryMachine,State,WriteJournal)


def journal(partial=False, previous=Command(.1,.1)):
    return WriteJournal("old-tx","old-session",7,previous,Command(.3,.2),
                        Outcome.ACKNOWLEDGED if partial else Outcome.UNKNOWN,
                        Outcome.UNKNOWN if partial else Outcome.NOT_SENT,"epoch-A")


def automatic():
    return Policy(True,True,True,True,True,old_sender_isolated=True)


def reconcile(command, *, policy=None, partial=False, epoch="epoch-A"):
    r=RecoveryMachine(policy or automatic(),journal=journal(partial))
    request=r.begin_read_only_reconcile(0)
    assert request.address==28 and request.count==8 and not request.can_write
    assert request.fresh_read_only_connection
    r.observe_command_readback(Readback(command,10,epoch),10)
    return r


def sample(generation=8, received=20, *, epoch="epoch-A", qualified=True,
           values=(.94,1.4,.4,1.2,.6,.1,.1)):
    return Measurement(generation,received,values,epoch,qualified,
                       "measured" if qualified else "unavailable")


def test_clean_read_failure_backoff_then_fresh_measurement_request():
    r=RecoveryMachine()
    r.on_read_failure(0,transport_cleanup_proven=True)
    assert r.state==State.READ_BACKOFF and r.poll(499) is None
    request=r.poll(500)
    assert r.state==State.READING and request.address==0 and request.count==28
    assert not request.can_write and request.fresh_read_only_connection


def test_unproved_socket_disposal_does_not_waive_cleanup():
    r=RecoveryMachine();r.on_read_failure(0)
    assert r.state==State.MANUAL and r.poll(5000) is None


@pytest.mark.parametrize("partial",[False,True])
@pytest.mark.parametrize("value,classification",[
    (Command(.3,.2),"MATCH_ATTEMPT"),(Command(.1,.1),"MATCH_PREVIOUS"),
    (Command(.3,.1),"MATCH_P_ONLY")])
def test_new_old_or_expected_mixed_readback_is_not_an_ACK(partial,value,classification):
    r=reconcile(value,partial=partial)
    old=r.journal
    assert r.classification==classification and r.state==State.WAIT_FRESH
    r.observe_fresh_measurement(sample(),20)
    proposal=r.propose_new_generation(Command(.2,.15),"fresh-computation-8",21)
    assert proposal.generation==8 and not proposal.business_write_performed
    assert proposal.baseline.provenance=="CURRENT_REGISTER_READ_NOT_ACK"
    assert r.journal is old and Outcome.UNKNOWN in (old.p_outcome,old.q_outcome)
    assert proposal.historical_outcome==("PARTIAL" if partial else "UNKNOWN")
    with pytest.raises(ValueError):r.propose_new_generation(Command(.3,.2),"replay",22)


def test_other_current_values_require_ownership_or_restart_investigation():
    r=reconcile(Command(-.2,.3))
    assert r.state==State.MANUAL and r.classification=="OTHER"
    assert r.journal.p_outcome==Outcome.UNKNOWN


def test_default_policy_reads_evidence_but_never_automatically_resumes():
    assert reconcile(Command(.3,.2),policy=Policy()).state==State.MANUAL


@pytest.mark.parametrize("field",[
    "auto_resume_reconciled_absolute","absolute_setpoints",
    "coherent_register_snapshot","exclusive_writer","trusted_epoch_available",
    "old_sender_isolated"])
def test_every_automatic_permission_is_required(field):
    p=replace(automatic(),**{field:False})
    assert reconcile(Command(.3,.2),policy=p).state==State.MANUAL


@pytest.mark.parametrize("epoch",[None,"restarted-epoch-B"])
def test_restart_epoch_never_automatically_adopted(epoch):
    r=reconcile(Command(.3,.2),epoch=epoch)
    assert r.state==State.MANUAL and "new session" in r.reason


def test_zero_after_restart_is_not_proof_old_write_failed():
    j=journal(previous=Command(0,0))
    r=RecoveryMachine(automatic(),journal=j)
    r.begin_read_only_reconcile(0)
    r.observe_command_readback(Readback(Command(0,0),10,"epoch-B"),10)
    assert r.classification=="MATCH_PREVIOUS" and r.state==State.MANUAL
    assert r.journal.p_outcome==Outcome.UNKNOWN


def test_readback_failure_is_bounded_read_only_retry_no_business_write():
    r=RecoveryMachine(automatic(),journal=journal())
    for attempt in range(3):
        now=attempt*1500
        req=r.begin_read_only_reconcile(now);assert not req.can_write
        r.poll(now+1000)
        assert r.journal.p_outcome==Outcome.UNKNOWN
    assert r.state==State.MANUAL and r.read_attempts==3


def test_four_measurements_with_placeholder_tail_do_not_invent_storage_feedback():
    r=reconcile(Command(.3,.2))
    r.observe_fresh_measurement(sample(qualified=False,values=(.94,1.4,.4,1.2,0,0,0)),20)
    assert r.state==State.MANUAL and "SOC/Pess/Qess" in r.reason


def test_model_feedback_must_be_explicitly_qualified_not_arbitrary_estimate():
    r=reconcile(Command(.3,.2))
    r.observe_fresh_measurement(replace(sample(),feedback_source="approved-estimated"),20)
    assert r.state==State.RESUME_NEW_GENERATION


def test_held_generation_never_authorizes_replay():
    r=reconcile(Command(.3,.2))
    r.observe_fresh_measurement(sample(generation=7),20)
    assert r.state==State.WAIT_FRESH
    with pytest.raises(ValueError):r.propose_new_generation(Command(.3,.2),"old",20)


def test_changed_epoch_between_registers_and_measurement_is_manual():
    r=reconcile(Command(.3,.2))
    r.observe_fresh_measurement(sample(epoch="epoch-B"),20)
    assert r.state==State.MANUAL


def test_stale_measurement_or_baseline_never_authorizes_write():
    r=reconcile(Command(.3,.2))
    r.observe_fresh_measurement(sample(received=20),600)
    assert r.state==State.MANUAL


def test_register_readback_cannot_claim_an_ACK():
    r=RecoveryMachine(automatic(),journal=journal());r.begin_read_only_reconcile(0)
    r.observe_command_readback(Readback(Command(.3,.2),10,"epoch-A","ACKNOWLEDGED"),10)
    assert r.state==State.READBACK_RECONCILE and r.baseline is None


def test_out_of_range_readback_never_becomes_baseline():
    r=RecoveryMachine(automatic(),journal=journal());r.begin_read_only_reconcile(0)
    r.observe_command_readback(Readback(Command(42,0),10,"epoch-A"),10)
    assert r.baseline is None and r.journal.p_outcome==Outcome.UNKNOWN


@pytest.mark.parametrize("partial",[False,True])
def test_power_restart_with_retained_unresolved_journal_remains_blocked(partial):
    persisted=journal(partial)
    before=RecoveryMachine(automatic(),journal=persisted)
    after=RecoveryMachine(automatic(),journal=persisted,session_id="reboot-session")
    assert before.state==after.state==State.UNRESOLVED
    assert after.audit==(persisted,) and after.journal.label==persisted.label
    with pytest.raises(ValueError):after.propose_new_generation(Command(0,0),"cold",0)
    with pytest.raises(FrozenInstanceError):persisted.p_outcome=Outcome.ACKNOWLEDGED


def test_lost_or_corrupt_power_fail_journal_does_not_mean_no_old_write():
    r=RecoveryMachine(startup_may_have_unrecorded_write=True)
    assert r.state==State.MANUAL


def test_unknown_is_not_downgraded_to_normal_read_retry():
    r=RecoveryMachine(automatic(),journal=journal(True))
    r.on_read_failure(0,transport_cleanup_proven=True)
    assert r.state==State.UNRESOLVED and r.poll(500) is None


def test_fresh_same_numeric_command_is_new_proposal_not_old_buffer_replay():
    r=reconcile(Command(.3,.2));r.observe_fresh_measurement(sample(),20)
    p=r.propose_new_generation(Command(.3,.2),"real-new-computation",21)
    assert p.command==r.journal.attempted and p.generation>r.journal.generation
    assert p.computation_id=="real-new-computation" and not p.business_write_performed


def test_nonmonotonic_clock_fails_closed():
    r=reconcile(Command(.3,.2))
    with pytest.raises(ValueError):r.observe_fresh_measurement(sample(),9)
    assert r.state==State.MANUAL


def test_manual_hold_cannot_be_cleared_by_a_read_failure_event():
    r=reconcile(Command(-.2,.3))
    r.on_read_failure(20,transport_cleanup_proven=True)
    assert r.state==State.MANUAL
    with pytest.raises(ValueError):r.begin_read_only_reconcile(500)


@pytest.mark.parametrize("kwargs",[
    {"auto_resume_reconciled_absolute":"yes"},{"absolute_setpoints":1},
    {"max_reconcile_attempts":0},{"read_timeout_ms":-1}])
def test_truthy_or_unbounded_policy_is_not_authorization(kwargs):
    with pytest.raises(ValueError):Policy(**kwargs)


def test_inflight_readback_failure_clears_deadline_and_retries_after_backoff():
    r=RecoveryMachine(automatic(),journal=journal(True))
    old=r.journal
    first=r.begin_read_only_reconcile(0)
    assert first.address==28 and r.deadline_ms==1000
    r.on_read_failure(10,transport_cleanup_proven=True)
    assert r.state==State.UNRESOLVED and r.deadline_ms is None
    assert r.baseline is None and r.measurement is None
    assert r.journal is old and r.journal.label=="PARTIAL"
    assert r.begin_read_only_reconcile(509) is None
    retry=r.begin_read_only_reconcile(510)
    assert retry.address==28 and retry.count==8 and not retry.can_write
    assert r.read_attempts==2 and r.deadline_ms==1510
    r.observe_command_readback(Readback(Command(.3,.2),520,"epoch-A"),520)
    r.observe_fresh_measurement(sample(received=530),530)
    assert r.state==State.RESUME_NEW_GENERATION and r.journal is old


def test_read_failure_discards_prior_current_state_and_measurement_evidence():
    r=reconcile(Command(.3,.2));r.observe_fresh_measurement(sample(),20)
    assert r.baseline is not None and r.measurement is not None
    r.on_read_failure(30,transport_cleanup_proven=True)
    assert r.state==State.UNRESOLVED and r.baseline is None and r.measurement is None


def test_fresh_read_connection_does_not_prove_old_sender_isolation():
    policy=Policy(True,True,True,True,True)
    assert not policy.old_sender_isolated
    r=RecoveryMachine(policy,journal=journal())
    request=r.begin_read_only_reconcile(0)
    assert request.fresh_read_only_connection
    r.observe_command_readback(Readback(Command(.3,.2),10,"epoch-A"),10)
    assert r.state==State.MANUAL
    assert r.journal.p_outcome==Outcome.UNKNOWN
    with pytest.raises(ValueError):r.observe_fresh_measurement(sample(),20)
