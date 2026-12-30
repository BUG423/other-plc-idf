"""Convex-candidate invariants and independent optimality checks; no hardware.

The certificate recomputes the true hinge gradient and hard constraints without
calling solver internals. Convexity plus a nonnegative-multiplier KKT witness
certifies global optimality to the stated floating-point tolerance. A separate
bounded grid supplies feasible comparison points; neither test relies on SciPy.
"""
from dataclasses import replace
import math
import random

import pytest

from ez521_bess.joint_control import (
    JointControlConfig as Config, JointMeasurement as Measurement,
    JointControlStatus as Status, solve_joint_pq,
)


def frame(**values):
    base = dict(v=1.0, p_line=.5, q_line=.2, loading=.5, soc=.6,
                p_feedback=0.0, q_feedback=0.0, p_previous=0.0,
                q_previous=0.0, dt_s=.2)
    base.update(values)
    return Measurement(**base)


def hard_constraints(m, c):
    pl = max(c.p_min, m.p_previous-c.p_rate*m.dt_s, m.p_feedback-c.p_trust)
    pu = min(c.p_max, m.p_previous+c.p_rate*m.dt_s, m.p_feedback+c.p_trust)
    ql = max(c.q_min, m.q_previous-c.q_rate*m.dt_s, m.q_feedback-c.q_trust)
    qu = min(c.q_max, m.q_previous+c.q_rate*m.dt_s, m.q_feedback+c.q_trust)
    if m.soc <= c.soc_discharge_min:
        pu = min(pu, 0)
    if m.soc >= c.soc_charge_max:
        pl = max(pl, 0)
    constraints = [(1,0,pu),(-1,0,-pl),(0,1,qu),(0,-1,-ql)]
    constraints += [(math.cos(k*math.pi/4), math.sin(k*math.pi/4),
                     c.s_rated*math.cos(math.pi/8)) for k in range(8)]
    return (pl,pu,ql,qu), constraints


def independent_cost_gradient(p, q, m, c):
    d = m.p_line**2 + m.q_line**2
    ap, aq = c.s_vp, c.s_vq
    gp = -m.loading*c.k_p*m.p_line/d if d > c.power_epsilon else 0
    gq = -m.loading*c.k_q*m.q_line/d if d > c.power_epsilon else 0
    v = m.v + ap*(p-m.p_feedback) + aq*(q-m.q_feedback)
    loading = m.loading + gp*(p-m.p_feedback) + gq*(q-m.q_feedback)
    ev = min(0, v-c.v_min) + max(0, v-c.v_max)
    el = max(0, loading-c.loading_target)
    cost = (c.w_voltage*(ev/c.voltage_scale)**2
            + c.w_loading*(el/c.loading_scale)**2
            + c.w_effort*((p/c.p_max)**2+(q/c.q_max)**2)
            + c.w_slew*(((p-m.p_previous)/c.p_max)**2
                        + ((q-m.q_previous)/c.q_max)**2))
    grad = (2*c.w_voltage*ev*ap/c.voltage_scale**2
            + 2*c.w_loading*el*gp/c.loading_scale**2
            + 2*c.w_effort*p/c.p_max**2
            + 2*c.w_slew*(p-m.p_previous)/c.p_max**2,
            2*c.w_voltage*ev*aq/c.voltage_scale**2
            + 2*c.w_loading*el*gq/c.loading_scale**2
            + 2*c.w_effort*q/c.q_max**2
            + 2*c.w_slew*(q-m.q_previous)/c.q_max**2)
    return cost, grad, v, loading


