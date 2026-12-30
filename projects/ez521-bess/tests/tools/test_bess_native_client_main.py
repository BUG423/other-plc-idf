"""Execute the complete native MAIN with real generated ST/engine/raw HAL.

Only the four fixed native TCP functions, M8002 reader, interrupt hook and
D-area byte arrays are simulated. No strategy mirror, network or device is
used. Explicit host acceptance macros do not prove a physical NET2 binding,
loader acceptance, retained storage or a real 5 ms task/monotonic clock.
"""
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
HARNESS = r'''
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "bess_native_client_main.c"

volatile uint8_t PLCIDF_CLIENT_STORE[4000];
volatile uint8_t PLCIDF_CLIENT_IO[344];
volatile uint8_t PLCIDF_CLIENT_PUBLISH[24];
volatile uint8_t PLCIDF_CLIENT_DIAG[64];
TIME __CURRENT_TIME;

static unsigned first_value=1, first_reads, interrupts, calls, calls_this_scan;
static unsigned per_op[4], highs[4], starts[4], read_requests, p_requests, q_requests;
static unsigned fail_send, drop_p_ack, dispatch_fail, closes, forbid_send, forbid_open;
static unsigned dispatch_one, abandoned_p;
static unsigned scan_base, call_base;
static unsigned slow_read;
static unsigned max_receive;
static unsigned late_server_until;
static unsigned terminal_connect_failures;
static uint8_t stable[64], wire[128];
static size_t stable_length, wire_length, wire_position;
static double command_p, command_q;
static double measurements[7]={.94,.5,.2,.5,0,0,0};

uint32_t _HC_LD_DEV_MEM_READ_BITS(void *record) {
    const uint32_t *p=record;
    assert(p[0]==UINT32_MAX && p[1]==UINT32_C(0x06201802) && p[2]==1);
    first_reads++; unsigned result=first_value; first_value=0; return result;
}
uint32_t _HC_INTERRUPTFCBYST(void) { interrupts++; return 0; }
static void be16(uint8_t *p,unsigned value) {p[0]=(uint8_t)(value>>8);p[1]=(uint8_t)value;}
static unsigned getbe16(const uint8_t *p) {return ((unsigned)p[0]<<8)|p[1];}
static double getdouble(const uint8_t *p) {
    union {uint64_t u;double d;} value;value.u=0;
    for(unsigned j=0;j<8;j++)value.u=(value.u<<8)|p[j];
    return value.d;
}
static void make_response(void) {
    assert(stable_length>=12 && stable[2]==0 && stable[3]==0 && stable[6]==1);
    memcpy(wire,stable,8);wire_position=0;
    if(stable[7]==3) {
        assert(stable_length==12 && getbe16(stable+8)==0 && getbe16(stable+10)==28);
        read_requests++;be16(wire+4,59);wire[8]=56;wire_length=65;
        for(unsigned i=0;i<7;i++) {
            union {double d;uint64_t u;} value;value.d=measurements[i];
            for(unsigned j=0;j<8;j++)wire[9+8*i+j]=(uint8_t)(value.u>>(56-8*j));
        }
    } else {
        assert(stable[7]==16 && stable_length==21 && getbe16(stable+10)==4 && stable[12]==8);
        assert(getbe16(stable+4)==15);
        unsigned address=getbe16(stable+8);
        double value=getdouble(stable+13);assert(isfinite(value));
        if(address==28) {p_requests++;command_p=value;}
        else {assert(address==32 && p_requests==q_requests+1+abandoned_p);q_requests++;command_q=value;}
        be16(wire+4,6);memcpy(wire+8,stable+8,4);wire_length=12;
        if(drop_p_ack && address==28)wire_length=0;
    }
}
static int fake_call(unsigned op,const uint32_t *id) {
    static const unsigned en[4]={1020,1030,1040,1050};
    static const unsigned done[4]={1025,1032,1042,1051};
    static const unsigned busy[4]={1026,1033,1043,1052};
    static const unsigned error[4]={1027,1035,1045,1053};
    static const unsigned errorid[4]={1028,1036,1046,1054};
    static const unsigned transferred[4]={0,1034,1044,0};
    assert(op<4 && id && *id==UINT32_C(0x62010001)+op);
    calls++;calls_this_scan++;per_op[op]++;
    assert(calls_this_scan<=1); /* The complete MAIN, not only raw HAL. */
    if(dispatch_fail && op==0) return 9;
    if(!(io_read(en[op])&1u)) {
        assert(!(op==1 && io_read(busy[op]))); /* EN0 cannot cancel a busy send. */
        highs[op]=0;io_write(done[op],0);io_write(busy[op],0);
        io_write(error[op],0);io_write(errorid[op],0);
        if(transferred[op])io_write(transferred[op],0);
        return dispatch_one ? 1 : 0; /* Target1 is examined only in read-only probe. */
    }
    highs[op]++;
    if(highs[op]==1)starts[op]++;
    if(op==0) {
        assert(!forbid_open); /* EN0 retirement above cannot create a new socket. */
        /* Native DWORD parameter low WORD then high WORD, unlike Modbus BE. */
        assert(io_read(1021)==0x050d && io_read(1022)==0xc0a8);
        assert(io_read(1023)==502 && io_read(1024)==0);
        if (terminal_connect_failures) {
            terminal_connect_failures--;
            io_write(done[op],0);io_write(busy[op],0);
            io_write(error[op],1);io_write(errorid[op],113);
            return dispatch_one ? 1 : 0;
        }
        if (first_reads<late_server_until) {
            io_write(done[op],0);io_write(busy[op],1);
            return dispatch_one ? 1 : 0;
        }
        io_write(done[op],1);io_write(busy[op],1);return dispatch_one ? 1 : 0;
    }
    if(op==3) {closes++;io_write(done[op],1);return dispatch_one ? 1 : 0;}
    unsigned n=io_read(op==1?1031:1041);assert(n && n<=64);
    if(op==1) {
        assert(!forbid_send);
        if(highs[op]==1) {
            stable_length=n;
            for(unsigned i=0;i<n;i++)stable[i]=PLCIDF_CLIENT_IO[200+i];
        }
        assert(n==stable_length);
        for(unsigned i=0;i<n;i++)assert(stable[i]==PLCIDF_CLIENT_IO[200+i]);
        if(fail_send && stable[7]==16) {
            io_write(error[op],1);io_write(errorid[op],55);
            io_write(done[op],1);io_write(busy[op],0);io_write(transferred[op],3);
            return 0;
        }
        if(highs[op]==1) {io_write(busy[op],1);return dispatch_one ? 1 : 0;}
        make_response();io_write(done[op],1);io_write(busy[op],0);
        io_write(transferred[op],(uint16_t)n);return dispatch_one ? 1 : 0;
    }
    if(highs[op]==1 || wire_position==wire_length ||
       (slow_read && wire[7]==3 && highs[op]<25)) {
        io_write(busy[op],1);return dispatch_one ? 1 : 0;
    }
    size_t available=wire_length-wire_position;
    if(n>available)n=(unsigned)available;
    if(max_receive && n>max_receive)n=max_receive;
    for(unsigned i=0;i<n;i++)PLCIDF_CLIENT_IO[280+i]=wire[wire_position+i];
    wire_position+=n;io_write(done[op],1);io_write(busy[op],0);
    io_write(transferred[op],(uint16_t)n);return dispatch_one ? 1 : 0;
}
int TCP_CONNECT(const uint32_t *id) {return fake_call(0,id);}
int TCP_SEND(const uint32_t *id) {return fake_call(1,id);}
int TCP_RECEIVE(const uint32_t *id) {return fake_call(2,id);}
int TCP_CLOSE(const uint32_t *id) {return fake_call(3,id);}
static struct client_state load_state(void) {
    struct client_state s;uint8_t *p=(uint8_t *)&s;
    for(size_t i=0;i<sizeof(s);i++)p[i]=PLCIDF_CLIENT_STORE[i];
    return s;
}
static void save_state(const struct client_state *s) {
    const uint8_t *p=(const uint8_t *)s;
    for(size_t i=0;i<sizeof(*s);i++)PLCIDF_CLIENT_STORE[i]=p[i];
}
static unsigned pubword(volatile uint8_t *p,unsigned i) {return p[2*i]|((unsigned)p[2*i+1]<<8);}
static uint32_t pubu32(volatile uint8_t *p,unsigned i) {return (pubword(p,i)<<16)|pubword(p,i+1);}
static float legacy_context_real(unsigned i) {
    union {uint32_t bits;float value;} real;
    real.bits=pubu32(PLCIDF_CLIENT_IO+120,i);return real.value;
}
__attribute__((noinline)) static void different_stack(unsigned depth) {
    volatile unsigned char stack_pad[131];stack_pad[0]=(unsigned char)depth;
    if(depth)different_stack(depth-1);else MAIN();
    assert(stack_pad[0]==(unsigned char)depth);
}
static void scan(unsigned depth) {
    calls_this_scan=0;different_stack(depth);
    struct client_state s=load_state();
    if(s.scans==1) {scan_base=first_reads-1;call_base=calls-calls_this_scan;}
    assert(first_reads==interrupts && s.scans==first_reads-scan_base && s.nominal_ms==5*s.scans);
    assert(s.control.monitor.scans==(PLCIDF_CLIENT_READ_ONLY_PROBE ? 0 : s.scans));
    assert(pubu32(PLCIDF_CLIENT_PUBLISH,0)>0);
    assert(pubu32(PLCIDF_CLIENT_PUBLISH,0)==pubu32(PLCIDF_CLIENT_PUBLISH,10));
    assert(pubu32(PLCIDF_CLIENT_DIAG,0)==pubu32(PLCIDF_CLIENT_DIAG,30));
    assert(pubword(PLCIDF_CLIENT_DIAG,29)==0); /* No claimed physical clock. */
    assert(s.raw.invoke_count==calls-call_base);
    if(slow_read && s.engine.monitor.read_generation &&
       s.engine.monitor.state>=BESS_MB_OPEN_BEGIN &&
       s.engine.monitor.state<=BESS_MB_WAIT_PERIOD) {
        /* A healthy read slower than the old100ms hold must not arm a core
         * reset between source generations. Real faults still use gating. */
        assert(!s.control.mailbox.XRESETPENDING.value);
    }
}
int main(int argc,char **argv) {
    assert(argc==2);unsigned scenario=(unsigned)atoi(argv[1]);
    for(unsigned i=0;i<4000;i++)PLCIDF_CLIENT_STORE[i]=0xa5;
    if(scenario==1)fail_send=1;
    if(scenario==2 || scenario==17)drop_p_ack=1;
    if(scenario==4)dispatch_fail=1;
    if(scenario==5)max_receive=11;
    if(scenario==6)first_value=0; /* Bad magic alone must initialize safely. */
    if(scenario==7 || scenario==15 || scenario==16) {
        /* User's simulation demo restart starts a fresh read-first session;
         * old UNKNOWN/PARTIAL/IN_FLIGHT values must not be replayed. */
        struct client_state prior;memset(&prior,0,sizeof(prior));
        prior.magic=UINT32_C(0x42434c50);prior.version=4;
        prior.scans=200;prior.nominal_ms=1000;
        prior.engine.monitor.state=scenario==15?BESS_MB_PARTIAL_LOCKED:
            (scenario==16?BESS_MB_TX_P:BESS_MB_UNKNOWN_LOCKED);
        prior.engine.monitor.p_outcome=scenario==15?BESS_MB_ACKNOWLEDGED:
            (scenario==16?BESS_MB_IN_FLIGHT:BESS_MB_UNKNOWN);
        prior.engine.monitor.q_outcome=scenario==15?BESS_MB_UNKNOWN:BESS_MB_NOT_SENT;
        prior.engine.monitor.p_cmd=.7f;prior.engine.monitor.q_cmd=.37f;
        prior.acknowledged_p=.7f;prior.acknowledged_q=.37f;
        memset(prior.engine.tx,0xa5,sizeof(prior.engine.tx));
        for(unsigned j=0;j<sizeof(PLCIDF_CLIENT_IO);j++)PLCIDF_CLIENT_IO[j]=0xa5;
        save_state(&prior);
    }
    if(scenario==8 || scenario==9 || scenario==10)dispatch_one=1;
    if(scenario==11)slow_read=1;
    if(scenario==12) {
        measurements[0]=.8870623427297492;measurements[1]=1.9578836876427383;
        measurements[2]=.2789434263794131;measurements[3]=1.6398096405721376;
    }
    if(scenario==13)late_server_until=350;
    if(scenario==14)terminal_connect_failures=2;
    scan(0);struct client_state s=load_state();
    assert(s.magic==UINT32_C(0x42434c50) && s.version==PLCIDF_CLIENT_STATE_VERSION && s.scans==1 && s.nominal_ms==5);
    if(scenario==7 || scenario==15 || scenario==16) {
        assert(s.engine.monitor.p_outcome==BESS_MB_NOT_SENT && s.engine.monitor.q_outcome==BESS_MB_NOT_SENT);
        assert(!s.engine.config.previous_write_unresolved && s.acknowledged_p==0 && s.acknowledged_q==0);
        assert(s.engine.monitor.read_generation==0 && p_requests==0 && q_requests==0);
        for(unsigned j=0;j<40;j++)assert(PLCIDF_CLIENT_IO[j]==0); /* Old socket cleared. */
        for(unsigned j=200;j<264;j++)assert(PLCIDF_CLIENT_IO[j]==0); /* No old TX buffer. */
        for(unsigned j=0;j<100 && !s.engine.monitor.read_generation;j++) {
            assert(p_requests==0 && q_requests==0);
            scan(j%4);s=load_state();
        }
        assert(s.engine.monitor.read_generation==1 && read_requests==1);
        assert(p_requests==0 && q_requests==0); /* Fresh FC03 precedes first FC16. */
    }
    if(scenario==17) {
        /* Real generated ST plus the actual raw HAL must recover on its own
         * after an unacknowledged P write, without M8002 or any host command. */
        for(unsigned j=0;j<1000 && s.engine.monitor.state!=BESS_MB_UNKNOWN_LOCKED;j++) {
            scan(j%4);s=load_state();
        }
        assert(s.engine.monitor.state==BESS_MB_UNKNOWN_LOCKED && p_requests==1 && q_requests==0);
        assert(s.engine.monitor.p_outcome==BESS_MB_UNKNOWN);
        drop_p_ack=0;abandoned_p=1;unsigned old_reads=read_requests;
        for(unsigned j=0;j<180;j++) {scan(j%4);assert(read_requests==old_reads);}
        for(unsigned j=0;j<1000 && s.engine.monitor.completed_cycles<1;j++) {
            scan(j%4);s=load_state();
            if(read_requests==old_reads)assert(p_requests==1 && q_requests==0);
        }
        assert(first_value==0 && s.engine.monitor.completed_cycles>=1);
        assert(read_requests>old_reads && p_requests>=2 && q_requests>=1);
        assert(s.engine.monitor.p_outcome==BESS_MB_ACKNOWLEDGED && s.engine.monitor.q_outcome==BESS_MB_ACKNOWLEDGED);
        return 0;
    }
    if(scenario==3) {
        /* Stored stack pointers/functions are repaired before any next use. */
        s.raw.io.context=(void *)(uintptr_t)UINTPTR_MAX;
        s.raw.io.invoke=0;s.engine.hal_context=0;s.engine.hal.send_some=0;
        save_state(&s);
    }
    unsigned i;
    for(i=0;i<800;i++) {
        scan(i%4);s=load_state();
        if((PLCIDF_CLIENT_READ_ONLY_PROBE && s.engine.monitor.read_generation) ||
           s.engine.monitor.completed_cycles>=(scenario==12 ? 10u : 1u) || s.engine.monitor.state==BESS_MB_UNKNOWN_LOCKED ||
           s.engine.monitor.state==BESS_MB_FAULT_LOCKED)break;
    }
    assert(i<800);
    if(scenario==7 || scenario==15 || scenario==16) {
        assert(s.engine.monitor.completed_cycles==1 && p_requests==1 && q_requests==1);
        assert(command_p==0 && command_q>.299 && command_q<.301);
        assert(command_p!=.7f && command_q!=.37f); /* Original ST recomputed, no replay. */
    } else if(scenario==12) {
        assert(PLCIDF_CLIENT_SLX_BESS_MODEL && measurements[4]==0);
        assert(s.bess_model.steps>40 && s.bess_model.q_ess>=.38f);
        assert(s.bess_model.soc<.6f && s.bess_model.p_ess>0);
        assert(command_p>0 && command_p<=.800001 && command_q>.399);
        assert(s.control.mailbox.RHELDSOC.value==0); /* Wire placeholder stays a placeholder. */
        assert(s.control.mailbox.RCORESOC.value>0.12f);
        assert(s.acknowledged_p>0 && s.acknowledged_q>.399f);
        /* USB schema2 reports exactly the generated ST's used inputs and
         * outputs, not wire placeholders or the post-step model state. */
        volatile uint8_t *context=PLCIDF_CLIENT_IO+120;
        assert(pubu32(context,0)>0 && pubu32(context,0)==pubu32(context,38));
        assert(pubword(context,2)==2 && pubword(context,3)==7);
        assert(pubu32(context,4)==s.control.monitor.last_generation);
        assert(pubu32(context,6)==s.engine.monitor.completed_cycles);
        assert(pubu32(context,8)==(uint32_t)s.control.monitor.consumed_sequence);
        assert(legacy_context_real(10)==s.control.mailbox.RHELDVPU.value);
        assert(legacy_context_real(12)==s.control.mailbox.RHELDPLINE.value);
        assert(legacy_context_real(14)==s.control.mailbox.RHELDQLINE.value);
        assert(legacy_context_real(16)==s.control.mailbox.RHELDLOADING.value);
        assert(legacy_context_real(18)==s.control.mailbox.RCORESOC.value && legacy_context_real(18)>.12f);
        assert(legacy_context_real(20)==s.control.mailbox.RCOREPESS.value);
        assert(legacy_context_real(22)==s.control.mailbox.RCOREQESS.value);
        assert(legacy_context_real(18)!=s.bess_model.soc); /* Actual pre-step SOC. */
        assert(legacy_context_real(24)==s.control.monitor.p_cmd);
        assert(legacy_context_real(26)==s.control.monitor.q_cmd);
        assert(legacy_context_real(28)==s.acknowledged_p && legacy_context_real(30)==s.acknowledged_q);
        assert(pubword(context,32)==(uint16_t)s.control.monitor.mode);
        assert(pubword(context,33)==(uint16_t)s.engine.monitor.p_outcome);
        assert(pubword(context,34)==(uint16_t)s.engine.monitor.q_outcome);
        assert(pubword(context,35)==(uint16_t)s.control.monitor.error);
        assert(pubu32(context,36)==s.control.monitor.submissions);
    } else if(scenario==13 || scenario==14) {
        assert(PLCIDF_CLIENT_STARTUP_RECONNECT && starts[0]>=(scenario==14 ? 3u : 2u));
        assert(s.engine.monitor.completed_cycles==1 && s.engine.monitor.read_recoveries>=(scenario==14 ? 2u : 1u));
        assert(p_requests==1 && q_requests==1 && command_p==0);
    } else if(PLCIDF_CLIENT_READ_ONLY_PROBE) {
        assert(s.engine.monitor.read_generation==1 && read_requests==1);
        assert(p_requests==0 && q_requests==0 && s.control.monitor.submissions==0);
        assert(s.engine.monitor.tx_bytes==12 && s.engine.monitor.rx_bytes==65);
        for(unsigned j=0;j<100;j++)scan(j%4);
        s=load_state();
        assert(s.engine.monitor.state==BESS_MB_STOPPED && closes==1);
        assert(p_requests==0 && q_requests==0 && read_requests==1);
        assert(pubword(PLCIDF_CLIENT_DIAG,23)==0);
    } else if(scenario==1 || scenario==2) {
        assert(s.engine.monitor.state==BESS_MB_UNKNOWN_LOCKED);
        assert(s.engine.monitor.p_outcome==BESS_MB_UNKNOWN && s.engine.monitor.q_outcome==BESS_MB_NOT_SENT);
        unsigned sends=per_op[1],connects=starts[0];forbid_send=1;forbid_open=1;
        for(unsigned j=0;j<100;j++)scan(j%4);
        s=load_state();assert(per_op[1]==sends && starts[0]==connects && q_requests==0);
        assert(s.engine.monitor.state==BESS_MB_UNKNOWN_LOCKED && closes==1);
        assert(!(pubword(PLCIDF_CLIENT_PUBLISH,4)&2));
    } else if(scenario==4 || scenario==9) {
        assert(s.engine.monitor.state==BESS_MB_FAULT_LOCKED && starts[1]==0);
        assert(s.last_dispatch_result==(scenario==9 ? 1 : 9) || s.raw.operation==BESS_RAW_CLOSE);
    } else {
        assert(s.engine.monitor.completed_cycles==1 && p_requests==1 && q_requests==1);
        assert(s.engine.monitor.p_outcome==BESS_MB_ACKNOWLEDGED && s.engine.monitor.q_outcome==BESS_MB_ACKNOWLEDGED);
        assert(command_p==0 && command_q>.299 && command_q<.301);
        assert(s.control.mailbox.RHELDSOC.value==0); /* Actual SOC is not fabricated. */
        unsigned sends=per_op[1],connects=starts[0];
        for(unsigned j=0;j<100;j++)scan(j%4);
        s=load_state();
        if(PLCIDF_CLIENT_MAX_CYCLES) {
            assert(s.engine.monitor.completed_cycles==1 && s.engine.monitor.state==BESS_MB_STOPPED);
            assert(per_op[1]==sends && starts[0]==connects && closes==1);
            assert(!(pubword(PLCIDF_CLIENT_PUBLISH,4)&2));
        } else {
            assert(s.engine.monitor.completed_cycles>=2 && p_requests>=2 && q_requests>=2);
            assert(starts[0]==1); /* Continuous cycles share the same connection. */
        }
    }
    return 0;
}
'''


