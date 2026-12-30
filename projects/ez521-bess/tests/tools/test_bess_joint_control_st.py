"""Execute the actual new ST candidate, not a control-algorithm mirror.

MatIEC translates the repository source. A host C harness supplies explicit
one-frame inputs and reads outputs; UBSan checks generated and runtime code.
Python is an independent double-precision implementation of the same objective.
The optional ARM check is an object check only, never a device/deployment or
hard-real-time acceptance. Nothing in this module opens a device or network.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
import random
import shutil
import subprocess
import time

import pytest

from ez521_bess.joint_control import (
    JointControlConfig, JointControlStatus, JointMeasurement, solve_joint_pq,
)

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'application/variants/open_linux/bess_joint_pq/main.st'
MATIEC = Path.home() / '.cache/plcidf/matiec'
CONFIG_FIELDS = (
    ('v_min', 'RVMIN'), ('v_max', 'RVMAX'), ('loading_target', 'RLOADINGTARGET'),
    ('voltage_scale', 'RVOLTAGESCALE'), ('loading_scale', 'RLOADINGSCALE'),
    ('p_min', 'RPMIN'), ('p_max', 'RPMAX'), ('q_min', 'RQMIN'), ('q_max', 'RQMAX'),
    ('s_rated', 'RSRATED'), ('soc_discharge_min', 'RSOCDISCHARGEMIN'),
    ('soc_charge_max', 'RSOCCHARGEMAX'), ('p_rate', 'RPRATE'), ('q_rate', 'RQRATE'),
    ('p_trust', 'RPTRUST'), ('q_trust', 'RQTRUST'), ('w_voltage', 'RWVOLTAGE'),
    ('w_loading', 'RWLOADING'), ('w_effort', 'RWEFFORT'), ('w_slew', 'RWSLEW'),
    ('s_vp', 'RSVP'), ('s_vq', 'RSVQ'), ('k_p', 'RKP'), ('k_q', 'RKQ'),
    ('feasibility_tolerance', 'RTOLERANCE'), ('power_epsilon', 'RPOWEREPSILON'),
)
MEASUREMENT_FIELDS = (
    ('v', 'RVPU'), ('p_line', 'RPLINE'), ('q_line', 'RQLINE'),
    ('loading', 'RLOADING'), ('soc', 'RSOC'), ('p_feedback', 'RPESS'),
    ('q_feedback', 'RQESS'), ('p_previous', 'RPREVP'), ('q_previous', 'RPREVQ'),
    ('dt_s', 'RDTS'),
)
STATUS_CODE = {JointControlStatus.OK: 0, JointControlStatus.INVALID_INPUT: 2,
               JointControlStatus.INFEASIBLE: 3, JointControlStatus.SOLVER_FAILURE: 4}


def build_harness(directory: Path) -> tuple[Path, Path]:
    """Compile source to one-frame executable, returning binary/generated path.

    Requires existing MatIEC and host cc; timeout30s per process. Writes only
    the explicit directory. No toolchain installation or hardware operation.
    """
    directory.mkdir(parents=True, exist_ok=False)
    generated = directory / 'generated'
    generated.mkdir()
    subprocess.run([str(MATIEC / 'bin/iec2c'), '-I', str(MATIEC / 'lib'), '-T', str(generated),
                    str(SOURCE)], check=True, capture_output=True, text=True, timeout=30)
    fields = ['XEXECUTE', 'XINPUTVALID', 'XESTIMATEDFEEDBACK']
    fields += [st for _, st in MEASUREMENT_FIELDS + CONFIG_FIELDS]
    lines = ['#include <stdio.h>', '#include <stdlib.h>', '#include <math.h>',
             '#include "iec_std_lib.h"', '#include "accessor.h"', '#include "POUS.h"',
             '#include "POUS.c"', 'TIME __CURRENT_TIME;',
             'double iec_lib_sqrt(double v) {return sqrt(v);}',
             'int main(void) {', f'double x[{len(fields)}];', 'for (;;) {',
             f'for (int j=0;j<{len(fields)};j++) {{',
             'int rc=scanf(j ? ",%lf" : "%lf",&x[j]);',
             'if (rc!=1) return j==0 ? 0 : 2;', '}',
             'FB_BESS_JOINT_PQ_data__ fb={0};', 'FB_BESS_JOINT_PQ_init__(&fb,0);',
             'fb.EN.value=1;']
    lines += [f'fb.{name}.value=x[{n}];' for n, name in enumerate(fields)]
    lines += ['FB_BESS_JOINT_PQ_body__(&fb);',
        'printf("%d,%d,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g,%ld,%d\\n",',
        'fb.IVALID.value,fb.ISTATUS.value,(double)fb.RPCMD.value,(double)fb.RQCMD.value,',
        '(double)fb.RVPRED.value,(double)fb.RLPRED.value,',
        '(double)fb.RVOLTAGEVIOLATION.value,(double)fb.RLOADINGVIOLATION.value,',
        '(double)fb.ROBJECTIVE.value,(long)fb.DICANDIDATECOUNT.value,',
        'fb.XFEEDBACKESTIMATED.value);', '}', '}']
    # xValid is BOOL: make the generated spelling explicit in the harness.
    code = '\n'.join(lines).replace('fb.IVALID.value', 'fb.XVALID.value')
    harness = directory / 'harness.c'
    harness.write_text(code)
    binary = directory / 'joint-st-runner'
    process = subprocess.run([shutil.which('cc') or 'cc', '-std=c11', '-O2',
        '-fsanitize=undefined', '-fno-sanitize-recover=all', '-fno-math-errno',
        '-Werror=implicit-function-declaration', '-Werror=incompatible-pointer-types',
        '-I', str(generated), '-I', str(MATIEC / 'lib/C'), str(harness), '-lm',
        '-o', str(binary)], text=True, capture_output=True, timeout=30)
    assert process.returncode == 0, process.stderr[-6000:]
    return binary, generated


def encode_frame(measurement: JointMeasurement, config: JointControlConfig,
                 execute: bool = True) -> str:
    """Serialize explicit solver inputs; this is host harness I/O, not Modbus."""
    fields = [int(execute), int(measurement.input_valid),
              int(measurement.feedback_source == 'estimated')]
    fields += [getattr(measurement, key) for key, _ in MEASUREMENT_FIELDS]
    fields += [getattr(config, key) for key, _ in CONFIG_FIELDS]
    return ','.join(format(v, '.17g') for v in fields)


def execute_frames(binary: Path, frames: list[tuple[JointMeasurement, JointControlConfig]],
                   *, execute: bool = True) -> list[dict]:
    """Run sequential independent FB calls; no solver/ACK state is inferred."""
    raw = '\n'.join(encode_frame(m, c, execute) for m, c in frames) + '\n'
    result = subprocess.run([str(binary)], input=raw, capture_output=True,
                            text=True, timeout=30)
    assert result.returncode == 0, result.stderr[-4000:]
    rows = []
    for line in result.stdout.splitlines():
        values = [float(v) for v in line.split(',')]
        assert len(values) == 11
        rows.append(dict(zip(('valid', 'status', 'p', 'q', 'v', 'loading',
                             'v_violation', 'l_violation', 'objective',
                             'candidate_count', 'estimated'), values)))
    assert len(rows) == len(frames)
    return rows


@pytest.fixture(scope='module')
def actual_st(tmp_path_factory):
    if not shutil.which('cc') or not (MATIEC / 'bin/iec2c').is_file():
        pytest.skip('existing MatIEC/host compiler required; no installation')
    directory = tmp_path_factory.mktemp('joint-pq-st') / 'build'
    return build_harness(directory)


def measurement(**values):
    return JointMeasurement(**dict(dict(v=1.0, p_line=.5, q_line=.2, loading=.5,
        soc=.6, p_feedback=0, q_feedback=0, p_previous=0, q_previous=0,
        dt_s=.2, feedback_source='measured'), **values))


def compare(row, expected, *, command_tolerance=4e-4):
    assert row['status'] == STATUS_CODE[expected.status], (row, expected)
    assert bool(row['valid']) == expected.ok
    if expected.ok:
        assert row['p'] == pytest.approx(expected.p_cmd, abs=command_tolerance)
        assert row['q'] == pytest.approx(expected.q_cmd, abs=command_tolerance)
        assert row['v'] == pytest.approx(expected.predicted_v, abs=2e-4)
        assert row['loading'] == pytest.approx(expected.predicted_loading, abs=1e-3)
        assert row['objective'] == pytest.approx(expected.objective, abs=3e-3, rel=2e-4)
        assert row['candidate_count'] <= 726
    else:
        assert not row['valid']  # Numeric placeholder0 never becomes a command.


CASES = [
    measurement(),
    measurement(v=.8870623427, p_line=1.957883688, q_line=.2789434264,
                loading=1.639809641, feedback_source='estimated'),
    measurement(v=1.0, p_line=1.2, loading=1.1),
    measurement(v=1.0, p_line=-1.2, loading=1.1),
    measurement(v=1.1, p_line=.5, loading=.5),
    measurement(v=.88, p_line=1.3, loading=1.2, soc=.1),
    measurement(v=1.1, p_line=-1.3, loading=1.2, soc=.9),
    measurement(v=.93, p_feedback=.12, q_feedback=.04, p_previous=.16, q_previous=.08),
    measurement(v=.9, soc=.1, p_feedback=.4, p_previous=.4),
    measurement(v=.9, p_line=0, q_line=0, loading=.3),
    measurement(v=.9, p_line=0, q_line=0, loading=0),
    measurement(v=float('nan')),
    measurement(input_valid=False),
]


@pytest.mark.parametrize('case', CASES)
def test_actual_st_matches_reference_on_modes_and_failure_edges(actual_st, case):
    config = JointControlConfig()
    row = execute_frames(actual_st[0], [(case, config)])[0]
    compare(row, solve_joint_pq(case, config))
    assert bool(row['estimated']) == (case.feedback_source == 'estimated')


def test_execute_false_cannot_republish_a_candidate(actual_st):
    row = execute_frames(actual_st[0], [(CASES[1], JointControlConfig())], execute=False)[0]
    assert row['status'] == 1 and row['valid'] == 0


def test_real32_sampled_domain_matches_double_reference(actual_st):
    rng = random.Random(20261203)
    frames = []
    for _ in range(256):
        pp, pq = rng.uniform(-.5, .5), rng.uniform(.02, .32)
        p_line = rng.choice((-1, 1)) * rng.uniform(.3, 2)
        m = measurement(v=rng.uniform(.82, 1.15), p_line=p_line,
            q_line=rng.uniform(-.8, .8), loading=rng.uniform(.2, 1.9),
            p_previous=pp, q_previous=pq, p_feedback=pp+rng.uniform(-.02,.02),
            q_feedback=pq+rng.uniform(-.01,.01), dt_s=rng.uniform(.1,.4))
        frames.append((m, JointControlConfig()))
    for row, (m, c) in zip(execute_frames(actual_st[0], frames), frames):
        compare(row, solve_joint_pq(m, c))
        assert abs(row['p']-m.p_previous) <= c.p_rate*m.dt_s+3e-6
        assert abs(row['q']-m.q_previous) <= c.q_rate*m.dt_s+3e-6
        assert math.hypot(row['p'], row['q']) <= c.s_rated+3e-6


@pytest.mark.parametrize('config', [
    JointControlConfig(s_rated=.25, p_rate=5,q_rate=5,p_trust=.8,q_trust=.4),
    JointControlConfig(s_rated=.08, q_min=.2),
    JointControlConfig(p_rate=0,q_rate=0),
    JointControlConfig(p_trust=0,q_trust=0),
    JointControlConfig(w_voltage=0),
    JointControlConfig(w_loading=0),
    JointControlConfig(v_min=.5,v_max=1.5),
    JointControlConfig(w_effort=-1),
    JointControlConfig(voltage_scale=0),
    JointControlConfig(s_vp=2),
    JointControlConfig(w_voltage=1e30, voltage_scale=1e-30),
])
def test_actual_st_explicit_config_bounds_and_numeric_failures(actual_st, config):
    m = CASES[1]
    compare(execute_frames(actual_st[0], [(m, config)])[0], solve_joint_pq(m, config))


def test_generated_candidate_is_arm_object_without_external_optimizer(actual_st, tmp_path):
    clang = Path('/usr/bin/clang-20')
    if not clang.is_file():
        pytest.skip('existing LLVM20 required; no installation')
    generated = actual_st[1]
    source = tmp_path / 'arm.c'
    source.write_text('#include "iec_std_lib.h"\n#include "accessor.h"\n#include "POUS.h"\n'
                      '#include "POUS.c"\nvoid joint_candidate(FB_BESS_JOINT_PQ_data__ *p) '
                      '{ FB_BESS_JOINT_PQ_body__(p); }\n')
    obj = tmp_path / 'candidate.o'
    result = subprocess.run([str(clang), '--target=armv7a-none-eabi', '-mthumb',
        '-mcpu=cortex-a8', '-mfpu=neon', '-mfloat-abi=softfp', '-ffixed-r9',
        '-mno-unaligned-access', '-ffreestanding', '-fno-builtin', '-fno-math-errno',
        '-fno-pic', '-O2', '-std=c11', '-I', str(generated), '-I', str(MATIEC/'lib/C'),
        '-c', str(source), '-o', str(obj)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr[-4000:]
    nm = subprocess.run(['/usr/bin/llvm-nm-20', '--undefined-only', str(obj)],
                        capture_output=True, text=True, timeout=5)
    assert nm.returncode == 0
    assert nm.stdout.strip() == ''
    assert obj.read_bytes()[:5] == b'\x7fELF\x01'
