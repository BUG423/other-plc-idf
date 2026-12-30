#!/usr/bin/env python3
"""Reproducible LOCAL proxy closed loops: original supervisor vs joint P/Q.

No socket, USB, GUI, device command or MATLAB is used. This is NOT a complete
SLX/electrical solver: a local linear feeder, chart58-equation BESS dynamics
and explicit asynchronous command delays form the documented proxy plant.
Both controllers see the same sample times, noise samples and estimated-state
feedback. Legacy control executes at5ms with held grid samples; the candidate
solves only at fresh200ms samples. A candidate never becomes an ACK implicitly.

The CLI writes CSV/JSON only under a fresh output directory. Its finite host
runtime and Python solve timing do not certify PLC timing or physical stability.
"""
from __future__ import annotations
# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()


import argparse
import csv
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
for import_root in (ROOT, ROOT / "python"):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))
from ez521_bess.joint_control import (
    JointControlConfig, JointMeasurement, JointControlResult,
    JointControlStatus, solve_joint_pq,
)
from ez521_bess.joint_safety import apply_joint_safety
from tools.test_bess_simulator_live import load_controller

SCHEMA = "plcidf.bess-joint-proxy-benchmark.v1"
SEED = 20261203
PROFILES = {
    "balanced-default": JointControlConfig(),
    "voltage-weight-10": replace(JointControlConfig(), w_voltage=10.0),
    "slew-weight-0p2": replace(JointControlConfig(), w_slew=.2),
}


@dataclass(frozen=True)
class BessState:
    """P/Q are pu; SOC a fraction. No state is treated as measured feedback."""
    p: float = 0.0
    q: float = 0.0
    soc: float = 0.6


def advance_bess(state: BessState, p_cmd: float, q_cmd: float, dt_s: float,
                 tau_p: float = .1, tau_q: float = .05) -> BessState:
    """Advance chart58 equations once; fixed Srated1/E.5MWh/base2MW/eta.95.

    Caller owns time and command acceptance. Returns new state without mutating
    the old state; non-finite/state/time inputs raise before any change. This
    independent Python port is a proxy actuator, not a circuit or BMS model.
    """
    if (not all(math.isfinite(x) for x in
                (state.p, state.q, state.soc, p_cmd, q_cmd, dt_s, tau_p, tau_q))
            or not 0 <= state.soc <= 1 or dt_s <= 0 or min(tau_p, tau_q) <= 0):
        raise ValueError("finite state/commands and positive time constants required")
    q_lim = min(.4, max(-.4, q_cmd))
    p_available = min(.8, math.sqrt(max(1 - q_lim * q_lim, 0)))
    p_lim = min(p_available, max(-p_available, p_cmd))
    if (state.soc <= .1 and p_lim > 0) or (state.soc >= .9 and p_lim < 0):
        p_lim = 0.0
    ap, aq = math.exp(-dt_s / max(tau_p, dt_s)), math.exp(-dt_s / max(tau_q, dt_s))
    p = ap * state.p + (1 - ap) * p_lim
    q = aq * state.q + (1 - aq) * q_lim
    apparent = math.hypot(p, q)
    if apparent > 1:
        p, q = p / apparent, q / apparent
    if (state.soc <= .1 and p > 0) or (state.soc >= .9 and p < 0):
        p = 0.0
    dsoc = -(p * 2 / .95) / 1800 if p >= 0 else -(.95 * p * 2) / 1800
    return BessState(p, q, min(.9, max(.1, state.soc + dt_s * dsoc)))


@dataclass(frozen=True)
class Scenario:
    """Declared local feeder, disturbance and uncertainty parameters, all pu."""
    name: str
    disturbed_v: float
    disturbed_p: float
    disturbed_q: float
    s_nom: float
    true_s_vp: float = .12
    true_s_vq: float = .10
    true_k_p: float = 1.0
    true_k_q: float = 1.0
    true_tau_p: float = .1
    true_tau_q: float = .05
    initial_soc: float = .6
    voltage_noise_sigma: float = 0.0
    start_s: float = 1.0
    end_s: float = 9.0

    def native(self, t: float) -> tuple[float, float, float]:
        """Disturbance is start-inclusive/end-exclusive; rating stays fixed."""
        return ((self.disturbed_v, self.disturbed_p, self.disturbed_q)
                if self.start_s <= t < self.end_s else (1.0, .65, .2))


