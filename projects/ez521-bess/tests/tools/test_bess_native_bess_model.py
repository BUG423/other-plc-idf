"""Execute actual FLOAT32 chart58 port, original .m on Octave, and ARM checks.

No PLC, network, USB, MATLAB installation or electrical model is used. Octave
executes the unmodified BESS function extracted from the SLX, with explicit
input traces. FLOAT32-vs-double tolerance is local numerical evidence only.
"""
from pathlib import Path
import csv
import io
import shutil
import subprocess

import pytest

from tools.replay_bess_recorded_strategies import model_sources, DEFAULT_MODEL


ROOT = Path(__file__).resolve().parents[2]
HARNESS = r'''
#include "bess_native_bess_model.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc,char **argv) {
    assert(argc==2); struct bess_native_bess_model m;
    assert(bess_native_bess_model_init(&m));
    if(!strcmp(argv[1],"trace")) {
        assert(scanf("%f,%f,%f",&m.p_ess,&m.q_ess,&m.soc)==3);
        float p,q;
        while(scanf("%f,%f",&p,&q)==2) {
            assert(bess_native_bess_model_step(&m,p,q));
            printf("%.17g,%.17g,%.17g,%.17g,%.17g\n",
                (double)m.p_ess,(double)m.q_ess,(double)m.soc,
                (double)m.p_limited,(double)m.q_limited);
        }
        return 0;
    }
    int scenario=atoi(argv[1]);
    if(scenario==0) {
        assert(!bess_native_bess_model_init(0));
        assert(!bess_native_bess_model_step(0,0,0));
        assert(m.p_ess==0 && m.q_ess==0 && m.soc==.6f && m.steps==0);
        for(unsigned i=0;i<1000;i++)assert(bess_native_bess_model_step(&m,0,0));
        assert(m.p_ess==0 && m.q_ess==0 && m.soc==.6f && m.steps==1000);
    } else if(scenario==1) {
        assert(bess_native_bess_model_step(&m,5,-5));
        assert(m.p_limited==.8f && m.q_limited==-.4f);
        assert(m.p_ess>.039f && m.p_ess<.04f && m.q_ess<-.038f && m.q_ess>-.039f);
        assert(m.soc<.6f && m.steps==1);
        for(unsigned i=0;i<2000;i++)assert(bess_native_bess_model_step(&m,.8f,.4f));
        assert(m.p_ess<=.8f && m.p_ess>.799f && m.q_ess<=.4f && m.q_ess>.399f);
        assert(m.soc<.6f && m.soc>.5f);
    } else if(scenario==2) {
        m.soc=.1f; m.p_ess=.5f;
        assert(bess_native_bess_model_step(&m,.8f,.4f));
        assert(m.p_ess==0 && m.p_limited==0 && m.soc==.1f && m.q_ess>0);
        assert(bess_native_bess_model_step(&m,-.8f,.4f));
        assert(m.p_ess<0 && m.soc>.1f); /* Charging remains allowed. */
    } else if(scenario==3) {
        m.soc=.9f; m.p_ess=-.5f;
        assert(bess_native_bess_model_step(&m,-.8f,-.4f));
        assert(m.p_ess==0 && m.p_limited==0 && m.soc==.9f && m.q_ess<0);
        assert(bess_native_bess_model_step(&m,.8f,-.4f));
        assert(m.p_ess>0 && m.soc<.9f); /* Discharge remains allowed. */
    } else if(scenario==4) {
        m.p_ess=1; m.q_ess=1;
        assert(bess_native_bess_model_step(&m,.8f,.4f));
        assert(fabsf(m.p_ess*m.p_ess+m.q_ess*m.q_ess-1)<.000001f);
    } else if(scenario==5) {
        assert(bess_native_bess_model_step(&m,.4f,.2f));
        float p=m.p_ess,q=m.q_ess,soc=m.soc,pl=m.p_limited,ql=m.q_limited;
        uint64_t steps=m.steps;
        assert(!bess_native_bess_model_step(&m,NAN,0));
        assert(m.error==BESS_NATIVE_BESS_BAD_ARGUMENT);
        assert(!bess_native_bess_model_step(&m,0,INFINITY));
        assert(m.p_ess==p && m.q_ess==q && m.soc==soc && m.steps==steps);
        assert(m.p_limited==pl && m.q_limited==ql);
        m.soc=1.1f; assert(!bess_native_bess_model_step(&m,0,0));
        assert(m.error==BESS_NATIVE_BESS_BAD_STATE && m.soc==1.1f && m.steps==steps);
        m.soc=soc; m.steps=UINT64_MAX;
        assert(!bess_native_bess_model_step(&m,0,0));
        assert(m.steps==UINT64_MAX && m.error==BESS_NATIVE_BESS_BAD_STATE);
        m.steps=steps; m.initialized=2;
        assert(!bess_native_bess_model_step(&m,0,0));
    } else if(scenario==6) {
        for(unsigned i=0;i<150000;i++)assert(bess_native_bess_model_step(&m,.8f,0));
        assert(m.soc==.1f && m.p_ess==0 && m.p_limited==0);
        for(unsigned i=0;i<230000;i++)assert(bess_native_bess_model_step(&m,-.8f,0));
        assert(m.soc==.9f && m.p_ess==0 && m.p_limited==0);
    } else assert(0);
    return 0;
}
'''


