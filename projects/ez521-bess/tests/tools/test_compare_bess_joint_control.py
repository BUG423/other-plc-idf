"""Local proxy/timing/accounting checks, never device/circuit acceptance."""
from dataclasses import replace
import json
import math

import pytest

from tools import compare_bess_joint_control as bench
from ez521_bess.joint_control import JointControlResult, JointControlStatus


def test_original_bess_exponential_step_and_energy_sign():
    x = bench.advance_bess(bench.BessState(), .8, .4, .005)
    p = .8 * (1 - math.exp(-.005 / .1))
    q = .4 * (1 - math.exp(-.005 / .05))
    assert x.p == pytest.approx(p)
    assert x.q == pytest.approx(q)
    assert x.soc == pytest.approx(.6 - .005 * (p * 2 / .95) / 1800)
    discharged = bench.advance_bess(bench.BessState(soc=.1), .8, .4, .005)
    charged = bench.advance_bess(bench.BessState(soc=.9), -.8, .4, .005)
    assert discharged.p == charged.p == 0
    assert discharged.q > 0


def test_separate_ack_delays_and_hard_infeasible_does_not_apply_zero():
    calls = []
    def one_then_infeasible(m, config):
        calls.append(m)
        if len(calls) == 1:
            return JointControlResult(JointControlStatus.OK, .1, .05, 1, .4, 0, 0, 0, "estimated")
        return JointControlResult(JointControlStatus.INFEASIBLE, feedback_source="estimated")
    rows, result = bench.run_proxy(bench.SCENARIOS[0], "joint",
                                  bench.Timing(duration_s=.4), solver=one_then_infeasible)
    by_time = {round(r["t_s"], 6): r for r in rows}
    assert by_time[.035]["p_ack"] == by_time[.035]["q_ack"] == 0
    assert by_time[.04]["p_ack"] == .1 and by_time[.04]["q_ack"] == 0
    assert by_time[.095]["q_ack"] == 0
    assert by_time[.10]["q_ack"] == .05
    assert by_time[.045]["p_ess_true"] > 0 and by_time[.045]["q_ess_true"] == 0
    assert by_time[.105]["q_ess_true"] > 0
    assert len(calls) == 2 and calls[1].p_previous == .1 and calls[1].q_previous == .05
    assert result["failed_candidate_frames"] == result["hard_infeasible_frames"] == 1
    assert result["accepted_candidate_frames"] == 1
    assert rows[-1]["p_ack"] == .1 and rows[-1]["q_ack"] == .05
    assert rows[-1]["p_ess_true"] > 0 and rows[-1]["q_ess_true"] > 0
    assert not result["joint_hard_constraint_violations"]


def test_noise_is_shared_per_fresh_sample_and_match_proxy_estimate():
    case = bench.SCENARIOS[4]
    timing = bench.Timing(duration_s=.4)
    a, _ = bench.run_proxy(case, "legacy", timing, seed=123)
    b, _ = bench.run_proxy(case, "joint", timing, seed=123)
    noise_a = [r["v_held"] - r["v_true"] for r in a if r["fresh_sample"]]
    noise_b = [r["v_held"] - r["v_true"] for r in b if r["fresh_sample"]]
    assert noise_a == noise_b
    assert any(x != 0 for x in noise_a)
    assert all(r["p_ess_true"] == r["p_estimated"] and
               r["q_ess_true"] == r["q_estimated"] for r in a + b)


def test_loops_are_independent_and_candidate_slew_is_bounded():
    case = replace(bench.SCENARIOS[1], start_s=0, end_s=.3)
    timing = bench.Timing(duration_s=.4)
    a, am = bench.run_proxy(case, "legacy", timing)
    b, bm = bench.run_proxy(case, "joint", timing)
    assert len(a) == len(b) == 81 and am["samples"] == bm["samples"] == 2
    assert am["accepted_candidate_frames"] == bm["accepted_candidate_frames"] == 2
    assert a[0]["p_candidate"] == 0
    assert b[0]["p_candidate"] > 0
    assert abs(b[0]["p_candidate"]) <= .160001
    assert abs(b[0]["q_candidate"]) <= .080001
    assert a[40]["v_true"] != b[40]["v_true"]
    assert not bm["joint_hard_constraint_violations"]
    assert bm["evaluation_slew_exceedance_frames"] == 0


def test_lag_mismatch_is_observable_in_proxy_diagnostics():
    case = replace(bench.SCENARIOS[6], start_s=0, end_s=.3)
    _, metrics = bench.run_proxy(case, "joint", bench.Timing(duration_s=.4))
    assert metrics["estimate_p_max_error"] > 0
    assert metrics["estimate_q_max_error"] > 0


