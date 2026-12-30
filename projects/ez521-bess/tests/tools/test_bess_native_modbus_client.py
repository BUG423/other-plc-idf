"""Compile/execute the actual C protocol engine with a deterministic fake HAL.

No sockets, PLC, runtime ABI or physical port routing are used. Canned outputs
stand in for the separately integrated original ST; these tests do not prove
ST execution, device command application or hard-real-time timing.
"""
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
HARNESS = r'''
#include "bess_native_modbus_client.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

struct fake {
    unsigned opens, closes, io_calls, req_count, writes, limit, polls;
    unsigned mutation, mutate_request, drop_request, send_failure;
    unsigned open_failures, recv_failures, close_delay, close_remaining;
    unsigned close_waiting, close_stall, close_error, close_polls;
    unsigned req_used, reply_len, reply_used;
    uint8_t req[65], reply[65];
    uint16_t addresses[8], counts[8];
    double write_values[8], values[7];
};
static void be16(uint8_t *p,unsigned x) { p[0]=(uint8_t)(x>>8);p[1]=(uint8_t)x; }
static unsigned rd16(const uint8_t *p) { return ((unsigned)p[0]<<8)|p[1]; }
static void put_double(uint8_t *p,double d) {
    union { double d; uint64_t u; } v;v.d=d;
    for(unsigned i=0;i<8;i++)p[i]=(uint8_t)(v.u>>(56-8*i));
}
static double read_double(const uint8_t *p) {
    union { double d; uint64_t u; } v;v.u=0;
    for(unsigned i=0;i<8;i++)v.u=(v.u<<8)|p[i];
    return v.d;
}
static void reply(struct fake *f) {
    unsigned fc=f->req[7];
    f->req_count++;
    if(f->req_count<=8) {
        f->addresses[f->req_count-1]=(uint16_t)rd16(f->req+8);
        f->counts[f->req_count-1]=(uint16_t)rd16(f->req+10);
    }
    if(fc==16) {
        f->writes++;
        assert(rd16(f->req+10)==4 && f->req[12]==8);
        if(f->writes<=8)f->write_values[f->writes-1]=read_double(f->req+13);
    } else assert(fc==3 && rd16(f->req+8)==0 && rd16(f->req+10)==28);
    memcpy(f->reply,f->req,8);
    if(fc==3) {
        be16(f->reply+4,59);f->reply[8]=56;f->reply_len=65;
        for(unsigned i=0;i<7;i++)put_double(f->reply+9+8*i,f->values[i]);
    } else { be16(f->reply+4,6);memcpy(f->reply+8,f->req+8,4);f->reply_len=12; }
    if(f->mutation && (!f->mutate_request || f->mutate_request==f->req_count)) {
        switch(f->mutation) {
        case 1:f->reply[1]^=1;break;
        case 2:f->reply[6]=2;break;
        case 3:f->reply[3]=1;break;
        case 4:f->reply[7]=4;break;
        case 5:be16(f->reply+4,0xffff);break;
        case 6:f->reply[8]=54;break;
        case 7:be16(f->reply+4,3);f->reply[7]=(uint8_t)(fc|128);f->reply[8]=3;f->reply_len=9;break;
        case 8:f->reply[9]^=1;break;
        case 9:f->reply[11]=3;break;
        case 10:be16(f->reply+4,3);f->reply[7]=(uint8_t)(fc|128);f->reply[8]=5;f->reply_len=9;break;
        case 11:be16(f->reply+4,2);f->reply_len=8;break;
        }
    }
    if(f->drop_request==f->req_count)f->reply_len=0;
    f->reply_used=0;f->req_used=0;
}
static int open_begin(void *p,unsigned iface,const uint8_t ip[4],uint16_t port) {
    struct fake*f=p;f->io_calls++;f->opens++;
    assert(!f->close_waiting);
    assert(iface==2 && port==502 && ip[0]==192 && ip[1]==168 && ip[2]==5 && ip[3]==13);
    if(f->open_failures) { f->open_failures--;return -1; }
    return f->polls?0:1;
}
static int open_poll(void*p) { struct fake*f=p;f->io_calls++;return --f->polls?0:1; }
static int send_some(void*p,const uint8_t*b,size_t n) {
    struct fake*f=p;f->io_calls++;assert(n<=BESS_MB_IO_BUDGET);
    if(f->send_failure && f->req_count==1)return -1;
    if(n>f->limit)n=f->limit;
    assert(f->req_used+n<=65);memcpy(f->req+f->req_used,b,n);f->req_used+=(unsigned)n;
    if(f->req_used>=6 && f->req_used==6+rd16(f->req+4))reply(f);
    return (int)n;
}
static int recv_some(void*p,uint8_t*b,size_t n) {
    struct fake*f=p;f->io_calls++;assert(n<=BESS_MB_IO_BUDGET);
    if(f->recv_failures) { f->recv_failures--;return -1; }
    if(n>f->limit)n=f->limit;
    if(n>f->reply_len-f->reply_used)n=f->reply_len-f->reply_used;
    memcpy(b,f->reply+f->reply_used,n);f->reply_used+=(unsigned)n;return (int)n;
}
static void close_hal(void*p) { struct fake*f=p;f->closes++;f->req_used=0;f->reply_len=f->reply_used=0;
    if(f->close_delay || f->close_stall || f->close_error) {
        f->close_waiting=1;f->close_remaining=f->close_delay;
    }
}
static int close_poll(void*p) {
    struct fake*f=p;f->io_calls++;f->close_polls++;
    if(f->close_error)return -1;
    if(f->close_stall)return 0;
    if(f->close_remaining) { f->close_remaining--;return 0; }
    f->close_waiting=0;return 1;
}
static const struct bess_mb_hal hal={open_begin,open_poll,send_some,recv_some,close_hal,0};
static const struct bess_mb_hal async_hal={open_begin,open_poll,send_some,recv_some,close_hal,close_poll};
static struct bess_mb_config cfg={20,200,1000,3,0,0};
static void init(struct bess_mb_client*c,struct fake*f) {
    memset(f,0,sizeof(*f));f->limit=1;
    const double v[7]={1,-1.2,.2,1.1,.6,-.1,.05};memcpy(f->values,v,sizeof(v));
    assert(bess_mb_init(c,&cfg,&hal,f,0));assert(bess_mb_start(c,0));
}
static int is_locked(struct bess_mb_client*c) {
    return c->monitor.state==BESS_MB_UNKNOWN_LOCKED || c->monitor.state==BESS_MB_PARTIAL_LOCKED || c->monitor.state==BESS_MB_FAULT_LOCKED;
}
static void tick(struct bess_mb_client*c,struct fake*f,uint64_t t) {
    f->io_calls=0;unsigned closed=f->closes;
    bess_mb_tick(c,t);assert(f->io_calls<=1 && f->closes-closed<=1);
}
static uint64_t until(struct bess_mb_client*c,struct fake*f,enum bess_mb_state state,uint64_t t) {
    for(;t<4000;t++) {tick(c,f,t);if(c->monitor.state==state || is_locked(c))return t;}
    assert(0);return 0;
}
static uint64_t submit(struct bess_mb_client*c,uint64_t t) {
    float v[7];uint64_t gen=bess_mb_get_sample(c,v,t);
    assert(gen && fabsf(v[1]+1.2f)<.00001f && fabsf(v[4]-.6f)<.00001f);
    assert(bess_mb_submit_commands(c,gen,.2f,.1f,1,t));return gen;
}
static void run(struct bess_mb_client*c,struct fake*f) {
    for(uint64_t t=0;t<4000;t++) {
        tick(c,f,t);
        if(c->monitor.state==BESS_MB_WAIT_CONTROL)submit(c,t);
        if(c->monitor.completed_cycles || is_locked(c))return;
    }assert(0);
}
int main(int argc,char**argv) {
    assert(argc==2);int scenario=atoi(argv[1]);struct bess_mb_client c;struct fake f;
    cfg=(struct bess_mb_config){20,200,1000,3,0,0};init(&c,&f);
    if(scenario==0) {
        f.polls=2;run(&c,&f);
        assert(c.monitor.completed_cycles==1 && f.req_count==3 && f.writes==2);
        assert(f.addresses[0]==0 && f.counts[0]==28 && f.addresses[1]==28 && f.counts[1]==4 && f.addresses[2]==32 && f.counts[2]==4);
        assert(f.write_values[0]==(double).2f && f.write_values[1]==(double).1f);
        assert(c.monitor.p_outcome==BESS_MB_ACKNOWLEDGED && c.monitor.q_outcome==BESS_MB_ACKNOWLEDGED);
        assert(c.monitor.submissions==1 && c.monitor.source_age_ms==BESS_MB_UNKNOWN_AGE);
        assert(!c.monitor.transport_binding_verified && !c.monitor.deployed);
    } else if(scenario>=1 && scenario<=7) {
        f.mutation=(unsigned)scenario;run(&c,&f);
        assert(is_locked(&c) && f.writes==0 && !c.monitor.sample_valid);
        for(unsigned i=0;i<7;i++)assert(c.monitor.measurements[i]==0);
    } else if(scenario==8) {
        for(unsigned i=0;i<7;i++)for(unsigned j=0;j<3;j++) {
            init(&c,&f);f.values[i]=j==0?NAN:(j==1?INFINITY:9.0);
            run(&c,&f);assert(c.monitor.error==BESS_MB_ERR_VALUE && f.writes==0);
            assert(!c.monitor.sample_valid);
        }
    } else if(scenario==9 || scenario==10) {
        f.drop_request=(unsigned)(scenario-7);run(&c,&f);
        assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED);
        assert(f.writes==(unsigned)(scenario-8));
        if(scenario==10)assert(c.monitor.p_outcome==BESS_MB_ACKNOWLEDGED && c.monitor.q_outcome==BESS_MB_UNKNOWN);
        unsigned writes=f.writes,opens=f.opens;
        for(unsigned t=4000;t<4500;t++)tick(&c,&f,t);
        assert(!bess_mb_start(&c,4500));bess_mb_stop(&c,4500);
        assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED && f.writes==writes && f.opens==opens);
    } else if(scenario>=11 && scenario<=15) {
        f.mutate_request=2;
        f.mutation=scenario==11?1:(scenario==12?8:(scenario==13?9:(scenario==14?4:10)));
        run(&c,&f);assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED && f.writes==1);
    } else if(scenario==16 || scenario==17) {
        c.config.max_received_age_ms=50;
        uint64_t t=until(&c,&f,BESS_MB_WAIT_CONTROL,0);submit(&c,t);
        if(scenario==17)t=until(&c,&f,BESS_MB_TX_Q,t+1);
        tick(&c,&f,t+50);
        assert(c.monitor.state==(scenario==17?BESS_MB_PARTIAL_LOCKED:BESS_MB_FAULT_LOCKED));
        assert(c.monitor.error==BESS_MB_ERR_STALE);
        assert(f.writes==(unsigned)(scenario==17));assert(!bess_mb_start(&c,t+1001));
    } else if(scenario==18) {
        cfg.read_recovery_limit=2;init(&c,&f);f.mutation=1;run(&c,&f);
        assert(f.opens==3 && c.monitor.read_recoveries==2 && f.writes==0);
        assert(!c.monitor.sample_valid && !c.monitor.command_valid);
    } else if(scenario==19 || scenario==20) {
        f.mutate_request=(unsigned)(scenario-17);f.mutation=7;run(&c,&f);
        assert(c.monitor.state==(scenario==19?BESS_MB_FAULT_LOCKED:BESS_MB_PARTIAL_LOCKED));
        assert((scenario==19?c.monitor.p_outcome:c.monitor.q_outcome)==BESS_MB_REJECTED);
    } else if(scenario==21) {
        uint64_t t=until(&c,&f,BESS_MB_WAIT_CONTROL,0);submit(&c,t);tick(&c,&f,++t);
        assert(c.monitor.p_outcome==BESS_MB_IN_FLIGHT);
        bess_mb_stop(&c,t);assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED);
    } else if(scenario==22) {
        uint64_t t=until(&c,&f,BESS_MB_WAIT_CONTROL,0);submit(&c,t);tick(&c,&f,t+1);tick(&c,&f,t);
        assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED && c.monitor.error==BESS_MB_ERR_CLOCK);
    } else if(scenario==23) {
        assert(bess_mb_init(&c,&cfg,0,0,0));assert(c.monitor.state==BESS_MB_UNBOUND && !bess_mb_start(&c,0));
        cfg.previous_write_unresolved=1;assert(bess_mb_init(&c,&cfg,&hal,&f,0));
        assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED && !bess_mb_start(&c,0));
        cfg.transaction_timeout_ms=0;assert(!bess_mb_init(&c,&cfg,&hal,&f,0));
    } else if(scenario==24 || scenario==25 || scenario==26) {
        uint64_t t=until(&c,&f,BESS_MB_WAIT_CONTROL,0);
        assert(!bess_mb_submit_commands(&c,c.monitor.read_generation+(scenario==24),
            scenario==25?NAN:.2f,scenario==26?.5f:.1f,1,t));
        assert(c.monitor.state==BESS_MB_FAULT_LOCKED && f.writes==0);
    } else if(scenario==27) {
        f.send_failure=1;run(&c,&f);assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED);
        assert(c.monitor.p_outcome==BESS_MB_UNKNOWN && f.writes==0);
    } else if(scenario==28) {
        cfg.transaction_timeout_ms=2;init(&c,&f);run(&c,&f);
        assert(c.monitor.error==BESS_MB_ERR_TIMEOUT && !c.monitor.sample_valid && f.writes==0);
    } else if(scenario==29) {
        f.mutation=11;run(&c,&f);assert(c.monitor.error==BESS_MB_ERR_LENGTH && f.writes==0);
    } else if(scenario>=30 && scenario<=34) {
        uint64_t t=until(&c,&f,BESS_MB_WAIT_CONTROL,0);
        uint64_t gen=c.monitor.read_generation;
        uint64_t delay=(scenario<32)?300u:(scenario==34?199u:200u);
        /* Deliberately do NOT tick at t+delay: public APIs must enforce the
         * whole WAIT_CONTROL deadline independently of scheduler progress. */
        if(scenario==30 || scenario==32) {
            float v[7]={9,9,9,9,9,9,9};
            assert(!bess_mb_get_sample(&c,v,t+delay));
            for(unsigned i=0;i<7;i++)assert(v[i]==0);
        } else if(scenario==34) {
            assert(bess_mb_submit_commands(&c,gen,.2f,.1f,1,t+delay));
            assert(c.monitor.state==BESS_MB_TX_P && f.writes==0);
        } else assert(!bess_mb_submit_commands(&c,gen,.2f,.1f,1,t+delay));
        if(scenario!=34) {
            assert(c.monitor.state==BESS_MB_FAULT_LOCKED);
            assert(c.monitor.error==BESS_MB_ERR_TIMEOUT && !c.monitor.sample_valid);
            assert(!c.monitor.command_valid && f.writes==0);
        }
    } else if(scenario>=35 && scenario<=42) {
        cfg.read_recovery_limit=BESS_MB_READ_RECOVERY_UNLIMITED;
        assert(bess_mb_init(&c,&cfg,&async_hal,&f,0));assert(bess_mb_start(&c,0));
        f.close_delay=8; /* Longer than backoff: open must await completion. */
        if(scenario==35) {
            f.open_failures=4;c.monitor.read_recoveries=UINT32_MAX;
            run(&c,&f);
            assert(c.monitor.completed_cycles==1 && f.opens==5 && f.writes==2);
            assert(c.monitor.read_recoveries==UINT32_MAX && f.close_polls>=36);
        } else if(scenario==36) {
            f.recv_failures=1;run(&c,&f);
            assert(c.monitor.completed_cycles==1 && f.opens==2 && f.writes==2);
            assert(c.monitor.read_generation==1 && c.monitor.read_recoveries==1);
        } else if(scenario==37 || scenario==38) {
            f.drop_request=(unsigned)(scenario-35);run(&c,&f);
            assert(c.monitor.state==BESS_MB_UNKNOWN_LOCKED);
            unsigned writes=f.writes,opens=f.opens;
            for(unsigned t=4000;t<4500;t++)tick(&c,&f,t);
            assert(!bess_mb_start(&c,4500));
            assert(f.writes==writes && f.opens==opens && c.monitor.read_recoveries==0);
        } else if(scenario==39 || scenario==40) {
            f.open_failures=1;f.close_stall=scenario==39;f.close_error=scenario==40;
            run(&c,&f);
            assert(c.monitor.state==BESS_MB_FAULT_LOCKED && f.opens==1 && f.writes==0);
            assert(c.monitor.error==(scenario==39?BESS_MB_ERR_TIMEOUT:BESS_MB_ERR_HAL));
            unsigned polls=f.close_polls;
            for(unsigned t=4000;t<4500;t++)tick(&c,&f,t);
            assert(f.opens==1 && f.close_polls==polls);
        } else if(scenario==41) {
            c.config.read_recovery_limit=0;f.open_failures=1;run(&c,&f);
            assert(c.monitor.state==BESS_MB_FAULT_LOCKED && f.opens==1);
            assert(c.monitor.read_recoveries==0 && f.writes==0);
        } else {
            c.config.read_recovery_limit=2;f.open_failures=8;run(&c,&f);
            assert(c.monitor.state==BESS_MB_FAULT_LOCKED && f.opens==3);
            assert(c.monitor.read_recoveries==2 && f.writes==0);
        }
    } else if(scenario==43 || scenario==44) {
        c.config.read_recovery_limit=BESS_MB_READ_RECOVERY_UNLIMITED;
        if(scenario==43) {
            c.config.max_received_age_ms=50;
            uint64_t t=until(&c,&f,BESS_MB_WAIT_CONTROL,0);submit(&c,t);
            t=until(&c,&f,BESS_MB_TX_Q,t+1);tick(&c,&f,t+50);
            assert(c.monitor.q_outcome==BESS_MB_NOT_SENT && f.writes==1);
        } else {
            f.mutate_request=3;f.mutation=7;run(&c,&f);
            assert(c.monitor.q_outcome==BESS_MB_REJECTED && f.writes==2);
        }
        assert(c.monitor.state==BESS_MB_PARTIAL_LOCKED);
        assert(c.monitor.p_outcome==BESS_MB_ACKNOWLEDGED && c.monitor.read_recoveries==0);
        unsigned writes=f.writes,opens=f.opens;
        for(unsigned t=4000;t<4500;t++)tick(&c,&f,t);
        assert(!bess_mb_start(&c,4500));bess_mb_stop(&c,4500);
        assert(c.monitor.state==BESS_MB_PARTIAL_LOCKED && f.writes==writes && f.opens==opens);
    } else if(scenario==45) {
        /* Even an explicit safe stop/start must await asynchronous cleanup. */
        assert(bess_mb_init(&c,&cfg,&async_hal,&f,0));assert(bess_mb_start(&c,0));
        f.close_delay=8;
        uint64_t t=until(&c,&f,BESS_MB_RX_READ,0);
        bess_mb_stop(&c,t);assert(c.monitor.state==BESS_MB_STOPPED);
        assert(bess_mb_start(&c,t));assert(c.monitor.state==BESS_MB_READ_BACKOFF);
        for(;t<4000;t++) {
            tick(&c,&f,t);
            if(c.monitor.state==BESS_MB_WAIT_CONTROL)submit(&c,t);
            if(c.monitor.completed_cycles || is_locked(&c))break;
        }
        assert(c.monitor.completed_cycles==1 && f.opens==2 && f.writes==2);
        assert(f.close_polls==9);
    } else assert(0);
    return 0;
}
'''


