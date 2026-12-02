"""Link the actual MatIEC-generated original ST to the actual C engine.

The C fixture supplies only a deterministic network HAL and measurement cases;
there is no Python or C mirror of the control algorithm. Host virtual scan
times are explicit test inputs, not hardware scheduling/transport evidence.
"""
import importlib.util
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('adapter_engine_fake_fixture',
    Path(__file__).with_name('test_bess_native_modbus_client.py'))
ENGINE_TESTS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ENGINE_TESTS)
FAKE = ENGINE_TESTS.HARNESS.split('int main(', 1)[0]
HARNESS = FAKE + r'''
#include "bess_native_client_control_adapter.h"
TIME __CURRENT_TIME;
double iec_lib_sqrt(double value) { return sqrt(value); }
static uint64_t scan_id;
static void setup(struct bess_control_adapter*a,struct bess_mb_client*c,struct fake*f) {
    cfg=(struct bess_mb_config){500,200,1000,3,0,0};init(c,f);f->limit=64;
    assert(bess_control_init(a,20));scan_id=0;
}
static void scan(struct bess_control_adapter*a,struct bess_mb_client*c,struct fake*f,
                 uint64_t t,unsigned enable) {
    tick(c,f,t);
    assert(bess_control_scan(a,c,scan_id++,t,t,(uint8_t)enable));
}
static uint64_t first_cycle(struct bess_control_adapter*a,struct bess_mb_client*c,
                            struct fake*f) {
    for(uint64_t t=0;t<1000;t+=5) {
        scan(a,c,f,t,1);
        if(c->monitor.completed_cycles)return t;
        assert(!is_locked(c));
    }assert(0);return 0;
}
int main(int argc,char**argv) {
    assert(argc==2);int scenario=atoi(argv[1]);
    struct bess_control_adapter a;struct bess_mb_client c;struct fake f;
    setup(&a,&c,&f);
    if(scenario>=0 && scenario<=6) {
        const double cases[7][7]={
            {1,.5,.2,.5,.6,0,0}, {.94,.5,.2,.5,.6,0,0},
            {1,1.2,.2,1.1,.6,0,0}, {1,-1.2,.2,1.1,.6,0,0},
            {1,1.2,.2,1.1,.11,0,0}, {1,-1.2,.2,1.1,.89,0,0},
            {.94,.5,.2,.5,0,0,0}};
        const unsigned modes[7]={0,1,2,3,0,0,1};
        memcpy(f.values,cases[scenario],sizeof(f.values));
        first_cycle(&a,&c,&f);
        assert(a.monitor.source_frames==1 && a.monitor.submissions==1);
        assert(a.monitor.submitted_generation==1 && c.monitor.submissions==1);
        assert(c.monitor.mode==modes[scenario] && f.writes==2);
        assert(a.mailbox.RHELDSOC.value==(float)cases[scenario][4]);
        if(scenario==1 || scenario==6)assert(f.write_values[1]>.299 && f.write_values[1]<.301);
        if(scenario==2)assert(f.write_values[0]>.168 && f.write_values[0]<.169);
        if(scenario==3)assert(f.write_values[0]<-.168 && f.write_values[0]>-.169);
        if(scenario==0 || scenario==4 || scenario==5)
            assert(f.write_values[0]==0 && f.write_values[1]==0);
    } else if(scenario==7) {
        for(uint64_t t=0;t<100;t+=5) {
            scan(&a,&c,&f,t,1);
            if(a.monitor.source_frames) {
                assert(a.monitor.consumed_sequence==1 && a.monitor.output_flags==0);
                assert(c.monitor.submissions==0 && a.monitor.pending_generation==1);
                scan(&a,&c,&f,t+5,1);
                assert(a.monitor.output_flags==3 && c.monitor.submissions==1);
                assert(a.monitor.consumed_sequence==a.pending_sequence);
                assert(c.monitor.state==BESS_MB_TX_P);break;
            }
        }
        assert(a.monitor.submissions==1);
    } else if(scenario==8) {
        first_cycle(&a,&c,&f);
        for(uint64_t t=55;t<=150;t+=5)scan(&a,&c,&f,t,1);
        assert(a.monitor.source_frames==1 && a.monitor.submissions==1);
        assert(a.monitor.age_scans>=20 && !(a.monitor.output_flags&2));
        assert(a.monitor.p_cmd==0 && a.monitor.q_cmd==0);
        assert(a.monitor.scans==scan_id); /* One original FB call on EVERY scan. */
    } else if(scenario==9) {
        first_cycle(&a,&c,&f);
        for(uint64_t t=55;t<700 && c.monitor.completed_cycles<2;t+=5)scan(&a,&c,&f,t,1);
        assert(a.monitor.source_frames==2 && a.monitor.submissions==2);
        assert(a.monitor.submitted_generation==2 && c.monitor.completed_cycles==2);
        assert(a.monitor.input_sequence==2 && a.monitor.consumed_sequence==2);
    } else if(scenario==10) {
        f.mutation=7;f.mutate_request=1;
        for(uint64_t t=0;t<100;t+=5)scan(&a,&c,&f,t,1);
        assert(c.monitor.state==BESS_MB_FAULT_LOCKED && a.monitor.source_frames==0);
        assert(!a.mailbox.FBBESS.XINITIALIZED.value && f.writes==0);
    } else if(scenario==11) {
        f.drop_request=2;
        uint64_t t;
        for(t=0;t<500;t+=5) {scan(&a,&c,&f,t,1);if(is_locked(&c))break;}
        assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED && f.writes==1);
        int count=a.mailbox.FBBESS.IESTIMATORCOUNT.value;
        for(uint64_t later=t+5;later<t+100;later+=5)scan(&a,&c,&f,later,1);
        assert(a.mailbox.FBBESS.IESTIMATORCOUNT.value==count);
        assert(a.monitor.invalid_gate && !(a.monitor.output_flags&2));
        assert(a.monitor.submissions==1 && f.writes==1 && f.opens==1);
    } else if(scenario==12) {
        scan(&a,&c,&f,0,0);
        assert(c.monitor.state==BESS_MB_STOPPED && f.writes==0 && !a.monitor.business_enable);
        for(uint64_t t=5;t<100;t+=5)scan(&a,&c,&f,t,1);
        assert(c.monitor.state==BESS_MB_STOPPED && a.monitor.source_frames==0);
    } else if(scenario==13) {
        uint64_t t;
        for(t=0;t<100;t+=5) {scan(&a,&c,&f,t,1);if(c.monitor.state==BESS_MB_RX_P)break;}
        scan(&a,&c,&f,t+5,0);
        assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED && f.writes==1);
        assert(a.monitor.invalid_gate && a.monitor.p_cmd==0 && a.monitor.q_cmd==0);
    } else if(scenario==14) {
        f.values[5]=.07;f.values[6]=.03;
        first_cycle(&a,&c,&f);
        assert(a.mailbox.RHELDVPU.value==(float)f.values[0]);
        assert(a.mailbox.RHELDPLINE.value==(float)f.values[1]);
        assert(a.mailbox.RHELDQLINE.value==(float)f.values[2]);
        assert(a.mailbox.RHELDLOADING.value==(float)f.values[3]);
        assert(a.mailbox.RHELDSOC.value==(float)f.values[4]);
        assert(a.mailbox.RHELDPESS.value==(float)f.values[5]);
        assert(a.mailbox.RHELDQESS.value==(float)f.values[6]);
    } else if(scenario==15) {
        scan(&a,&c,&f,0,1);
        uint64_t calls=a.monitor.scans;
        assert(!bess_control_scan(&a,&c,0,0,0,1));
        assert(a.monitor.scans==calls && a.monitor.fault_latched);
        assert(a.monitor.error==BESS_CONTROL_SCAN_ORDER && f.writes==0);
    } else if(scenario==16) {
        assert(!bess_control_init(&a,0));assert(!bess_control_init(&a,32768));
    } else if(scenario==17) {
        first_cycle(&a,&c,&f);
        a.monitor.input_sequence=INT32_MAX-1;
        for(uint64_t t=55;t<600;t+=5)scan(&a,&c,&f,t,1);
        assert(a.monitor.fault_latched && a.monitor.error==BESS_CONTROL_SEQUENCE_EXHAUSTED);
        assert(a.monitor.invalid_gate && !(a.monitor.output_flags&2));
        assert(f.writes==2); /* No new write after local sequence exhaustion. */
    } else assert(0);
    return 0;
}
'''