def check_kkt(m, c, result):
    assert result.ok, result
    p, q = result.p_cmd, result.q_cmd
    bounds, constraints = hard_constraints(m,c)
    assert all(a*p+b*q <= rhs+c.feasibility_tolerance for a,b,rhs in constraints)
    assert math.hypot(p,q) <= c.s_rated+4*c.feasibility_tolerance
    cost, gradient, v, loading = independent_cost_gradient(p,q,m,c)
    assert result.objective == pytest.approx(cost, rel=2e-10, abs=2e-10)
    assert result.predicted_v == pytest.approx(v, abs=1e-12)
    assert result.predicted_loading == pytest.approx(loading, abs=1e-12)
    active = [(a,b) for a,b,rhs in constraints if abs(a*p+b*q-rhs) <= 5e-5]
    gx, gy = gradient
    tolerance = 3e-4*max(1, math.hypot(gx,gy))
    if math.hypot(gx,gy) <= tolerance:
        return
    for a,b in active:
        lam = -(gx*a+gy*b)/(a*a+b*b)
        if lam >= -1e-7 and math.hypot(gx+lam*a, gy+lam*b) <= tolerance:
            return
    for i,(a,b) in enumerate(active):
        for d,e in active[i+1:]:
            determinant = a*e-b*d
            if abs(determinant)<1e-12:
                continue
            l1=(-gx*e+d*gy)/determinant
            l2=(-a*gy+b*gx)/determinant
            if min(l1,l2)>=-1e-7 and math.hypot(gx+l1*a+l2*d,gy+l1*b+l2*e)<=tolerance:
                return
    pytest.fail(f'No convex KKT witness: {result}, grad={gradient}, active={active}, bounds={bounds}')


def test_healthy_grid_has_zero_candidate_and_does_not_raise_loading_to_target():
    result = solve_joint_pq(frame())
    assert result.ok and result.p_cmd == 0 and result.q_cmd == 0
    assert result.objective == 0 and result.predicted_loading == .5
    assert result.loading_violation == result.voltage_violation == 0
    assert 0 < result.candidate_count <= 666


def test_joint_low_voltage_overload_starts_p_and_q_together_with_bounded_slew():
    m = frame(v=.8870623427, p_line=1.9578836876, q_line=.2789434264, loading=1.6398096406)
    result = solve_joint_pq(m)
    assert result.ok and result.p_cmd>0 and result.q_cmd>0
    assert result.p_cmd == pytest.approx(.16)
    assert result.q_cmd == pytest.approx(.08)
    assert result.voltage_violation>0 and result.loading_violation>0
    check_kkt(m, Config(), result)


@pytest.mark.parametrize('sign',[-1,1])
def test_forward_and_reverse_overload_use_active_power_in_appropriate_direction(sign):
    m=frame(p_line=sign*1.2,loading=1.1)
    result=solve_joint_pq(m)
    assert result.ok and sign*result.p_cmd>0
    check_kkt(m,Config(),result)


@pytest.mark.parametrize('soc,pline,forbidden',[(.12,1.2,1),(.1,1.2,1),(.88,-1.2,-1),(.9,-1.2,-1)])
def test_soc_guards_are_hard(soc,pline,forbidden):
    m=frame(soc=soc,p_line=pline,loading=1.2)
    result=solve_joint_pq(m)
    assert result.ok and forbidden*result.p_cmd <= 0
    check_kkt(m,Config(),result)


@pytest.mark.parametrize('m,c',[
    (frame(soc=.1,p_previous=.5,p_feedback=.5,dt_s=.1),Config()),
    (frame(p_feedback=.6,dt_s=.01),Config()),
    (frame(p_feedback=.5,p_previous=.5,dt_s=.01),replace(Config(),s_rated=.02)),
])
def test_infeasible_domain_never_relaxes_constraints_or_returns_implicit_zero(m,c):
    result=solve_joint_pq(m,c)
    assert result.status==Status.INFEASIBLE
    assert result.p_cmd is None and result.q_cmd is None and not result.ok


def test_zero_rate_and_trust_can_hold_an_exact_setpoint():
    m=frame(p_previous=.2,q_previous=.1,p_feedback=.2,q_feedback=.1)
    c=replace(Config(),p_rate=0,q_rate=0,p_trust=0,q_trust=0)
    r=solve_joint_pq(m,c)
    assert r.ok and r.p_cmd==.2 and r.q_cmd==.1
    check_kkt(m,c,r)


def test_conservative_octagon_respects_circle_when_rating_binds():
    m=frame(v=.8,p_line=1,q_line=1,loading=1.5,dt_s=1)
    c=replace(Config(),s_rated=.2,p_trust=.8,q_trust=.4)
    r=solve_joint_pq(m,c)
    check_kkt(m,c,r)
    assert math.hypot(r.p_cmd,r.q_cmd) <= .2+1e-6