SCENARIOS = (
    Scenario("healthy", 1.0, .65, .2, 1.5),
    Scenario("joint-low-overload", .88, 1.8, .65, 1.45),
    Scenario("infeasible-target", .92, 1.9, .7, 1.05),
    Scenario("reverse-overload", 1.04, -1.7, .4, 1.4),
    Scenario("threshold-noise", .9502, .88, .15, 1.0, voltage_noise_sigma=.0008),
    Scenario("model-mismatch", .90, 1.55, .6, 1.3, .07, .16, .85, 1.1),
    Scenario("lag-mismatch", .88, 1.8, .65, 1.45, true_tau_p=.35, true_tau_q=.25),
    Scenario("low-soc", .90, 1.55, .6, 1.3, initial_soc=.11),
    Scenario("near-soc-boundary", .88, 1.8, .65, 1.45, initial_soc=.1201),
)


@dataclass(frozen=True)
class Timing:
    """Virtual seconds. No mapping to a target PLC wall clock is claimed."""
    duration_s: float = 12.0
    integration_s: float = .005
    sample_s: float = .2
    p_ack_s: float = .04
    q_ack_s: float = .10

    def ticks(self) -> tuple[int, int, int, int]:
        if (not all(math.isfinite(x) for x in asdict(self).values())
                or not .2 <= self.duration_s <= 120 or self.integration_s <= 0
                or self.sample_s <= 0 or self.p_ack_s <= 0 or self.q_ack_s <= 0
                or max(self.p_ack_s, self.q_ack_s) >= self.sample_s):
            raise ValueError("finite bounded duration and ACK delays below sample interval required")
        result = []
        for seconds in (self.duration_s, self.sample_s, self.p_ack_s, self.q_ack_s):
            ticks = round(seconds / self.integration_s)
            if abs(ticks * self.integration_s - seconds) > 1e-10:
                raise ValueError("all virtual timings must be exact integration multiples")
            result.append(ticks)
        return tuple(result)


