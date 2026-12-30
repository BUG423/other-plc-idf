"""Independent SOC withdrawal proposals: no transport or physical-stop claim."""
from dataclasses import replace
import math

import pytest

from ez521_bess.joint_control import (
    JointControlConfig as Config, JointMeasurement as Measurement,
    JointControlResult as Candidate, JointControlStatus as SolverStatus,
    solve_joint_pq,
)
from ez521_bess.joint_safety import (
    JointSafetyStatus as Status, apply_joint_safety,
)


def frame(**values):
    fields = dict(v=1., p_line=.5, q_line=.2, loading=.5, soc=.6,
                  p_feedback=0., q_feedback=0., p_previous=0., q_previous=0.,
                  dt_s=.2, feedback_source='measured')
    fields.update(values)
    return Measurement(**fields)


def candidate(p=.1,q=.05,**values):
    return Candidate(SolverStatus.OK,p_cmd=p,q_cmd=q,**values)


@pytest.mark.parametrize('soc,old_p',[(.12,.48),(.1199,.48),(.88,-.48),(.9001,-.48)])
def test_soc_boundary_withdraws_old_ack_when_optimizer_is_infeasible(soc,old_p):
    m=frame(soc=soc,p_previous=old_p,q_previous=.2,p_feedback=old_p,q_feedback=.2)
    qp=solve_joint_pq(m)
    assert qp.status==SolverStatus.INFEASIBLE
    r=apply_joint_safety(m,qp)
    assert r.status==Status.SOC_PROTECTIVE_P_ZERO and r.ok
    assert r.p_cmd==0 and r.q_cmd==.2 and r.override and r.requires_ack
    assert abs(r.p_cmd-old_p) > Config().p_rate*m.dt_s
    assert 'overridden' in r.reason and 'ACK' in r.reason
    assert m.p_previous==old_p  # proposal never mutates acknowledged history


@pytest.mark.parametrize('soc,p',[(.12,.2),(.88,-.2)])
def test_soc_forbidden_new_candidate_is_withdrawn_even_if_old_ack_is_zero(soc,p):
    r=apply_joint_safety(frame(soc=soc),candidate(p,.12))
    assert r.status==Status.SOC_PROTECTIVE_P_ZERO and r.p_cmd==0 and r.q_cmd==.12


@pytest.mark.parametrize('unresolved',[True,None,1,'unknown','partial','in_flight'])
def test_unresolved_write_blocks_every_proposal_including_protection(unresolved):
    r=apply_joint_safety(frame(soc=.1,p_previous=.48),candidate(.3,.1),write_unresolved=unresolved)
    assert r.status==Status.NO_VALID_COMMAND and not r.ok
    assert r.p_cmd is r.q_cmd is None and not r.requires_ack and not r.override


@pytest.mark.parametrize('soc,old_p',[(.1,.4),(.9,-.4)])
def test_absent_solver_result_can_still_withdraw_known_soc_forbidden_old_p(soc,old_p):
    r=apply_joint_safety(frame(soc=soc,p_previous=old_p,q_previous=.17),None)
    assert r.status==Status.SOC_PROTECTIVE_P_ZERO and r.p_cmd==0 and r.q_cmd==.17


@pytest.mark.parametrize('p,q',[(.2,.1),(-.2,.15),(0,0)])
def test_normal_candidate_passes_without_override(p,q):
    m=frame();c=candidate(p,q);r=apply_joint_safety(m,c)
    assert r.status==Status.PASS_THROUGH and r.ok and not r.override
    assert r.p_cmd==p and r.q_cmd==q and r.requires_ack
    assert m.p_previous==m.q_previous==0


@pytest.mark.parametrize('soc,p',[(.1,-.2),(.9,.2)])
def test_opposite_soc_recovery_direction_is_allowed(soc,p):
    r=apply_joint_safety(frame(soc=soc),candidate(p,.1))
    assert r.status==Status.PASS_THROUGH and r.p_cmd==p