def test_estimated_feedback_stays_labelled_and_solve_does_not_commit_commands():
    m=frame(v=.9,feedback_source='estimated')
    r1=solve_joint_pq(m);r2=solve_joint_pq(m)
    assert r1==r2 and r1.feedback_source=='estimated'
    assert m.p_previous==m.q_previous==0


@pytest.mark.parametrize('values',[
    {'v':float('nan')},{'q_line':float('inf')},{'loading':2.1},
    {'soc':-.01},{'p_feedback':1.1},{'p_previous':.81},{'q_previous':-.1},
    {'dt_s':0},{'dt_s':10.1},{'input_valid':False},{'feedback_source':'unknown'},
    {'v':'1.0'},{'dt_s':True},{'v':10**1000},
])
def test_invalid_measurements_fail_without_sendable_values(values):
    r=solve_joint_pq(frame(**values))
    assert r.status==Status.INVALID_INPUT and r.p_cmd is r.q_cmd is None


@pytest.mark.parametrize('values',[
    {'voltage_scale':0},{'w_effort':0},{'w_slew':0},{'w_voltage':-1},
    {'q_min':-.1},{'p_max':.81},{'soc_discharge_min':.9},
    {'s_vp':float('nan')},{'p_rate':-1},{'power_epsilon':0},
])
def test_invalid_configuration_has_no_candidate(values):
    r=solve_joint_pq(frame(),replace(Config(),**values))
    assert r.status==Status.INVALID_INPUT and r.p_cmd is r.q_cmd is None


def test_zero_power_loading_zero_uses_voltage_only_but_inconsistent_loading_rejected():
    r=solve_joint_pq(frame(v=.9,p_line=0,q_line=0,loading=0))
    assert r.ok and r.q_cmd>0 and r.predicted_loading==0
    r=solve_joint_pq(frame(p_line=0,q_line=0,loading=.1))
    assert r.status==Status.INVALID_INPUT and r.p_cmd is None


def test_extreme_legal_scale_fails_numerically_without_publishing_commands():
    r=solve_joint_pq(frame(v=.9),replace(Config(),voltage_scale=1e-30))
    assert r.status==Status.SOLVER_FAILURE and r.p_cmd is r.q_cmd is None


def test_transition_across_voltage_band_is_continuous_without_mode_kick():
    lower=solve_joint_pq(frame(v=.95-1e-6))
    upper=solve_joint_pq(frame(v=.95+1e-6))
    assert lower.ok and upper.ok
    assert abs(lower.p_cmd-upper.p_cmd)+abs(lower.q_cmd-upper.q_cmd)<1e-4


def test_independent_grid_points_do_not_outperform_solver():
    m=frame(v=.92,p_line=1.2,q_line=.4,loading=1.2)
    c=replace(Config(),p_trust=.5,q_trust=.4)
    r=solve_joint_pq(m,c)
    check_kkt(m,c,r)
    (pl,pu,ql,qu),constraints=hard_constraints(m,c)
    for i in range(61):
        p=pl+(pu-pl)*i/60
        for j in range(61):
            q=ql+(qu-ql)*j/60
            if all(a*p+b*q<=rhs+1e-12 for a,b,rhs in constraints):
                cost,_,_,_=independent_cost_gradient(p,q,m,c)
                assert r.objective<=cost+1e-8


@pytest.mark.parametrize('seed',range(40))
def test_random_valid_case_has_independent_convex_global_optimality_certificate(seed):
    rng=random.Random(seed)
    pf=rng.uniform(-.2,.2);qf=rng.uniform(0,.15)
    m=frame(v=rng.uniform(.85,1.12),p_line=rng.choice((-1,1))*rng.uniform(.3,1.8),
            q_line=rng.uniform(-.4,.8),loading=rng.uniform(.3,1.7),soc=rng.uniform(.2,.8),
            p_feedback=pf,q_feedback=qf,p_previous=pf,q_previous=qf,dt_s=rng.uniform(.1,.5))
    c=replace(Config(),s_vp=rng.uniform(.04,.25),s_vq=rng.uniform(.04,.25),
              k_p=rng.uniform(.5,1.5),k_q=rng.uniform(.5,1.5),s_rated=rng.uniform(.5,1))
    check_kkt(m,c,solve_joint_pq(m,c))