def noise_samples(scenario: Scenario, timing: Timing, seed: int) -> list[float]:
    """Generate once per new network sample, reusable for both controller runs."""
    steps, sample_ticks, _, _ = timing.ticks()
    rng = random.Random(seed)
    return [rng.gauss(0, scenario.voltage_noise_sigma)
            for _ in range(steps // sample_ticks + 1)]


def _hard_candidate_errors(m: JointMeasurement, p: float, q: float,
                           c: JointControlConfig) -> list[str]:
    """Check the candidate against the same declared hard domain independently."""
    tol = max(c.feasibility_tolerance * 2, 1e-8)
    errors = []
    if p < c.p_min - tol or p > c.p_max + tol or q < c.q_min - tol or q > c.q_max + tol:
        errors.append("capability")
    if ((m.soc <= c.soc_discharge_min and p > tol) or
            (m.soc >= c.soc_charge_max and p < -tol)):
        errors.append("SOC")
    if abs(p - m.p_previous) > c.p_rate * m.dt_s + tol or abs(q - m.q_previous) > c.q_rate * m.dt_s + tol:
        errors.append("rate")
    if abs(p - m.p_feedback) > c.p_trust + tol or abs(q - m.q_feedback) > c.q_trust + tol:
        errors.append("trust")
    bound = c.s_rated * math.cos(math.pi / 8)
    if any(math.cos(i * math.pi / 4) * p + math.sin(i * math.pi / 4) * q > bound + tol for i in range(8)):
        errors.append("octagon")
    return errors


def _movement_metrics(values: list[float], timestamps: list[float], initial_dt: float) -> dict:
    """Candidate-rate accounting uses accepted timestamps, including skipped frames.

    The initial reference is zero at t=0. For a first candidate at t=0 only,
    the explicit sample interval is used (no infinite/physical derivative claim).
    Subsequent rates use actual virtual elapsed time since the prior candidate.
    """
    if len(values) != len(timestamps):
        raise ValueError("candidate values and timestamps must match")
    increments = [b - a for a, b in zip([0.0] + values[:-1], values)]
    intervals = ([max(timestamps[0], initial_dt)] +
                 [b-a for a,b in zip(timestamps,timestamps[1:])]) if values else []
    if any(dt <= 0 for dt in intervals):
        raise ValueError("candidate timestamps must increase")
    significant = [1 if d > 0 else -1 for d in increments if abs(d) > 1e-5]
    output_signs = [1 if v > 0 else -1 for v in values if abs(v) > 1e-5]
    return dict(total_variation=sum(abs(x) for x in increments),
                max_update_step=max(map(abs, increments), default=0.0),
                max_update_rate=max((abs(x)/dt for x,dt in zip(increments,intervals)),default=0.0),
                max_candidate_interval_s=max(intervals,default=0.0),
                rate_basis="candidate timestamp gaps; first t0 uses declared sample interval",
                increment_reversals=sum(a != b for a, b in zip(significant, significant[1:])),
                output_sign_reversals=sum(a != b for a, b in zip(output_signs, output_signs[1:])))


def run_proxy(scenario: Scenario, algorithm: str, timing: Timing = Timing(),
              config: JointControlConfig = JointControlConfig(), *, seed: int = SEED,
              solver=solve_joint_pq, protect_joint: bool = True) -> tuple[list[dict], dict]:
    """Run one independent closed loop with explicit independent SOC supervision.

    Both algorithms get estimated BESS feedback, identical initial conditions,
    deterministic measurement noise and ACK delays. A non-OK optimizer does not
    create a QP command; the independent supervisor may explicitly propose
    protective P=0 for a known SOC direction conflict, with override recorded.
    Otherwise existing acknowledged setpoints remain. No silent zero/legacy
    substitution resolves optimizer failure. Returns per5ms rows and metrics;
    does not access hardware, create files, or mutate the configuration.
    """
    if algorithm not in ("legacy", "joint"):
        raise ValueError("algorithm must be legacy or joint")
    steps, sample_ticks, p_delay, q_delay = timing.ticks()
    control, parameters, controller_state, _ = load_controller()
    actual = estimated = BessState(soc=scenario.initial_soc)
    acknowledged = [0.0, 0.0]
    pending: dict[int, list[tuple[int, float]]] = {}
    noise = noise_samples(scenario, timing, seed)
    held = None
    mode, status = 0, "NOT_SAMPLED"
    candidate_p = candidate_q = None
    predicted_v = predicted_l = predicted_v_error = predicted_l_error = None
    rows, proposals_p, proposals_q, proposal_times, solve_ns = [], [], [], [], []
    status_counts, hard_failures = {}, []
    soft_residual_frames = 0
    common_resource_violations = 0
    candidate_SOC_guard_violations = 0
    common_slew_exceedances = 0
    actual_soc_violations = 0
    samples = 0
    safety_counts = {}
    safety_override_frames = normal_slew_exceedances = protective_slew_overrides = 0
    protective_hard_domain_overrides = 0
    safety_status, safety_override = "NOT_APPLICABLE", False
    optimizer_p = optimizer_q = None
    for tick in range(steps + 1):
        t = tick * timing.integration_s
        for channel, value in pending.pop(tick, []):
            acknowledged[channel] = value  # This explicit event is the only ACK update.
        vn, pn, qn = scenario.native(t)
        v = vn + scenario.true_s_vp * actual.p + scenario.true_s_vq * actual.q
        pl = pn - scenario.true_k_p * actual.p
        ql = qn - scenario.true_k_q * actual.q
        loading = math.hypot(pl, ql) / scenario.s_nom
        fresh = tick % sample_ticks == 0 and tick < steps
        if fresh:
            samples += 1
            held = (v + noise[tick // sample_ticks], pl, ql, loading)
            candidate_p = candidate_q = None
            optimizer_p = optimizer_q = None
            safety_status, safety_override = "NOT_APPLICABLE", False
            predicted_v = predicted_l = predicted_v_error = predicted_l_error = None
        if held is None:
            raise RuntimeError("initial sample was not established")
        measurement = JointMeasurement(*held, estimated.soc, estimated.p, estimated.q,
                                       *acknowledged, timing.sample_s, feedback_source="estimated")
        if algorithm == "legacy":
            # Original policy's valid-snapshot branch executes every5ms,
            # including scans with no new grid frame, just like native adapter.
            result = control(*held, estimated.soc, estimated.p, estimated.q,
                             controller_state, parameters)
            controller_state = result[3]
            mode = int(result[2])
            if fresh:
                candidate_p, candidate_q = result[0], result[1]
                if not all(math.isfinite(x) for x in (candidate_p, candidate_q)):
                    status = "LEGACY_NONFINITE"
                    candidate_p = candidate_q = None
                else:
                    status = "LEGACY_OK"
        elif fresh:
            started = time.perf_counter_ns()
            result = solver(measurement, config)
            solve_ns.append(time.perf_counter_ns() - started)
            status = result.status.value
            candidate_p, candidate_q = result.p_cmd, result.q_cmd
            predicted_v, predicted_l = result.predicted_v, result.predicted_loading
            predicted_v_error, predicted_l_error = result.voltage_violation, result.loading_violation
            if result.ok:
                errors = _hard_candidate_errors(measurement, candidate_p, candidate_q, config)
                hard_failures += [dict(t=t, errors=errors)] if errors else []
                soft_residual_frames += bool(max(predicted_v_error, predicted_l_error) > 1e-6)
            optimizer_p, optimizer_q = candidate_p, candidate_q
            if protect_joint:
                supervised = apply_joint_safety(measurement, result, config, write_unresolved=False)
                safety_status, safety_override = supervised.status.value, supervised.override
                candidate_p, candidate_q = supervised.p_cmd, supervised.q_cmd
                safety_override_frames += int(safety_override)
                if supervised.ok and safety_override:
                    overridden = _hard_candidate_errors(measurement, candidate_p, candidate_q, config)
                    protective_hard_domain_overrides += bool(set(overridden) & {"rate","trust"})
            else:
                safety_status = "DISABLED_FOR_COUNTEREXAMPLE"
        if fresh:
            status_counts[status] = status_counts.get(status, 0) + 1
            if algorithm == "joint":
                safety_counts[safety_status] = safety_counts.get(safety_status, 0) + 1
            if candidate_p is not None and candidate_q is not None:
                if (abs(candidate_p) > .8 + 4e-6 or candidate_q < -4e-6 or
                        candidate_q > .4 + 4e-6 or math.hypot(candidate_p, candidate_q) > 1 + 4e-6):
                    common_resource_violations += 1
                if ((estimated.soc <= .12 and candidate_p > 4e-6) or
                        (estimated.soc >= .88 and candidate_p < -4e-6)):
                    candidate_SOC_guard_violations += 1
                if (abs(candidate_p - acknowledged[0]) > config.p_rate * timing.sample_s + 4e-6 or
                        abs(candidate_q - acknowledged[1]) > config.q_rate * timing.sample_s + 4e-6):
                    common_slew_exceedances += 1
                    if algorithm == "joint" and safety_override:
                        protective_slew_overrides += 1
                    else:
                        normal_slew_exceedances += 1
                proposals_p.append(candidate_p)
                proposals_q.append(candidate_q)
                proposal_times.append(t)
                pending.setdefault(tick + p_delay, []).append((0, candidate_p))
                pending.setdefault(tick + q_delay, []).append((1, candidate_q))
        if not .1 - 1e-9 <= actual.soc <= .9 + 1e-9:
            actual_soc_violations += 1
        rows.append(dict(t_s=t, fresh_sample=int(fresh), disturbance_active=int(scenario.start_s <= t < scenario.end_s),
                         v_native=vn, p_native=pn, q_native=qn, s_nom=scenario.s_nom,
                         v_true=v, p_line_true=pl, q_line_true=ql, loading_true=loading,
                         v_held=held[0], p_line_held=held[1], q_line_held=held[2], loading_held=held[3],
                         p_ess_true=actual.p, q_ess_true=actual.q, soc_true=actual.soc,
                         p_estimated=estimated.p, q_estimated=estimated.q, soc_estimated=estimated.soc,
                         p_ack=acknowledged[0], q_ack=acknowledged[1],
                         p_candidate=candidate_p if fresh else None,
                         q_candidate=candidate_q if fresh else None,
                         candidate_status=status if fresh else "",
                         optimizer_p_candidate=optimizer_p if fresh else None,
                         optimizer_q_candidate=optimizer_q if fresh else None,
                         safety_status=safety_status if fresh and algorithm=="joint" else "",
                         safety_override=int(safety_override) if fresh and algorithm=="joint" else None,
                         predicted_v=predicted_v if fresh else None,
                         predicted_loading=predicted_l if fresh else None,
                         predicted_voltage_violation=predicted_v_error if fresh else None,
                         predicted_loading_violation=predicted_l_error if fresh else None,
                         legacy_mode=mode if algorithm == "legacy" else None))
        if tick < steps:
            actual = advance_bess(actual, *acknowledged, timing.integration_s,
                                  scenario.true_tau_p, scenario.true_tau_q)
            estimated = advance_bess(estimated, *acknowledged, timing.integration_s)
    integrated = rows[:-1]
    ve = [max(config.v_min - r["v_true"], 0, r["v_true"] - config.v_max) for r in integrated]
    le = [max(r["loading_true"] - config.loading_target, 0) for r in integrated]
    metrics = dict(algorithm=algorithm, samples=samples, rows=len(rows), status_counts=status_counts,
                   voltage_violation_integral_pu_s=sum(ve) * timing.integration_s,
                   voltage_violation_max_pu=max(ve), voltage_violation_duration_s=sum(x > 1e-6 for x in ve) * timing.integration_s,
                   loading_violation_integral_s=sum(le) * timing.integration_s,
                   loading_violation_max=max(le), loading_violation_duration_s=sum(x > 1e-6 for x in le) * timing.integration_s,
                   command_p=_movement_metrics(proposals_p, proposal_times, timing.sample_s),
                   command_q=_movement_metrics(proposals_q, proposal_times, timing.sample_s),
                   accepted_candidate_frames=len(proposals_p), soft_residual_frames=soft_residual_frames if algorithm == "joint" else None,
                   failed_candidate_frames=sum(n for k, n in status_counts.items() if k not in ("OK", "LEGACY_OK")),
                   hard_infeasible_frames=status_counts.get("INFEASIBLE", 0),
                   joint_safety_enabled=protect_joint if algorithm=="joint" else None,
                   safety_status_counts=safety_counts if algorithm=="joint" else None,
                   safety_override_frames=safety_override_frames if algorithm=="joint" else None,
                   protective_hard_domain_override_frames=protective_hard_domain_overrides if algorithm=="joint" else None,
                   no_valid_command_frames=safety_counts.get("NO_VALID_COMMAND",0) if algorithm=="joint" else None,
                   joint_hard_constraint_violations=hard_failures if algorithm == "joint" else None,
                   common_resource_violation_frames=common_resource_violations,
                   candidate_SOC_guard_violation_frames=candidate_SOC_guard_violations,
                   applied_target_SOC_guard_violation_frames=sum(
                       ((r["soc_true"]<=.12 and r["p_ack"]>4e-6) or
                        (r["soc_true"]>=.88 and r["p_ack"]< -4e-6)) for r in integrated),
                   applied_target_SOC_guard_violation_duration_s=timing.integration_s*sum(
                       ((r["soc_true"]<=.12 and r["p_ack"]>4e-6) or
                        (r["soc_true"]>=.88 and r["p_ack"]< -4e-6)) for r in integrated),
                   actual_power_SOC_guard_violation_frames=sum(
                       ((r["soc_true"]<=.12 and r["p_ess_true"]>4e-6) or
                        (r["soc_true"]>=.88 and r["p_ess_true"]< -4e-6)) for r in integrated),
                   actual_power_SOC_guard_violation_duration_s=timing.integration_s*sum(
                       ((r["soc_true"]<=.12 and r["p_ess_true"]>4e-6) or
                        (r["soc_true"]>=.88 and r["p_ess_true"]< -4e-6)) for r in integrated),
                   evaluation_slew_exceedance_frames=common_slew_exceedances,
                   normal_slew_exceedance_frames=normal_slew_exceedances,
                   protective_slew_override_frames=protective_slew_overrides,
                   true_SOC_boundary_violations=actual_soc_violations,
                   estimate_p_max_error=max(abs(r["p_estimated"]-r["p_ess_true"]) for r in rows),
                   estimate_q_max_error=max(abs(r["q_estimated"]-r["q_ess_true"]) for r in rows),
                   python_solver_host_mean_ms=(sum(solve_ns)/len(solve_ns)/1e6) if solve_ns else None,
                   python_solver_host_max_ms=max(solve_ns)/1e6 if solve_ns else None,
                   final=dict(v=rows[-1]["v_true"], loading=rows[-1]["loading_true"], soc=actual.soc,
                              p_ack=acknowledged[0], q_ack=acknowledged[1],
                              ack_SOC_guard_conflict=((actual.soc<=.12 and acknowledged[0]>4e-6) or
                                                      (actual.soc>=.88 and acknowledged[0]<-4e-6))))
    return rows, metrics


def _artifact(path: Path) -> dict:
    data = path.read_bytes()
    return dict(path=str(path.absolute()), bytes=len(data), sha256=hashlib.sha256(data).hexdigest())


def benchmark(output_dir, *, case_names=None, timing=Timing(), seed=SEED,
              config=JointControlConfig(), profile_label="balanced-default", protect_joint=True) -> dict:
    """Run declared scenarios to a fresh directory; preserve failures/evidence.

    Source identities are checked before/after the run. Writes local CSV and
    summary only. Returns report; malformed configuration raises before plant
    runs. Reported physical performance is restricted to the declared proxy.
    """
    output = Path(output_dir).absolute()
    timing.ticks()
    if type(seed) is not int or output.exists() or not output.parent.is_dir():
        raise ValueError("integer seed and fresh output under an existing parent required")
    chosen = list(SCENARIOS) if case_names is None else [s for s in SCENARIOS if s.name in case_names]
    if not chosen or (case_names is not None and set(case_names) != {s.name for s in chosen}):
        raise ValueError("unknown or empty scenario selection")
    sources = [Path(__file__).resolve(), ROOT/"reference/modbus_realtime.py",
               ROOT/"python/ez521_bess/joint_control.py", ROOT/"python/ez521_bess/joint_safety.py",
               ROOT/"tools/bess_native_bess_model.c",
               ROOT/"models/ieee33_bess_adaptiveys_R2022b.slx"]
    source_evidence = [_artifact(p) for p in sources]
    if not isinstance(config, JointControlConfig) or not isinstance(profile_label, str) or not profile_label:
        raise ValueError("explicit JointControlConfig and nonempty profile label required")
    output.mkdir()
    (output/"inputs").mkdir()
    frozen_sources = []
    for index, source in enumerate(sources):
        snapshot=output/"inputs"/(f"{index:02d}-"+source.name)
        snapshot.write_bytes(source.read_bytes())
        frozen_sources.append(dict(source_path=str(source),snapshot=_artifact(snapshot)))
    report = dict(schema=SCHEMA, ok=False, created_at_utc=datetime.now(timezone.utc).isoformat(),
                  model_scope="local linear feeder proxy + chart58-equation actuator, NOT full SLX or hardware",
                  feedback_source="estimated", device_access=False, network_access=False, matlab_installed=False,
                  seed=seed, timing=asdict(timing), joint_profile=profile_label, joint_safety_enabled=protect_joint, joint_config=asdict(config),
                  feeder_equations=["V=Vnative+sVP_true*Pess+sVQ_true*Qess",
                                    "Pline=Pnative-kP_true*Pess; Qline=Qnative-kQ_true*Qess",
                                    "loading=hypot(Pline,Qline)/Snom"],
                  actuator=dict(s_rated=1,p_max=.8,q_max=.4,soc_min=.1,soc_max=.9,energy_mwh=.5,
                                eta_dis=.95,eta_ch=.95,s_base_mw=2,estimate_tau_p=.1,estimate_tau_q=.05),
                  fairness=["Same5ms physical/estimate integration and200ms measurement/command opportunities",
                            "Same P40ms/Q100ms ACK/execution events; no unacknowledged candidate applied",
                            "Same per-sample voltage-noise realization and state initialization",
                            "Legacy original control executes each5ms with held grid+estimated BESS; joint solves each new200ms frame",
                            "Legacy retains its original online coefficient update; joint uses its documented fixed priors",
                            "Hard-infeasible optimizer is not sent as a solution; explicit independent SOC protection may propose P0 override, still requiring ACK"],
                  limitations=["No complete electrical circuit, RMS window, three-phase imbalance or physical timing",
                               "ACK and actuator setpoint application coincide only as an explicit proxy assumption",
                               "No real BMS/PCS state; matching proxy can make estimated/true states equal without proving field accuracy",
                               "Candidate SOC guard uses estimated state; applied/actual reserve guards use true proxy SOC and are separate from physical.1/.9 bounds",
                               "Voltage/loading target infeasibility differs from hard resource-domain infeasibility",
                               "Two independent loops use different resulting measurements, not the same prerecorded trace"],
                  sources=source_evidence,source_snapshots=frozen_sources,cases=[])
    try:
        for scenario in chosen:
            case_seed = seed + SCENARIOS.index(scenario)
            case = dict(scenario=asdict(scenario), shared_noise_seed=case_seed, algorithms={})
            for algorithm in ("legacy","joint"):
                rows, metrics = run_proxy(scenario, algorithm, timing, config, seed=case_seed,
                                          protect_joint=protect_joint)
                path = output / (scenario.name+"-"+algorithm+".csv")
                with path.open("x",newline="") as stream:
                    writer = csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
                metrics["trajectory"] = _artifact(path)
                case["algorithms"][algorithm] = metrics
            report["cases"].append(case)
        if [_artifact(p) for p in sources] != source_evidence:
            raise RuntimeError("source changed during proxy run; rebuild evidence")
        report["ok"] = all(not m["joint_hard_constraint_violations"] and
                           m["common_resource_violation_frames"] == 0 and
                           m["candidate_SOC_guard_violation_frames"] == 0 and
                           not m["final"]["ack_SOC_guard_conflict"] and
                           m["true_SOC_boundary_violations"] == 0 and
                           not any(k in m["status_counts"] for k in
                                   ("INVALID_INPUT","SOLVER_FAILURE","LEGACY_NONFINITE"))
                           for c in report["cases"] for m in c["algorithms"].values())
        report["status"] = "proxy-comparison-complete"
    finally:
        (output/"summary.json").write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+"\n")
    return report


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir",required=True)
    parser.add_argument("--cases",nargs="+",choices=[s.name for s in SCENARIOS])
    parser.add_argument("--duration-s",type=float,default=12)
    parser.add_argument("--seed",type=int,default=SEED)
    parser.add_argument("--profile",choices=tuple(PROFILES),default="balanced-default")
    parser.add_argument("--unprotected-joint",action="store_true",
                        help="offline counterexample only; disable independent SOC supervisor")
    args=parser.parse_args(argv)
    report=benchmark(args.output_dir,case_names=args.cases,timing=Timing(duration_s=args.duration_s),
                     seed=args.seed,config=PROFILES[args.profile],profile_label=args.profile,
                     protect_joint=not args.unprotected_joint)
    print(json.dumps(dict(ok=report["ok"],status=report["status"],case_count=len(report["cases"]),
                          summary=str(Path(args.output_dir).absolute()/"summary.json")),ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__=="__main__":
    raise SystemExit(main())