@pytest.fixture(scope='module')
def actual_st_adapter(tmp_path_factory):
    compiler = shutil.which('cc')
    matiec = Path.home() / '.cache/plcidf/matiec'
    if not compiler or not (matiec / 'bin/iec2c').is_file():
        pytest.skip('existing host C and MatIEC toolchain required; no installation')
    path = tmp_path_factory.mktemp('actual-st-client-adapter')
    generated = path / 'generated';generated.mkdir()
    subprocess.run([str(matiec / 'bin/iec2c'), '-I', str(matiec / 'lib'),
                    '-T', str(generated),
                    str(ROOT / 'examples/open_linux/bess_supervisor/mailbox/main.st')],
                   check=True, capture_output=True, text=True, timeout=30)
    source = path / 'harness.c';source.write_text(HARNESS)
    binary = path / 'harness'
    subprocess.run([compiler, '-std=c11', '-O2', '-fno-math-errno',
        '-Werror=implicit-function-declaration', '-Werror=incompatible-pointer-types',
        '-fsanitize=undefined', '-fno-sanitize-recover=all',
        '-I', str(ROOT / 'tools'), '-I', str(generated), '-I', str(matiec / 'lib/C'),
        str(source), str(ROOT / 'tools/bess_native_modbus_client.c'),
        str(ROOT / 'tools/bess_native_client_control_adapter.c'), '-lm', '-o', str(binary)],
        check=True, capture_output=True, text=True, timeout=30)
    return binary, generated


