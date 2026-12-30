"""Actual MatIEC/REAL32 execution of the independent SOC supervisor.

The host harness has no network/device access. Python is the separately
implemented reference, and ARM inspection proves only object construction.
Protective output remains a proposal, with rate/trust override and ACK required;
no test equates P0 with physical stop or resolves a previous unknown write.
"""
from dataclasses import replace
import math
from pathlib import Path
import random
import shutil
import subprocess

import pytest

from ez521_bess.joint_control import JointControlConfig, JointControlResult, JointControlStatus
from ez521_bess.joint_safety import apply_joint_safety, JointSafetyStatus
from tests.tools.test_bess_joint_control_st import measurement

ROOT = Path(__file__).resolve().parents[2]
MATIEC = Path.home()/'.cache/plcidf/matiec'
SOURCE = ROOT/'application/variants/open_linux/bess_joint_pq/safety.st'
CFG = (('p_min','RPMIN'),('p_max','RPMAX'),('q_min','RQMIN'),('q_max','RQMAX'),
       ('s_rated','RSRATED'),('soc_discharge_min','RSOCDISCHARGEMIN'),
       ('soc_charge_max','RSOCCHARGEMAX'))
STATUS = {JointSafetyStatus.PASS_THROUGH:0, JointSafetyStatus.NO_VALID_COMMAND:2,
          JointSafetyStatus.SOC_PROTECTIVE_P_ZERO:3}


def candidate(p=.1,q=.04,status=JointControlStatus.OK):
    return JointControlResult(status,p,q)


def build_safety_harness(directory):
    """Build actual source using existing tools; explicit local paths only."""
    directory.mkdir(parents=True,exist_ok=False)
    generated=directory/'generated';generated.mkdir()
    p=subprocess.run([str(MATIEC/'bin/iec2c'),'-I',str(MATIEC/'lib'),'-T',str(generated),
                      str(SOURCE)],capture_output=True,text=True,timeout=30)
    assert p.returncode==0,p.stderr
    fields=['XMEASUREMENTVALID','XESTIMATEDFEEDBACK','XWRITEUNRESOLVED','XSOLVERVALID',
            'RSOC','RLASTACKP','RLASTACKQ','RCANDIDATEP','RCANDIDATEQ']+[st for _,st in CFG]
    code=['#include <stdio.h>','#include "iec_std_lib.h"','#include "accessor.h"',
          '#include "POUS.h"','#include "POUS.c"','TIME __CURRENT_TIME;',
          'int main(void){',f'double x[{len(fields)}];','for(;;){',
          f'for(int j=0;j<{len(fields)};j++){{int rc=scanf(j ? ",%lf" : "%lf",&x[j]);if(rc!=1)return j==0?0:2;}}',
          'FB_BESS_JOINT_SAFETY_data__ fb={0};FB_BESS_JOINT_SAFETY_init__(&fb,0);fb.EN.value=1;']
    code += [f'fb.{field}.value=x[{i}];' for i,field in enumerate(fields)]
    code += ['FB_BESS_JOINT_SAFETY_body__(&fb);',
        'printf("%d,%d,%.9g,%.9g,%d,%d,%d\\n",fb.XVALID.value,fb.ISTATUS.value,',
        '(double)fb.RPCMD.value,(double)fb.RQCMD.value,fb.XRATETRUSTOVERRIDE.value,',
        'fb.XFEEDBACKESTIMATED.value,fb.XREQUIRESACK.value);','}','}']
    harness=directory/'harness.c';harness.write_text('\n'.join(code))
    binary=directory/'safety-st-runner'
    p=subprocess.run(['cc','-std=c11','-O2','-fsanitize=undefined','-fno-sanitize-recover=all',
        '-fno-math-errno','-I',str(generated),'-I',str(MATIEC/'lib/C'),str(harness),
        '-o',str(binary)],capture_output=True,text=True,timeout=30)
    assert p.returncode==0,p.stderr[-4000:]
    return binary,generated


def execute_safety(binary,cases):
    """cases: (measurement,candidate,config,write_unresolved); no history commits."""
    rows=[]
    for m,r,c,u in cases:
        fields=[int(m.input_valid),int(m.feedback_source=='estimated'),int(u),
                int(r is not None and r.status==JointControlStatus.OK),m.soc,m.p_previous,m.q_previous,
                r.p_cmd if r is not None and r.p_cmd is not None else 0,
                r.q_cmd if r is not None and r.q_cmd is not None else 0]
        fields += [getattr(c,key) for key,_ in CFG]
        rows.append(','.join(format(v,'.17g') for v in fields))
    p=subprocess.run([str(binary)],input='\n'.join(rows)+'\n',capture_output=True,text=True,timeout=15)
    assert p.returncode==0,p.stderr[-2000:]
    output=[dict(zip(('valid','status','p','q','override','estimated','requires_ack'),
                     [float(x) for x in row.split(',')])) for row in p.stdout.splitlines()]
    assert len(output)==len(cases)
    return output


@pytest.fixture(scope='module')
def actual_safety(tmp_path_factory):
    if not shutil.which('cc') or not (MATIEC/'bin/iec2c').is_file():
        pytest.skip('existing MatIEC/host compiler required; no installation')
    return build_safety_harness(tmp_path_factory.mktemp('joint-safety-st')/'build')