def test_estimated_soc_remains_labelled_without_physical_stop_claim():
    r=apply_joint_safety(frame(soc=.1,p_previous=.4,feedback_source='estimated'),None)
    assert r.ok and r.feedback_source=='estimated'
    assert r.requires_ack and 'propose' in r.reason


@pytest.mark.parametrize('data',[
    {'soc':math.nan},{'soc':math.inf},{'soc':-.1},{'soc':1.1},
    {'p_previous':math.nan},{'p_previous':.81},{'q_previous':-.1},
    {'q_previous':.41},{'input_valid':False},{'feedback_source':'unknown'},
    {'soc':'0.1'},{'soc':10**1000},
])
def test_invalid_safety_snapshot_never_creates_a_command(data):
    values={'soc':.1,'p_previous':.4};values.update(data)
    r=apply_joint_safety(frame(**values),candidate())
    assert r.status==Status.NO_VALID_COMMAND and r.p_cmd is r.q_cmd is None


@pytest.mark.parametrize('values',[
    {'p_max':.9},{'p_min':-.9},{'q_min':-.1},{'q_max':.41},
    {'s_rated':0},{'s_rated':math.nan},{'soc_discharge_min':.9},
    {'soc_charge_max':1.1},
])
def test_invalid_capability_configuration_does_not_protect_with_unvalidated_values(values):
    r=apply_joint_safety(frame(soc=.1,p_previous=.4),None,replace(Config(),**values))
    assert r.status==Status.NO_VALID_COMMAND and r.p_cmd is r.q_cmd is None


@pytest.mark.parametrize('bad',[
    candidate(math.nan,.1),candidate(.2,math.inf),candidate(.9,.1),candidate(.1,-.1),
    Candidate(SolverStatus.INFEASIBLE),None,
])
def test_invalid_candidate_has_no_implicit_zero_when_no_soc_withdrawal_needed(bad):
    r=apply_joint_safety(frame(),bad)
    assert r.status==Status.NO_VALID_COMMAND and r.p_cmd is r.q_cmd is None


@pytest.mark.parametrize('bad',[
    candidate(math.nan,.1),candidate(.2,math.inf),candidate(.9,.1),
    Candidate(SolverStatus.INFEASIBLE),None,
])
def test_invalid_solver_candidate_does_not_block_known_old_p_withdrawal(bad):
    r=apply_joint_safety(frame(soc=.1,p_previous=.4,q_previous=.18),bad)
    assert r.status==Status.SOC_PROTECTIVE_P_ZERO and r.p_cmd==0 and r.q_cmd==.18


def test_q_selection_is_explicit_and_never_clipped_to_a_new_action():
    m=frame(soc=.1,p_previous=.4,q_previous=.3)
    c=replace(Config(),s_rated=.2)
    r=apply_joint_safety(m,None,c)
    assert r.status==Status.NO_VALID_COMMAND  # P0,Q.3 would violate S.2
    r=apply_joint_safety(m,candidate(.05,.1),c)
    assert r.status==Status.SOC_PROTECTIVE_P_ZERO and r.q_cmd==.1


def test_safety_is_independent_of_unused_model_clock_and_optimizer_weights():
    m=frame(soc=.1,p_previous=.4,v=math.nan,dt_s=0)
    c=replace(Config(),w_effort=0,voltage_scale=0,s_vp=math.nan)
    r=apply_joint_safety(m,None,c)
    assert r.status==Status.SOC_PROTECTIVE_P_ZERO and r.p_cmd==0
    # Caller still explicitly attests SOC/lastACK safety data are valid.


def test_no_candidate_is_not_a_withdrawal_or_a_physical_stop():
    m=frame(p_previous=.3,q_previous=.1)
    r=apply_joint_safety(m,Candidate(SolverStatus.INFEASIBLE))
    assert not r.ok and r.p_cmd is None and r.q_cmd is None
    assert m.p_previous==.3 and m.q_previous==.1
