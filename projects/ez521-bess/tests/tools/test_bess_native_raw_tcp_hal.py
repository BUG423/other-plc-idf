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
    unsigned send_operations, control_attempts, close_operations, connect_operations;
    unsigned max_rx, send_cap;
    int forbid_send, send_error, control_error, send_never_done;
    int bad_done_busy, bad_transferred, write_failure;
    int close_never_done, close_error9, receive_error_once, socket_live;
    int connect_terminal_error, connect_terminal_done, connect_terminal_busy;
    int disposed_result, disposed_checks;
    int retire_error_persists, retire_unexpected_error;
    int receive_retire_error, receive_retire_persists, receive_high_error103;
    uint64_t connect_ready_at, receive_ready_at;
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
        /* V4.10 CONNECT checks Busy/socket before the EN-low reset branch.
         * The target2026-12-03 retained Busy after successful CLOSE; its first
         * lowEN returned103, followed by a redundant CLOSE Error9. */
        if((op==BESS_RAW_CONNECT || op==BESS_RAW_RECEIVE) && !f->socket_live &&
           (w[BESS_RAW_BUSY] || ((f->retire_error_persists ||
             (op==BESS_RAW_RECEIVE && f->receive_retire_persists)) && w[BESS_RAW_ERROR]))) {
            w[BESS_RAW_BUSY]=0;w[BESS_RAW_DONE]=0;w[BESS_RAW_ERROR]=1;
            w[BESS_RAW_ERROR_ID]=(uint16_t)(f->retire_unexpected_error?99:
                                           (op==BESS_RAW_CONNECT?103:(f->receive_retire_error?f->receive_retire_error:107)));
            return 1;
        }
        w[BESS_RAW_DONE]=0; w[BESS_RAW_BUSY]=0; w[BESS_RAW_ERROR]=0;
        w[BESS_RAW_ERROR_ID]=0; w[BESS_RAW_TRANSFERRED]=0; return 1;
    }
    f->high[op]++;
    if (op==BESS_RAW_CONNECT) {
        if(f->high[op]==1)f->connect_operations++;
        f->socket_live=1;
        assert(w[BESS_RAW_REMOTE_IP_LO]==0x050d && w[BESS_RAW_REMOTE_IP_HI]==0xc0a8);
        assert(w[BESS_RAW_REMOTE_PORT_LO]==502 && w[BESS_RAW_REMOTE_PORT_HI]==0);
        if(f->now<f->connect_ready_at && f->connect_terminal_error) {
            f->socket_live=0;w[BESS_RAW_DONE]=(uint16_t)f->connect_terminal_done;
            w[BESS_RAW_BUSY]=(uint16_t)f->connect_terminal_busy;
            w[BESS_RAW_ERROR]=1;w[BESS_RAW_ERROR_ID]=(uint16_t)f->connect_terminal_error;
            return 1;
        }
        if(f->now<f->connect_ready_at) { w[BESS_RAW_BUSY]=1;return 1; }
        w[BESS_RAW_DONE]=1; w[BESS_RAW_BUSY]=1; return 1;
    }
    if (op==BESS_RAW_CLOSE) {
        f->close_operations++;
        if(f->close_error9 || !f->socket_live) {
            w[BESS_RAW_ERROR]=1;w[BESS_RAW_ERROR_ID]=9;
            w[BESS_RAW_DONE]=(uint16_t)(f->close_error9==2);return 1;
        }
        if(f->close_never_done)w[BESS_RAW_BUSY]=1;
        else { w[BESS_RAW_DONE]=1;f->socket_live=0; }
        return 1;
    }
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
    if(f->receive_high_error103) {
        w[BESS_RAW_ERROR]=1;w[BESS_RAW_ERROR_ID]=103;w[BESS_RAW_BUSY]=0;return 1;
    }
    if(f->receive_error_once) {
        f->receive_error_once=0;w[BESS_RAW_ERROR]=1;w[BESS_RAW_ERROR_ID]=77;
        w[BESS_RAW_BUSY]=0;return 1;
    }
    if(f->now<f->receive_ready_at) { w[BESS_RAW_BUSY]=1;return 1; }
    if (f->high[op]==1) { w[BESS_RAW_BUSY]=1; w[BESS_RAW_TRANSFERRED]=1; return 1; }
    size_t available=f->wire_length-f->wire_position;
    if (n>available) n=available;
    if (f->max_rx && n>f->max_rx) n=f->max_rx;
    memcpy(f->rx,f->wire+f->wire_position,n); f->wire_position+=n;
    w[BESS_RAW_DONE]=1; w[BESS_RAW_BUSY]=0; w[BESS_RAW_TRANSFERRED]=(uint16_t)n;
    return 1;
}
static int socket_disposed(void *v) {
    struct fake *f=v;f->disposed_checks++;
    assert(!f->words[BESS_RAW_CONNECT][BESS_RAW_DONE] &&
           !f->words[BESS_RAW_CONNECT][BESS_RAW_BUSY]);
    return f->socket_live?0:f->disposed_result;
}
static void setup(struct bess_raw_tcp *c, struct fake *f, unsigned timeout) {
    memset(f,0,sizeof(*f));
    f->disposed_result=1;
    struct bess_raw_tcp_io io={rd,wr,br,bw,invoke,f,socket_disposed};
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
    assert(h.close_poll(&c)==-1); /* Interrupted SEND cannot be safely reused. */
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
    h.close(&c); assert(h.close_poll(&c)==0);
    tick(&c,&f); assert(h.close_poll(&c)==0); tick(&c,&f);
    assert(c.retiring && h.close_poll(&c)==0); /* CLOSE alone is insufficient. */
    const uint8_t ip[4]={192,168,5,13};
    assert(h.open_begin(&c,2,ip,502)==-1);
    tick(&c,&f);assert(c.fb_error_id==103 && h.close_poll(&c)==0);
    tick(&c,&f);
    assert(h.close_poll(&c)==1);
    assert(!c.reopen_blocked && h.open_begin(&c,2,ip,502)==0);
    tick(&c,&f); tick(&c,&f); assert(h.open_poll(&c)==1 && f.connect_operations==2);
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
    struct bess_raw_tcp_io io={rd,wr,br,bw,invoke,&f,socket_disposed}; uint32_t bad[4]={1,1,2,3};
    assert(!bess_raw_tcp_init(&c,&io,bad,100,0)); assert(f.invocations==0);
    setup(&c,&f,100); opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks(); uint8_t data[65]={0};
    assert(h.send_some(&c,data,65)==-1 && c.error==BESS_RAW_BAD_ARGUMENT);
}
static void engine(int fail_control) {
    struct bess_raw_tcp c; struct fake f; setup(&c,&f,200);
    struct bess_mb_client e; struct bess_mb_hal h=bess_raw_tcp_callbacks();
    struct bess_mb_config cfg={20,200,200,2,BESS_MB_READ_RECOVERY_UNLIMITED,0};
    f.engine=&e; f.max_rx=3; f.control_error=fail_control;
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
        assert(f.disposed_checks==0);
    } else {
        assert(e.monitor.completed_cycles==1 && e.monitor.p_outcome==BESS_MB_ACKNOWLEDGED);
        assert(e.monitor.q_outcome==BESS_MB_ACKNOWLEDGED && f.control_attempts==2);
    }
}
static void engine_recovery(int scenario) {
    struct bess_raw_tcp c;struct fake f;setup(&c,&f,30);
    struct bess_mb_client e;struct bess_mb_hal h=bess_raw_tcp_callbacks();
    struct bess_mb_config cfg={20,30,200,2,BESS_MB_READ_RECOVERY_UNLIMITED,0};
    f.engine=&e;
    if(scenario==0)f.connect_ready_at=80; /* Peer absent across multiple deadlines. */
    if(scenario==2) { f.connect_ready_at=500;f.close_never_done=1; }
    assert(bess_mb_init(&e,&cfg,&h,&c,0));assert(bess_mb_start(&e,0));
    int dropped=0;
    for(unsigned i=0;i<1000;i++) {
        bess_mb_tick(&e,f.now+1);
        if(e.monitor.state==BESS_MB_WAIT_CONTROL) {
            float values[7];uint64_t g=bess_mb_get_sample(&e,values,f.now+1);
            assert(g);assert(bess_mb_submit_commands(&e,g,.1f,.1f,0,f.now+1));
        }
        tick(&c,&f);
        if((scenario==1 || scenario==3) && e.monitor.completed_cycles==1 && !dropped) {
            if(scenario==1)f.receive_error_once=1;
            else f.receive_ready_at=f.now+50;
            dropped=1;
        }
        if((scenario==0 && e.monitor.completed_cycles==1) ||
           ((scenario==1 || scenario==3) && e.monitor.completed_cycles==2) ||
           e.monitor.state==BESS_MB_FAULT_LOCKED)break;
    }
    if(scenario==2) {
        assert(e.monitor.state==BESS_MB_FAULT_LOCKED && e.monitor.error==BESS_MB_ERR_TIMEOUT);
        unsigned opens=f.connect_operations;
        for(unsigned i=0;i<100;i++) { bess_mb_tick(&e,f.now+1);tick(&c,&f); }
        assert(f.connect_operations==opens && opens==1 && f.control_attempts==0 && c.close_failed);
    } else {
        assert(e.monitor.completed_cycles==(uint64_t)(scenario==0?1:2));
        assert(e.monitor.read_recoveries>0 && f.connect_operations>1 && !c.reopen_blocked);
        assert(f.control_attempts==(unsigned)(scenario==0?2:4));
        assert(f.connect_operations==f.close_operations+1);
    }
}
static void retirement_failure(int unexpected) {
    struct bess_raw_tcp c;struct fake f;setup(&c,&f,30);
    struct bess_mb_client e;struct bess_mb_hal h=bess_raw_tcp_callbacks();
    struct bess_mb_config cfg={20,30,200,2,BESS_MB_READ_RECOVERY_UNLIMITED,0};
    f.engine=&e;f.connect_ready_at=500;
    f.retire_error_persists=!unexpected;f.retire_unexpected_error=unexpected;
    assert(bess_mb_init(&e,&cfg,&h,&c,0));assert(bess_mb_start(&e,0));
    for(unsigned i=0;i<200;i++) { bess_mb_tick(&e,f.now+1);tick(&c,&f); }
    assert(e.monitor.state==BESS_MB_FAULT_LOCKED && e.monitor.error==BESS_MB_ERR_HAL);
    assert(c.close_failed && f.connect_operations==1 && f.close_operations==1);
    assert(c.fb_error_id==(uint16_t)(unexpected?99:103));
    assert(c.retire_attempts==(unsigned)(unexpected?1:2) && f.control_attempts==0);
}
static void close_error9(int done_also) {
    struct bess_raw_tcp c;struct fake f;setup(&c,&f,30);
    struct bess_mb_client e;struct bess_mb_hal h=bess_raw_tcp_callbacks();
    struct bess_mb_config cfg={20,30,200,2,BESS_MB_READ_RECOVERY_UNLIMITED,0};
    f.engine=&e;f.connect_ready_at=500;f.close_error9=done_also?2:1;
    assert(bess_mb_init(&e,&cfg,&h,&c,0));assert(bess_mb_start(&e,0));
    for(unsigned i=0;i<200;i++) { bess_mb_tick(&e,f.now+1);tick(&c,&f); }
    /* Error9 has no verified target 'already closed' contract: Error wins
     * even alongside Done. No second CONNECT and no business SEND allowed. */
    assert(e.monitor.state==BESS_MB_FAULT_LOCKED && e.monitor.error==BESS_MB_ERR_HAL);
    assert(c.close_failed && c.fb_error_id==9 && h.close_poll(&c)==-1);
    assert(f.reset[0]==1 && f.control_attempts==0 && f.close_operations==1);
    assert(f.disposed_checks==0);
}
static void terminal_connect(int scenario) {
    struct bess_raw_tcp c;struct fake f;setup(&c,&f,30);
    struct bess_mb_client e;struct bess_mb_hal h=bess_raw_tcp_callbacks();
    struct bess_mb_config cfg={20,30,200,2,BESS_MB_READ_RECOVERY_UNLIMITED,0};
    f.engine=&e;f.connect_ready_at=80;
    f.connect_terminal_error=scenario==0?103:(scenario==1?111:113);
    if(scenario==3)f.connect_terminal_error=112; /* No inferred errno class. */
    if(scenario==4)f.disposed_result=0;
    if(scenario==5)f.disposed_result=-1;
    if(scenario==6)c.io.socket_disposed=0;
    if(scenario==7)f.connect_terminal_done=1;
    if(scenario==8)f.connect_terminal_busy=1;
    assert(bess_mb_init(&e,&cfg,&h,&c,0));assert(bess_mb_start(&e,0));
    for(unsigned i=0;i<1000;i++) {
        bess_mb_tick(&e,f.now+1);
        if(e.monitor.state==BESS_MB_WAIT_CONTROL) {
            float values[7];uint64_t g=bess_mb_get_sample(&e,values,f.now+1);
            assert(g);assert(bess_mb_submit_commands(&e,g,.1f,.1f,0,f.now+1));
        }
        tick(&c,&f);
        if(e.monitor.completed_cycles || e.monitor.state==BESS_MB_FAULT_LOCKED)break;
    }
    if(scenario<3) {
        assert(e.monitor.completed_cycles==1 && f.control_attempts==2);
        assert(f.connect_operations>3 && e.monitor.read_recoveries>2);
        assert(f.disposed_checks==(int)e.monitor.read_recoveries);
        assert(f.close_operations==0 && !c.close_failed && !c.reopen_blocked);
    } else {
        assert(e.monitor.state==BESS_MB_FAULT_LOCKED && e.monitor.error==BESS_MB_ERR_HAL);
        assert(c.close_failed && c.fb_error_id==9 && f.control_attempts==0);
        assert(f.connect_operations==1 && f.close_operations==1);
        assert(f.disposed_checks==((scenario==4 || scenario==5)?1:0));
    }
}