@pytest.fixture(scope='module')
def protocol_harness(tmp_path_factory):
    compiler = shutil.which('cc')
    if not compiler:
        pytest.skip('host C compiler required')
    path = tmp_path_factory.mktemp('native-modbus-client')
    source = path / 'harness.c'
    source.write_text(HARNESS)
    binary = path / 'harness'
    subprocess.run([
        compiler, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
        '-fsanitize=undefined', '-fno-sanitize-recover=all', '-I', str(ROOT / 'tools'),
        str(source), str(ROOT / 'tools/bess_native_modbus_client.c'), '-o', str(binary),
    ], check=True, capture_output=True, text=True)
    return binary


@pytest.mark.parametrize('scenario', range(46), ids=[
    'fragmented-ordered-binary64-cycle', 'read-wrong-tid', 'read-wrong-unit',
    'read-wrong-protocol', 'read-wrong-function', 'read-oversize-mbap',
    'read-bytecount', 'read-exception', 'all-seven-nan-inf-range',
    'p-ack-lost-unknown-no-replay', 'q-ack-lost-unknown-no-replay',
    'write-wrong-tid', 'write-wrong-address', 'write-wrong-count',
    'write-wrong-function', 'write-ack-processing-unknown',
    'stale-before-write', 'p-acked-q-not-sent-partial', 'bounded-read-recovery',
    'p-definite-protocol-rejection', 'q-rejection-partial',
    'stop-during-partial-write', 'clock-backwards-during-write',
    'unbound-persisted-unknown-config', 'wrong-generation', 'nan-command',
    'out-of-range-command', 'send-error-is-unknown', 'whole-request-timeout',
    'undersize-mbap', 'get-sample-whole-control-timeout-without-tick',
    'submit-whole-control-timeout-without-tick', 'get-sample-exact-deadline',
    'submit-exact-deadline', 'submit-just-before-deadline',
    'server-starts-late-unlimited-counter-saturates', 'read-connection-drop-recovers',
    'unlimited-p-unknown-never-reconnects', 'unlimited-q-unknown-never-reconnects',
    'asynchronous-close-stalls-hard-lock', 'asynchronous-close-fails-hard-lock',
    'zero-recovery-retains-lock', 'finite-recovery-retains-total-limit',
    'unlimited-p-acked-q-unsent-hard-lock', 'unlimited-p-acked-q-rejected-hard-lock',
    'safe-stop-start-waits-asynchronous-close',
])
def test_actual_c_engine_with_fake_hal(protocol_harness, scenario):
    subprocess.run([str(protocol_harness), str(scenario)], check=True,
                   capture_output=True, text=True, timeout=5)


def test_arm_freestanding_object_compiles_without_a_network_binding(tmp_path):
    compiler = Path('/usr/bin/clang-20')
    if not compiler.is_file():
        pytest.skip('existing Clang 20 ARM compiler required; no installation')
    output = tmp_path / 'bess_native_modbus_client.o'
    subprocess.run([
        str(compiler), '--target=armv7a-none-eabi', '-mthumb', '-mcpu=cortex-a8',
        '-mfpu=neon', '-mfloat-abi=softfp', '-ffixed-r9', '-mno-unaligned-access',
        '-ffreestanding', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
        '-I', str(ROOT / 'tools'), '-c', str(ROOT / 'tools/bess_native_modbus_client.c'),
        '-o', str(output),
    ], check=True, capture_output=True, text=True)
    assert output.read_bytes()[:4] == b'\x7fELF'
    # A relocatable ARM object is not a complete application or target proof.
    assert output.read_bytes()[16:20] == bytes([1, 0, 40, 0])
