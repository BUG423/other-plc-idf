"""Actual host-C rawTCP HAL/state-machine tests; no network/device binding."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
HARNESS = r'''
#include "bess_native_raw_tcp_hal.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

struct fake {
    uint16_t words[BESS_RAW_FB_COUNT][BESS_RAW_WORD_COUNT];
    uint8_t tx[64], rx[64], stable[64], wire[128];
    size_t tx_length, wire_length, wire_position;
    unsigned invocations, per_fb[4], reset[4], high[4], tx_writes;
    unsigned send_operations, control_attempts, close_operations;
    unsigned max_rx, send_cap;
    int forbid_send, send_error, control_error, send_never_done;
    int bad_done_busy, bad_transferred, write_failure;
    uint64_t now;
    struct bess_mb_client *engine;
};
static const uint32_t ids[4]={0x1001,0x1002,0x1003,0x1004};
static int rd(void *v, enum bess_raw_tcp_fb op, enum bess_raw_tcp_word w, uint16_t *out) {
    struct fake *f=v; assert(op<4 && w<BESS_RAW_WORD_COUNT); *out=f->words[op][w]; return 1;
}
static int wr(void *v, enum bess_raw_tcp_fb op, enum bess_raw_tcp_word w, uint16_t value) {
    struct fake *f=v; assert(op<4 && w<BESS_RAW_WORD_COUNT);
    if (f->write_failure) return 0;
    /* Output slots belong to the FB, not adapter-invented resets. */
    assert(w==BESS_RAW_EN || w==BESS_RAW_LENGTH || w>=BESS_RAW_REMOTE_IP_LO);
    f->words[op][w]=value; return 1;
}
static int br(void *v, enum bess_raw_tcp_fb op, uint8_t *out, size_t n) {
    struct fake *f=v; assert(op==BESS_RAW_RECEIVE && n>0 && n<=64); memcpy(out,f->rx,n); return 1;
}
static int bw(void *v, enum bess_raw_tcp_fb op, const uint8_t *in, size_t n) {
    struct fake *f=v; assert(op==BESS_RAW_SEND && n>0 && n<=64);
    assert(!f->words[op][BESS_RAW_BUSY]);
    memcpy(f->tx,in,n); f->tx_length=n; f->tx_writes++; return 1;
}
static void put16(uint8_t *p, unsigned n) { p[0]=(uint8_t)(n>>8); p[1]=(uint8_t)n; }
static void response(struct fake *f) {
    if (!f->engine) return;
    memcpy(f->wire,f->tx,8);
    if (f->tx[7]==3) {
        static const double values[7]={1,.9,.1,.5,.5,0,0};
        put16(f->wire+4,59); f->wire[8]=56; f->wire_length=65;
        for (unsigned i=0;i<7;i++) {
            union { double d; uint64_t u; } value; value.d=values[i];
            for (unsigned j=0;j<8;j++) f->wire[9+8*i+j]=(uint8_t)(value.u>>(56-8*j));
        }
    } else {
        assert(f->tx[7]==16); put16(f->wire+4,6); memcpy(f->wire+8,f->tx+8,4); f->wire_length=12;
    }
    f->wire_position=0;
}
static int invoke(void *v, uint32_t id) {
    struct fake *f=v; unsigned op=0;
    while(op<4 && ids[op]!=id) op++;
    assert(op<4); f->invocations++; f->per_fb[op]++;
    uint16_t *w=f->words[op];
    if (!w[BESS_RAW_EN]) {
        /* An actual busy SEND would continue sending here, not cancel. */
        assert(!(op==BESS_RAW_SEND && w[BESS_RAW_BUSY]));
        f->reset[op]++; f->high[op]=0;
        w[BESS_RAW_DONE]=0; w[BESS_RAW_BUSY]=0; w[BESS_RAW_ERROR]=0;
        w[BESS_RAW_ERROR_ID]=0; w[BESS_RAW_TRANSFERRED]=0; return 1;
    }
    f->high[op]++;
    if (op==BESS_RAW_CONNECT) {
        assert(w[BESS_RAW_REMOTE_IP_LO]==0x050d && w[BESS_RAW_REMOTE_IP_HI]==0xc0a8);
        assert(w[BESS_RAW_REMOTE_PORT_LO]==502 && w[BESS_RAW_REMOTE_PORT_HI]==0);
        w[BESS_RAW_DONE]=1; w[BESS_RAW_BUSY]=1; return 1;
    }
    if (op==BESS_RAW_CLOSE) { f->close_operations++; w[BESS_RAW_DONE]=1; return 1; }
    size_t n=w[BESS_RAW_LENGTH]; assert(n>0 && n<=64);
    if (op==BESS_RAW_SEND) {
        assert(!f->forbid_send);
        if (f->high[op]==1) {
            f->send_operations++; memcpy(f->stable,f->tx,n);
            if (f->engine && n>=8 && f->tx[7]==16) {
                f->control_attempts++;
                assert(f->engine->monitor.p_outcome==BESS_MB_IN_FLIGHT ||
                       f->engine->monitor.q_outcome==BESS_MB_IN_FLIGHT);
            }
        }
        assert(memcmp(f->stable,f->tx,n)==0);
        if (f->send_error || (f->control_error && n>=8 && f->tx[7]==16)) {
            w[BESS_RAW_DONE]=1; w[BESS_RAW_ERROR]=1; w[BESS_RAW_ERROR_ID]=55;
            w[BESS_RAW_BUSY]=0; w[BESS_RAW_TRANSFERRED]=3; return 1;
        }
        if (f->high[op]==1 || f->send_never_done) {
            w[BESS_RAW_BUSY]=1; w[BESS_RAW_TRANSFERRED]=1; return 1;
        }
        w[BESS_RAW_BUSY]=0; w[BESS_RAW_DONE]=1;
        w[BESS_RAW_TRANSFERRED]=(uint16_t)(f->send_cap && f->send_cap<n?f->send_cap:n);
        if (f->bad_transferred) w[BESS_RAW_TRANSFERRED]=65;
        if (f->bad_done_busy) w[BESS_RAW_BUSY]=1;
        response(f); return 1;
    }
    if (f->high[op]==1) { w[BESS_RAW_BUSY]=1; w[BESS_RAW_TRANSFERRED]=1; return 1; }
    size_t available=f->wire_length-f->wire_position;
    if (n>available) n=available;
    if (f->max_rx && n>f->max_rx) n=f->max_rx;
    memcpy(f->rx,f->wire+f->wire_position,n); f->wire_position+=n;
    w[BESS_RAW_DONE]=1; w[BESS_RAW_BUSY]=0; w[BESS_RAW_TRANSFERRED]=(uint16_t)n;
    return 1;
}
static void setup(struct bess_raw_tcp *c, struct fake *f, unsigned timeout) {
    memset(f,0,sizeof(*f));
    struct bess_raw_tcp_io io={rd,wr,br,bw,invoke,f};
    assert(bess_raw_tcp_init(c,&io,ids,timeout,0));
    assert(!c->physical_binding_verified && !c->deployed);
}
static void tick(struct bess_raw_tcp *c, struct fake *f) {
    unsigned before=f->invocations; bess_raw_tcp_tick(c,++f->now);
    assert(f->invocations-before<=1);
}
static void opened(struct bess_raw_tcp *c, struct fake *f) {
    struct bess_mb_hal h=bess_raw_tcp_callbacks();
    const uint8_t ip[4]={192,168,5,13};
    assert(h.open_begin(c,2,ip,502)==0 && f->invocations==0);
    assert(h.open_poll(c)==0); tick(c,f); assert(h.open_poll(c)==0);
    tick(c,f); assert(h.open_poll(c)==1);
    assert(f->reset[0]==1 && c->connected);
}
static void busy(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[6]={1,2,3,4,5,6};
    assert(h.send_some(&c,data,6)==0); unsigned before=f.invocations;
    assert(h.send_some(&c,data,6)==0 && f.invocations==before);
    tick(&c,&f); tick(&c,&f); assert(f.words[1][BESS_RAW_BUSY]);
    assert(h.send_some(&c,data,6)==0); assert(f.tx_writes==1);
    tick(&c,&f); assert(h.send_some(&c,data,6)==6); assert(f.tx_writes==1);
}
static void changed(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[2]={1,2}, other[2]={1,3};
    assert(h.send_some(&c,data,2)==0); tick(&c,&f); tick(&c,&f);
    assert(h.send_some(&c,other,2)==-1 && c.error==BESS_RAW_BUFFER_CHANGED);
    unsigned sends=f.per_fb[1]; f.forbid_send=1;
    tick(&c,&f); tick(&c,&f); assert(f.per_fb[1]==sends && f.close_operations==1);
    assert(h.send_some(&c,data,2)==-1);
}
static void partial(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[6]={1,2,3,4,5,6}; f.send_cap=2;
    assert(h.send_some(&c,data,6)==0); tick(&c,&f); tick(&c,&f);
    assert(h.send_some(&c,data,6)==0); tick(&c,&f); assert(h.send_some(&c,data,6)==2);
    assert(h.send_some(&c,data+2,4)==0); tick(&c,&f);
    assert(f.reset[1]==2 && !f.words[1][BESS_RAW_DONE]);
    tick(&c,&f); tick(&c,&f); assert(h.send_some(&c,data+2,4)==2);
}
static void receive(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t out[6]; memset(out,0xaa,6);
    memcpy(f.wire,"abcdef",6); f.wire_length=6; f.max_rx=3;
    assert(h.recv_some(&c,out,6)==0); tick(&c,&f); tick(&c,&f);
    assert(h.recv_some(&c,out,6)==0 && out[0]==0xaa);
    tick(&c,&f); assert(h.recv_some(&c,out,6)==3 && memcmp(out,"abc",3)==0 && out[3]==0xaa);
    assert(h.recv_some(&c,out+3,3)==0); tick(&c,&f); tick(&c,&f); tick(&c,&f);
    assert(h.recv_some(&c,out+3,3)==3 && memcmp(out,"abcdef",6)==0);
    assert(h.recv_some(&c,out,6)==0); tick(&c,&f); tick(&c,&f); tick(&c,&f);
    assert(h.recv_some(&c,out,6)==-1 && c.error==BESS_RAW_EOF && memcmp(out,"abcdef",6)==0);
}
static void error(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[4]={0}; f.send_error=1;
    assert(h.send_some(&c,data,4)==0); tick(&c,&f); tick(&c,&f);
    assert(h.send_some(&c,data,4)==-1 && c.error==BESS_RAW_FB_ERROR && c.fb_error_id==55);
    unsigned sends=f.per_fb[1]; tick(&c,&f); tick(&c,&f);
    assert(f.per_fb[1]==sends && c.fb_error_id==55);
}
static void timeout(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,4); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[4]={0}; f.send_never_done=1;
    assert(h.send_some(&c,data,4)==0);
    for (unsigned i=0;i<5;i++) tick(&c,&f);
    assert(c.error==BESS_RAW_TIMEOUT && h.send_some(&c,data,4)==-1);
    unsigned sends=f.per_fb[1]; f.forbid_send=1; tick(&c,&f); tick(&c,&f);
    assert(f.per_fb[1]==sends && c.closed);
}
static void closing(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[4]={0};
    assert(h.send_some(&c,data,4)==0); tick(&c,&f); tick(&c,&f);
    unsigned before=f.invocations, sends=f.per_fb[1]; h.close(&c); h.close(&c);
    assert(f.invocations==before); f.forbid_send=1;
    tick(&c,&f); tick(&c,&f); assert(c.closed && f.per_fb[1]==sends && f.close_operations==1);
    for(unsigned i=0;i<4;i++) tick(&c,&f);
    assert(f.close_operations==1);
    const uint8_t ip[4]={192,168,5,13};
    assert(c.reopen_blocked && h.open_begin(&c,2,ip,502)==-1);
}
static void clean_close(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[4]={0};
    assert(h.send_some(&c,data,4)==0); tick(&c,&f); tick(&c,&f); tick(&c,&f);
    assert(h.send_some(&c,data,4)==4);
    h.close(&c); tick(&c,&f); tick(&c,&f);
    const uint8_t ip[4]={192,168,5,13};
    assert(!c.reopen_blocked && h.open_begin(&c,2,ip,502)==0);
    tick(&c,&f); tick(&c,&f); assert(h.open_poll(&c)==1 && f.reset[0]==2);
}
static void badstatus(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[4]={0}; f.bad_done_busy=1;
    assert(h.send_some(&c,data,4)==0); tick(&c,&f); tick(&c,&f); tick(&c,&f);
    assert(h.send_some(&c,data,4)==-1 && c.error==BESS_RAW_BAD_STATUS);
}
static void badlength(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[4]={0}; f.bad_transferred=1;
    assert(h.send_some(&c,data,4)==0); tick(&c,&f); tick(&c,&f); tick(&c,&f);
    assert(h.send_some(&c,data,4)==-1 && c.error==BESS_RAW_BAD_LENGTH);
}
static void binding(void) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,100);
    struct bess_raw_tcp_io io={rd,wr,br,bw,invoke,&f}; uint32_t bad[4]={1,1,2,3};
    assert(!bess_raw_tcp_init(&c,&io,bad,100,0)); assert(f.invocations==0);
    setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[65]={0};
    assert(h.send_some(&c,data,65)==-1 && c.error==BESS_RAW_BAD_ARGUMENT);
}
static void engine(int fail_control) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,200);
    struct bess_mb_client e; struct bess_mb_hal h=bess_raw_tcp_callbacks();
    struct bess_mb_config cfg={20,200,200,2,0,0}; f.engine=&e; f.max_rx=3; f.control_error=fail_control;
    assert(bess_mb_init(&e,&cfg,&h,&c,0)); assert(bess_mb_start(&e,0));
    for (unsigned i=0;i<1000;i++) {
        bess_mb_tick(&e,f.now+1);
        if (e.monitor.state==BESS_MB_WAIT_CONTROL) {
            float values[7]; uint64_t generation=bess_mb_get_sample(&e,values,f.now+1);
            assert(generation); assert(bess_mb_submit_commands(&e,generation,.1f,.1f,0,f.now+1));
        }
        tick(&c,&f);
        if (e.monitor.completed_cycles || e.monitor.state==BESS_MB_UNKNOWN_LOCKED) break;
    }
    if (fail_control) {
        assert(e.monitor.state==BESS_MB_UNKNOWN_LOCKED && e.monitor.p_outcome==BESS_MB_UNKNOWN);
        assert(e.monitor.q_outcome==BESS_MB_NOT_SENT && f.control_attempts==1);
        unsigned sends=f.per_fb[1], connects=f.per_fb[0]; f.forbid_send=1;
        for(unsigned i=0;i<100;i++) { bess_mb_tick(&e,f.now+1); tick(&c,&f); }
        assert(f.per_fb[1]==sends && f.per_fb[0]==connects && f.close_operations==1);
    } else {
        assert(e.monitor.completed_cycles==1 && e.monitor.p_outcome==BESS_MB_ACKNOWLEDGED);
        assert(e.monitor.q_outcome==BESS_MB_ACKNOWLEDGED && f.control_attempts==2);
    }
}
int main(int argc, char **argv) {
    assert(argc==2);
    if(!strcmp(argv[1],"busy")) busy();
    else if(!strcmp(argv[1],"changed")) changed();
    else if(!strcmp(argv[1],"partial")) partial();
    else if(!strcmp(argv[1],"receive")) receive();
    else if(!strcmp(argv[1],"error")) error();
    else if(!strcmp(argv[1],"timeout")) timeout();
    else if(!strcmp(argv[1],"close")) closing();
    else if(!strcmp(argv[1],"clean-close")) clean_close();
    else if(!strcmp(argv[1],"badstatus")) badstatus();
    else if(!strcmp(argv[1],"badlength")) badlength();
    else if(!strcmp(argv[1],"binding")) binding();
    else if(!strcmp(argv[1],"engine")) engine(0);
    else if(!strcmp(argv[1],"engine-unknown")) engine(1);
    else assert(0);
    return 0;
}
'''


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    compiler = shutil.which("gcc")
    if not compiler:
        pytest.skip("host GCC required for actual C HAL tests")
    output = tmp_path_factory.mktemp("rawtcp-hal")
    source = output / "harness.c"
    source.write_text(HARNESS)
    binary = output / "harness"
    result = subprocess.run([
        compiler, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O1", "-fsanitize=undefined",
        "-I", str(ROOT / "tools"), str(source),
        str(ROOT / "tools/bess_native_raw_tcp_hal.c"),
        str(ROOT / "tools/bess_native_modbus_client.c"), "-o", str(binary),
    ], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return binary


@pytest.mark.parametrize("scenario", ["busy", "changed", "partial", "receive", "error", "timeout", "close", "clean-close",
                                       "badstatus", "badlength", "binding", "engine", "engine-unknown"])
def test_actual_c_state_machine_and_engine_boundary(harness, scenario):
    result = subprocess.run([str(harness), scenario], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