def test_fresh_output_and_source_association(tmp_path):
    result = bench.benchmark(tmp_path / "run", case_names=["healthy"],
                             timing=bench.Timing(duration_s=.4))
    assert result["ok"] and not result["device_access"] and not result["network_access"]
    assert result["feedback_source"] == "estimated"
    assert result["cases"][0]["shared_noise_seed"] == bench.SEED
    stored = json.loads((tmp_path / "run/summary.json").read_text())
    assert stored["sources"] == result["sources"]
    assert len(list((tmp_path / "run").glob("*.csv"))) == 2
    with pytest.raises(ValueError, match="fresh output"):
        bench.benchmark(tmp_path / "run", timing=bench.Timing(duration_s=.4))


@pytest.mark.parametrize("timing", [
    bench.Timing(duration_s=.201),
    bench.Timing(p_ack_s=0),
    bench.Timing(q_ack_s=.2),
    bench.Timing(integration_s=float("nan")),
])
def test_invalid_virtual_timing_fails_before_running(timing):
    with pytest.raises(ValueError):
        timing.ticks()


def test_skipped_candidate_uses_elapsed_timestamp_for_rate():
    calls = []
    def skip_middle(m, config):
        calls.append(m)
        if len(calls) == 2:
            return JointControlResult(JointControlStatus.INFEASIBLE, feedback_source="estimated")
        p = 0.0 if len(calls) == 1 else .16
        return JointControlResult(JointControlStatus.OK, p, 0, 1, .4, 0, 0, 0, "estimated")
    _, metrics = bench.run_proxy(bench.SCENARIOS[0], "joint",
                                  bench.Timing(duration_s=.6), solver=skip_middle)
    assert metrics["command_p"]["max_update_step"] == .16
    assert metrics["command_p"]["max_candidate_interval_s"] == .4
    assert metrics["command_p"]["max_update_rate"] == pytest.approx(.4)
    assert metrics["hard_infeasible_frames"] == 1


def test_failed_hold_can_violate_soc_reserve_without_new_invalid_candidate():
    case = replace(bench.SCENARIOS[0], initial_soc=.120001)
    calls = []
    def first_then_fail(m, config):
        calls.append(m)
        if len(calls) > 1:
            return JointControlResult(JointControlStatus.INFEASIBLE, feedback_source="estimated")
        return JointControlResult(JointControlStatus.OK, .16, 0, 1, .4, 0, 0, 0, "estimated")
    _, metrics = bench.run_proxy(case, "joint", bench.Timing(duration_s=.4),
                                  solver=first_then_fail, protect_joint=False)
    assert metrics["candidate_SOC_guard_violation_frames"] == 0
    assert metrics["applied_target_SOC_guard_violation_frames"] > 0
    assert metrics["actual_power_SOC_guard_violation_frames"] > 0
    assert metrics["applied_target_SOC_guard_violation_duration_s"] > 0
    assert metrics["true_SOC_boundary_violations"] == 0  # .12 reserve is not .1 absolute limit.


def test_near_soc_supervisor_proposes_zero_but_waits_for_ack_and_actuator_decay():
    scenario = bench.SCENARIOS[-1]
    rows, metrics = bench.run_proxy(scenario, "joint")
    protective = [r for r in rows if r["safety_status"] == "SOC_PROTECTIVE_P_ZERO"]
    assert protective
    first = protective[0]
    assert first["p_candidate"] == 0 and first["safety_override"] == 1
    assert first["p_ack"] > 0 and first["p_ess_true"] > 0
    by_time = {round(r["t_s"], 6): r for r in rows}
    before = by_time[round(first["t_s"] + .035, 6)]
    after = by_time[round(first["t_s"] + .04, 6)]
    assert before["p_ack"] > 0 and after["p_ack"] == 0
    assert after["p_ess_true"] > 0  # A zero ACK is not instantaneous zero power.
    assert metrics["protective_slew_override_frames"] >= 1
    assert metrics["normal_slew_exceedance_frames"] == 0
    assert metrics["applied_target_SOC_guard_violation_duration_s"] < .3
    assert metrics["actual_power_SOC_guard_violation_duration_s"] > metrics["applied_target_SOC_guard_violation_duration_s"]
    assert not metrics["final"]["ack_SOC_guard_conflict"]
    assert not metrics["joint_hard_constraint_violations"]


def test_counterexample_flag_preserves_unprotected_stale_ack_risk():
    _, metrics = bench.run_proxy(bench.SCENARIOS[-1], "joint", protect_joint=False)
    assert metrics["hard_infeasible_frames"] > 0
    assert metrics["safety_override_frames"] == 0
    assert metrics["final"]["ack_SOC_guard_conflict"]
    assert metrics["applied_target_SOC_guard_violation_duration_s"] > 10