def check(row,m,r,c,u):
    ref=apply_joint_safety(m,r,c,write_unresolved=u)
    assert row['status']==STATUS[ref.status],(row,ref,m,r,c)
    assert bool(row['valid'])==ref.ok
    assert bool(row['override'])==ref.override
    assert bool(row['requires_ack'])==ref.requires_ack
    assert bool(row['estimated'])==(m.feedback_source=='estimated')
    if ref.ok:
        assert row['p']==pytest.approx(ref.p_cmd,abs=2e-7)
        assert row['q']==pytest.approx(ref.q_cmd,abs=2e-7)
        assert math.hypot(row['p'],row['q'])<=c.s_rated+2e-7
    return ref


C=JointControlConfig()
CASES=[
    (measurement(),candidate(),C,False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),None,C,False),
    (measurement(soc=.12,p_previous=.48,q_previous=.24),candidate(0,.08),C,False),
    (measurement(soc=.119,p_previous=0),candidate(.16,.08),C,False),
    (measurement(soc=.89,p_previous=-.48,q_previous=.24),None,C,False),
    (measurement(soc=.88,p_previous=0),candidate(-.16,.08),C,False),
    (measurement(soc=.119,p_previous=-.2),candidate(-.16,.08),C,False),
    (measurement(soc=.89,p_previous=.2),candidate(.16,.08),C,False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),candidate(float('nan'),.08),C,False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),candidate(.9,.08),C,False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),candidate(.16,.5),C,False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),candidate(.16,.08,JointControlStatus.SOLVER_FAILURE),C,False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),None,C,True),
    (measurement(soc=.119,p_previous=.48,q_previous=.24,input_valid=False),None,C,False),
    (measurement(soc=float('nan'),p_previous=.48,q_previous=.24),None,C,False),
    (measurement(soc=.119,p_previous=float('nan'),q_previous=.24),None,C,False),
    (measurement(soc=.119,p_previous=.9,q_previous=.24),None,C,False),
    (measurement(soc=.119,p_previous=.48,q_previous=.41),None,C,False),
    (measurement(),None,C,False),
    (measurement(),candidate(.1,.04,JointControlStatus.INFEASIBLE),C,False),
    (measurement(v=float('nan'),dt_s=0,soc=.119,p_previous=.48,q_previous=.24),None,C,False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),None,replace(C,w_voltage=float('nan')),False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),None,replace(C,q_max=.1),False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),candidate(.1,.04),replace(C,q_max=.1),False),
    (measurement(),candidate(.16,.16),replace(C,s_rated=.2),False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),None,replace(C,s_rated=.2),False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24),candidate(.1,.1),replace(C,s_rated=.2),False),
    (measurement(soc=.119,p_previous=.48,q_previous=.24,feedback_source='estimated'),None,C,False),
]


@pytest.mark.parametrize('case',CASES)
def test_real_st_safety_matches_independent_reference(actual_safety,case):
    row=execute_safety(actual_safety[0],[case])[0]
    check(row,*case)


def test_random_safe_snapshots_candidates_and_uncertainty_match(actual_safety):
    rng=random.Random(20261203);cases=[]
    for _ in range(256):
        m=measurement(soc=rng.choice((.05,.119,.3,.6,.89,.95)),p_previous=rng.uniform(-.7,.7),
                      q_previous=rng.uniform(0,.35),feedback_source=rng.choice(('estimated','measured')))
        r=candidate(rng.uniform(-.7,.7),rng.uniform(0,.35)) if rng.random()>.3 else None
        cases.append((m,r,C,rng.random()<.1))
    for row,case in zip(execute_safety(actual_safety[0],cases),cases):
        check(row,*case)


@pytest.mark.parametrize('config',[
    replace(C,p_min=-.9),replace(C,p_max=0),replace(C,q_min=-.1),replace(C,q_max=.5),
    replace(C,s_rated=0),replace(C,soc_discharge_min=.9),replace(C,p_max=float('nan')),
    replace(C,s_rated=float('inf')),
])
def test_invalid_protection_configuration_cannot_authorize_a_write(actual_safety,config):
    case=(measurement(soc=.1,p_previous=.48,q_previous=.24),None,config,False)
    row=execute_safety(actual_safety[0],[case])[0]
    check(row,*case)
    assert row['valid']==0 and row['override']==0 and row['requires_ack']==0


def test_safety_arm_object_has_no_external_dependencies(actual_safety,tmp_path):
    if not Path('/usr/bin/clang-20').exists():
        pytest.skip('existing LLVM20 required; no installation')
    generated=actual_safety[1]
    source=tmp_path/'safety-arm.c'
    source.write_text('#include "iec_std_lib.h"\n#include "accessor.h"\n#include "POUS.h"\n'
                      '#include "POUS.c"\nvoid joint_safety(FB_BESS_JOINT_SAFETY_data__*p)'
                      '{FB_BESS_JOINT_SAFETY_body__(p);}\n')
    obj=tmp_path/'safety.o'
    p=subprocess.run(['/usr/bin/clang-20','--target=armv7a-none-eabi','-mthumb',
        '-mcpu=cortex-a8','-mfpu=neon','-mfloat-abi=softfp','-ffixed-r9','-mno-unaligned-access',
        '-ffreestanding','-fno-builtin','-fno-math-errno','-fno-pic','-O2','-std=c11',
        '-I',str(generated),'-I',str(MATIEC/'lib/C'),'-c',str(source),'-o',str(obj)],
        capture_output=True,text=True,timeout=30)
    assert p.returncode==0,p.stderr[-4000:]
    nm=subprocess.run(['/usr/bin/llvm-nm-20','--undefined-only',str(obj)],capture_output=True,text=True,timeout=5)
    assert nm.returncode==0 and not nm.stdout.strip(),nm.stdout