@pytest.fixture(scope='module')
def runner(tmp_path_factory):
    cc = shutil.which('cc')
    if not cc:
        pytest.skip('existing host C compiler required')
    out = tmp_path_factory.mktemp('native-slx-bess-model')
    source = out / 'runner.c'; source.write_text(HARNESS)
    binary = out / 'runner'
    p = subprocess.run([cc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
        '-fno-math-errno', '-fsanitize=undefined', '-fno-sanitize-recover=all',
        '-I', str(ROOT / 'tools'), str(source),
        str(ROOT / 'tools/bess_native_bess_model.c'), '-o', str(binary)],
        capture_output=True, text=True, timeout=20)
    assert p.returncode == 0, p.stderr
    return binary


@pytest.mark.parametrize('scenario', range(7), ids=[
    'fixed-initial-and-zero', 'limits-lag-and-discharge', 'low-soc-direction',
    'high-soc-direction', 'rated-circle-projection', 'invalid-preserves-state',
    'long-discharge-charge-boundaries'])
def test_actual_bess_model_state_machine(runner, scenario):
    p = subprocess.run([str(runner), str(scenario)], capture_output=True,
                       text=True, timeout=5)
    assert p.returncode == 0, p.stderr


@pytest.mark.parametrize('initial,commands', [
    ([0, 0, .6], [[.8, .4]] * 300 + [[0, 0]] * 100 + [[-.8, -.4]] * 300),
    ([0, 0, .6], [[2, -2], [-2, 2], [0, 0], [.4, .2]] * 200),
    ([.5, .2, .1], [[.8, .4]] * 10 + [[-.8, .4]] * 250),
    ([-.5, -.2, .9], [[-.8, -.4]] * 10 + [[.8, -.4]] * 250),
    ([1, 1, .6], [[.8, .4]] * 100),
], ids=['step-reverse-decay', 'clipped-varying', 'lower-soc', 'upper-soc', 'circle'])
def test_original_chart58_on_octave_matches_float32_port(runner, tmp_path, initial, commands):
    octave = shutil.which('octave-cli')
    if not octave:
        pytest.skip('existing GNU Octave CLI required; no MATLAB installation')
    source = model_sources(DEFAULT_MODEL)
    (tmp_path / 'bess.m').write_text(source['bess']['text'])
    matrix = lambda v: '[' + ';'.join(' '.join(format(x, '.17g') for x in row) for row in v) + ']'
    input_text = '\n'.join(','.join(format(x, '.17g') for x in row) for row in [initial, *commands]) + '\n'
    cp = subprocess.run([str(runner), 'trace'], input=input_text, capture_output=True,
                        text=True, timeout=5)
    assert cp.returncode == 0, cp.stderr
    original = tmp_path / 'original.csv'
    driver = tmp_path / 'original.m'
    driver.write_text('addpath(' + "'" + str(tmp_path).replace("'", "''") + "');\n"
        + 'p=' + matrix([source['bess_parameters']]) + ';\n'
        + 's=' + matrix([initial]) + ';x=' + matrix(commands) + ';y=zeros(rows(x),5);\n'
        + 'for k=1:rows(x)\n[s,p1,q1]=bess(x(k,1),x(k,2),s,p);y(k,:)=[s p1 q1];\nend\n'
        + "dlmwrite('" + str(original).replace("'", "''") + "',y,',','precision','%.17g');\n")
    op = subprocess.run([octave, '--quiet', '--no-init-file', '--no-history',
                         '--no-gui', str(driver)], capture_output=True, text=True, timeout=20)
    assert op.returncode == 0, op.stderr
    actual = [[float(x) for x in row] for row in csv.reader(io.StringIO(cp.stdout))]
    reference = [[float(x) for x in row] for row in csv.reader(io.StringIO(original.read_text()))]
    assert len(actual) == len(reference) == len(commands)
    for index, (a, e) in enumerate(zip(actual, reference)):
        assert a == pytest.approx(e, abs=3e-5, rel=3e-5), (index, a, e)


def test_arm_freestanding_has_no_external_math_dependency(tmp_path):
    clang = shutil.which('clang-20'); nm = shutil.which('llvm-nm-20')
    if not clang or not nm:
        pytest.skip('existing pinned Linux LLVM20 required')
    obj = tmp_path / 'model.o'
    p = subprocess.run([clang, '--target=armv7a-none-eabi', '-mthumb', '-mcpu=cortex-a8',
        '-mfpu=neon', '-mfloat-abi=softfp', '-ffixed-r9', '-mno-unaligned-access',
        '-ffreestanding', '-fno-builtin', '-fno-math-errno', '-O2', '-std=c11',
        '-c', str(ROOT / 'tools/bess_native_bess_model.c'), '-o', str(obj)],
        capture_output=True, text=True, timeout=20)
    assert p.returncode == 0, p.stderr
    n = subprocess.run([nm, '--undefined-only', str(obj)], capture_output=True,
                       text=True, timeout=5)
    assert n.returncode == 0 and not n.stdout.strip(), n.stdout + n.stderr