@pytest.mark.parametrize('scenario', range(18), ids=[
    'normal', 'low-voltage', 'forward-overload', 'reverse-overload',
    'low-soc-blocks-discharge', 'high-soc-blocks-charge', 'soc-zero-is-not-invented',
    'first-valid-resets-before-submit', 'held-input-runs-real-st-timeout',
    'new-generation-after-timeout-reinitializes', 'read-failure-never-computes',
    'unknown-write-freezes-core-no-replay', 'explicit-disable-no-implicit-start',
    'disable-inflight-write-is-unknown', 'all-seven-map-unchanged',
    'duplicate-scan-does-not-run-core', 'timeout-config-no-default',
    'sequence-exhaustion-reserves-invalidation',
])
def test_engine_with_actual_original_st(actual_st_adapter, scenario):
    subprocess.run([str(actual_st_adapter[0]), str(scenario)], check=True,
                   capture_output=True, text=True, timeout=5)


def test_actual_st_adapter_arm_object_dependencies(actual_st_adapter, tmp_path):
    """The real ST compiles for the same target; this does not prove loading.

    An independently supplied math runtime is an explicit integration boundary.
    The three engine APIs below are the only other permitted undefined symbols;
    no hidden socket/device call or host libc helper is introduced by the glue.
    """
    compiler = Path('/usr/bin/clang-20')
    nm = Path('/usr/bin/llvm-nm-20')
    if not compiler.is_file() or not nm.is_file():
        pytest.skip('existing ARM Clang/llvm-nm required; no installation')
    matiec = Path.home() / '.cache/plcidf/matiec'
    output = tmp_path / 'actual-st-adapter.o'
    subprocess.run([
        str(compiler), '--target=armv7a-none-eabi', '-mthumb', '-mcpu=cortex-a8',
        '-mfpu=neon', '-mfloat-abi=softfp', '-ffixed-r9', '-mno-unaligned-access',
        '-ffreestanding', '-fno-builtin', '-fno-pic', '-fno-math-errno',
        '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
        '-fno-stack-protector', '-O2', '-std=c11', '-Werror=literal-range',
        '-isystem', str(matiec / 'lib/C'), '-I', str(actual_st_adapter[1]),
        '-I', str(ROOT / 'tools'), '-c',
        str(ROOT / 'tools/bess_native_client_control_adapter.c'), '-o', str(output),
    ], check=True, capture_output=True, text=True, timeout=30)
    assert output.read_bytes()[16:20] == bytes([1, 0, 40, 0])
    undefined = subprocess.run([str(nm), '-u', str(output)], check=True,
                              capture_output=True, text=True, timeout=5)
    assert {line.split()[-1] for line in undefined.stdout.splitlines()} == {
        'bess_mb_get_sample', 'bess_mb_stop', 'bess_mb_submit_commands', 'iec_lib_sqrt',
    }