@pytest.fixture(scope='module')
def native_main(tmp_path_factory):
    compiler = shutil.which('cc')
    matiec = Path.home() / '.cache/plcidf/matiec'
    if not compiler or not (matiec / 'bin/iec2c').is_file():
        pytest.skip('existing MatIEC and host C compiler required; no installation')
    output = tmp_path_factory.mktemp('complete-native-main')
    generated = output / 'generated'; generated.mkdir()
    subprocess.run([str(matiec / 'bin/iec2c'), '-I', str(matiec / 'lib'), '-T', str(generated),
                    str(ROOT / 'application/main.st')],
                   check=True, capture_output=True, text=True, timeout=30)
    source = output / 'harness.c'; source.write_text(HARNESS)
    binaries = {}
    for mode in (1, 0, 'probe', 'target-one', 'target-one-continuous', 'model', 'reconnect', 'auto-recovery'):
        probe = mode == 'probe'
        target_one = mode in ('target-one', 'target-one-continuous')
        max_cycles = 0 if mode in (0, 'target-one-continuous', 'model', 'auto-recovery') else 1
        binary = output / f'main-cycle-limit-{mode}'
        result = subprocess.run([compiler, '-std=c11', '-O2', '-fno-math-errno',
            '-Werror=implicit-function-declaration', '-Werror=incompatible-pointer-types',
            '-fsanitize=undefined', '-fno-sanitize-recover=all',
            f'-DPLCIDF_CLIENT_ENABLE={0 if probe else 1}',
            f'-DPLCIDF_CLIENT_MAX_CYCLES={1 if probe else max_cycles}',
            f'-DPLCIDF_CLIENT_READ_ONLY_PROBE={1 if probe else 0}',
            f'-DPLCIDF_CLIENT_TARGET_DISPATCH_RETURN={1 if target_one else 0}',
            f'-DPLCIDF_CLIENT_SLX_BESS_MODEL={1 if mode=="model" else 0}',
            f'-DPLCIDF_CLIENT_STARTUP_RECONNECT={1 if mode in ("reconnect", "auto-recovery") else 0}',
            '-I', str(ROOT / 'tools'), '-I', str(generated), '-I', str(matiec / 'lib/C'),
            str(source), *[str(ROOT / 'tools' / (stem + '.c')) for stem in (
                'bess_native_modbus_client', 'bess_native_raw_tcp_hal',
                'bess_native_client_control_adapter', 'bess_native_bess_model')], '-lm', '-o', str(binary)],
            capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr[-6000:]
        binaries[mode] = binary
    return binaries


@pytest.mark.parametrize('scenario', range(8), ids=[
    'one-cycle-p-q-ack-then-stop', 'send-error-locks-unknown-100-scans-no-replay',
    'missing-p-ack-locks-unknown-100-scans-no-replay',
    'persistent-stack-contexts-repaired', 'nonzero-native-dispatch-is-failure',
    'partial-receive-whole-main', 'bad-magic-initializes-without-firstscan',
    'm8002-demo-restart-discards-old-unknown-reads-before-new-write',
])
def test_actual_complete_main(native_main, scenario):
    result = subprocess.run([str(native_main[1]), str(scenario)], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_actual_complete_main_continues_next_cycle(native_main):
    result = subprocess.run([str(native_main[0]), '0'], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_read_only_probe_observes_target_one_without_business_writes(native_main):
    result = subprocess.run([str(native_main['probe']), '8'], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_target_one_is_still_rejected_by_business_image(native_main):
    result = subprocess.run([str(native_main[1]), '9'], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('mode', ['target-one', 'target-one-continuous'])
def test_explicit_target_one_profile_runs_original_st_and_separate_ack_pairs(native_main, mode):
    result = subprocess.run([str(native_main[mode]), '10'], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_healthy_slow_reads_preserve_control_state_between_generations(native_main):
    result = subprocess.run([str(native_main[0]), '11'], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_four_measurements_original_bess_model_enables_active_support(native_main):
    result = subprocess.run([str(native_main['model']), '12'], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_late_tcp_server_recovers_without_cpu_restart(native_main):
    result = subprocess.run([str(native_main['reconnect']), '13'], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_terminal_connect_disposal_retries_then_runs_without_empty_socket_close(native_main):
    result = subprocess.run([str(native_main['reconnect']), '14'], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('scenario',[15,16],ids=['old-partial','old-inflight'])
def test_demo_restart_reads_fresh_before_new_commands_without_replaying_retained_attempt(native_main,scenario):
    result = subprocess.run([str(native_main[1]),str(scenario)],capture_output=True,text=True,timeout=5)
    assert result.returncode == 0,result.stderr


def test_live_unknown_write_recovers_with_fresh_read_without_cpu_or_usb(native_main):
    result = subprocess.run([str(native_main['auto-recovery']), '17'], capture_output=True,
                            text=True, timeout=5)
    assert result.returncode == 0, result.stderr