/* Regression: read timeout after one completed pair; successful CLOSE,
 * retained RECEIVE EN0/Error103, independent zero proof and a clearing EN0. */
static void receive_retirement103(int scenario) {
    struct bess_raw_tcp c;struct fake f;setup(&c,&f,30);
    struct bess_mb_client e;struct bess_mb_hal h=bess_raw_tcp_callbacks();
    struct bess_mb_config cfg={20,30,200,2,BESS_MB_READ_RECOVERY_UNLIMITED,0};
    f.engine=&e;f.receive_retire_error=scenario==7?99:103;
    if(scenario==1)f.disposed_result=0;
    if(scenario==2)f.disposed_result=-1;
    if(scenario==3)c.io.socket_disposed=0;
    if(scenario==4)f.receive_retire_persists=1;
    assert(bess_mb_init(&e,&cfg,&h,&c,0));assert(bess_mb_start(&e,0));
    int dropped=0;
    for(unsigned i=0;i<1000;i++) {
        bess_mb_tick(&e,f.now+1);
        if(e.monitor.state==BESS_MB_WAIT_CONTROL) {
            float values[7];uint64_t g=bess_mb_get_sample(&e,values,f.now+1);
            assert(g);assert(bess_mb_submit_commands(&e,g,.1f,.1f,0,f.now+1));
        }
        if(scenario==5 && c.retiring && c.operation==BESS_RAW_RECEIVE)
            c.close_done_verified=0; /* Retirement alone cannot stand in for CLOSE Done. */
        tick(&c,&f);
        if(e.monitor.completed_cycles==1 && !dropped) {
            f.receive_ready_at=f.now+50;dropped=1;
        }
        if(e.monitor.completed_cycles==2 || e.monitor.state==BESS_MB_FAULT_LOCKED)break;
    }
    assert(dropped && f.close_operations==1);
    if(scenario==0) {
        assert(e.monitor.completed_cycles==2 && e.monitor.read_recoveries==1);
        assert(!c.close_failed && f.connect_operations==2 && f.control_attempts==4);
        assert(f.disposed_checks==1 && !c.reopen_blocked);
    } else {
        assert(e.monitor.state==BESS_MB_FAULT_LOCKED && c.close_failed);
        assert(e.monitor.completed_cycles==1 && f.connect_operations==1 && f.control_attempts==2);
        assert(e.monitor.p_outcome==BESS_MB_NOT_SENT && e.monitor.q_outcome==BESS_MB_NOT_SENT);
        assert(c.fb_error_id==(uint16_t)(scenario==7?99:103));
        assert(c.retire_attempts==(unsigned)(scenario==4?2:1));
        assert(f.disposed_checks==((scenario==3 || scenario==5 || scenario==7)?0:1));
    }
}
static void ordinary_receive103(void) {
    struct bess_raw_tcp c;struct fake f;setup(&c,&f,30);opened(&c,&f);
    struct bess_mb_hal h=bess_raw_tcp_callbacks();uint8_t out[4];
    assert(h.recv_some(&c,out,sizeof(out))==0);tick(&c,&f);
    f.receive_high_error103=1;tick(&c,&f);
    assert(c.error==BESS_RAW_FB_ERROR && c.fb_error_id==103);
    assert(c.closing && c.operation==BESS_RAW_CLOSE && !c.close_done_verified);
    assert(h.recv_some(&c,out,sizeof(out))==-1 && f.disposed_checks==0);
}
static void unknown_receive103_no_replay(void) {
    struct bess_raw_tcp c;struct fake f;setup(&c,&f,30);
    struct bess_mb_client e;struct bess_mb_hal h=bess_raw_tcp_callbacks();
    struct bess_mb_config cfg={20,30,200,2,BESS_MB_READ_RECOVERY_UNLIMITED,0};
    f.engine=&e;f.receive_retire_error=103;
    assert(bess_mb_init(&e,&cfg,&h,&c,0));assert(bess_mb_start(&e,0));
    int held=0;
    for(unsigned i=0;i<1000;i++) {
        bess_mb_tick(&e,f.now+1);
        if(e.monitor.state==BESS_MB_WAIT_CONTROL) {
            float values[7];uint64_t g=bess_mb_get_sample(&e,values,f.now+1);
            assert(g);assert(bess_mb_submit_commands(&e,g,.1f,.1f,0,f.now+1));
        }
        if(e.monitor.state==BESS_MB_RX_P) {f.receive_ready_at=f.now+1000;held=1;}
        tick(&c,&f);
        if(e.monitor.state==BESS_MB_UNKNOWN_LOCKED)break;
    }
    assert(held && e.monitor.state==BESS_MB_UNKNOWN_LOCKED && e.monitor.p_outcome==BESS_MB_UNKNOWN);
    unsigned sends=f.per_fb[BESS_RAW_SEND],opens=f.connect_operations;
    f.forbid_send=1;
    for(unsigned i=0;i<100;i++){bess_mb_tick(&e,f.now+1);tick(&c,&f);}
    assert(e.monitor.state==BESS_MB_UNKNOWN_LOCKED && e.monitor.p_outcome==BESS_MB_UNKNOWN);
    assert(f.per_fb[BESS_RAW_SEND]==sends && f.connect_operations==opens && f.control_attempts==1);
    assert(f.disposed_checks==1 && c.closed && !c.close_failed);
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
    else if(!strcmp(argv[1],"engine-server-late")) engine_recovery(0);
    else if(!strcmp(argv[1],"engine-read-disconnect")) engine_recovery(1);
    else if(!strcmp(argv[1],"engine-close-stall")) engine_recovery(2);
    else if(!strcmp(argv[1],"engine-read-timeout-retire")) engine_recovery(3);
    else if(!strcmp(argv[1],"retire-error-persists")) retirement_failure(0);
    else if(!strcmp(argv[1],"retire-unexpected-error")) retirement_failure(1);
    else if(!strcmp(argv[1],"close-error9")) close_error9(0);
    else if(!strcmp(argv[1],"close-done-error9")) close_error9(1);
    else if(!strcmp(argv[1],"terminal-connect103")) terminal_connect(0);
    else if(!strcmp(argv[1],"terminal-connect111")) terminal_connect(1);
    else if(!strcmp(argv[1],"terminal-connect113")) terminal_connect(2);
    else if(!strcmp(argv[1],"terminal-unreviewed-error")) terminal_connect(3);
    else if(!strcmp(argv[1],"terminal-socket-not-zero")) terminal_connect(4);
    else if(!strcmp(argv[1],"terminal-socket-read-failure")) terminal_connect(5);
    else if(!strcmp(argv[1],"terminal-no-socket-proof")) terminal_connect(6);
    else if(!strcmp(argv[1],"terminal-done-set")) terminal_connect(7);
    else if(!strcmp(argv[1],"terminal-busy-set")) terminal_connect(8);
    else if(!strcmp(argv[1],"receive-retire103-zero")) receive_retirement103(0);
    else if(!strcmp(argv[1],"receive-retire103-nonzero")) receive_retirement103(1);
    else if(!strcmp(argv[1],"receive-retire103-read-failure")) receive_retirement103(2);
    else if(!strcmp(argv[1],"receive-retire103-no-proof")) receive_retirement103(3);
    else if(!strcmp(argv[1],"receive-retire103-persists")) receive_retirement103(4);
    else if(!strcmp(argv[1],"receive-retire103-no-close-done")) receive_retirement103(5);
    else if(!strcmp(argv[1],"receive-retire99-still-fails")) receive_retirement103(7);
    else if(!strcmp(argv[1],"ordinary-receive103-still-fails")) ordinary_receive103();
    else if(!strcmp(argv[1],"unknown-receive103-no-replay")) unknown_receive103_no_replay();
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
                                       "badstatus", "badlength", "binding", "engine", "engine-unknown",
                                       "engine-server-late", "engine-read-disconnect", "engine-close-stall",
                                       "close-error9", "close-done-error9", "engine-read-timeout-retire",
                                       "retire-error-persists", "retire-unexpected-error", "terminal-connect103",
                                       "terminal-connect111", "terminal-connect113", "terminal-unreviewed-error",
                                       "terminal-socket-not-zero", "terminal-socket-read-failure", "terminal-no-socket-proof",
                                       "terminal-done-set", "terminal-busy-set",
                                       "receive-retire103-zero", "receive-retire103-nonzero", "receive-retire103-read-failure",
                                       "receive-retire103-no-proof", "receive-retire103-persists", "receive-retire103-no-close-done",
                                       "receive-retire99-still-fails", "ordinary-receive103-still-fails", "unknown-receive103-no-replay"])
def test_actual_c_state_machine_and_engine_boundary(harness, scenario):
    result = subprocess.run([str(harness), scenario], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
