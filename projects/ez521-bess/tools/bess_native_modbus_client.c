/* Bounded PLC-side Modbus/TCP protocol engine; explicit unbound HAL only.
 * The wire layout follows modbus_realtime.py, NOT the D100/D200 mailbox.
 * NET2/192.168.5.13:502/unit1 is the requested logical endpoint; physical port,
 * runtime ABI, coherent USB monitoring and original-ST scheduling remain
 * integration/target tests. No sockets, SVC, heap, retries of control writes,
 * firmware/package mutation or device deployment is implemented here.
 */
#include "bess_native_modbus_client.h"
#include <float.h>

_Static_assert(sizeof(float)==4 && FLT_RADIX==2 && FLT_MANT_DIG==24 && FLT_MAX_EXP==128,
               "REAL32 IEEE binary32 required");
_Static_assert(sizeof(double)==8 && DBL_MANT_DIG==53 && DBL_MAX_EXP==1024,
               "wire IEEE binary64 required");

static void clear_bytes(void *p, size_t n) {
    volatile uint8_t *b=p; /* Freestanding: no implicit libc memset contract. */
    for (size_t i=0;i<n;i++) b[i]=0;
}
static uint16_t u16(const uint8_t *b) {
    return (uint16_t)(((uint16_t)b[0]<<8)|b[1]);
}
static void put16(uint8_t *b, uint16_t v) {
    b[0]=(uint8_t)(v>>8); b[1]=(uint8_t)v;
}
static void clear_sample(struct bess_mb_client *c) {
    c->monitor.sample_valid=0; c->monitor.command_valid=0;
    c->monitor.rx_age_ms=BESS_MB_UNKNOWN_AGE;
    for (unsigned i=0;i<7;i++) c->monitor.measurements[i]=0;
}
static void close_transport(struct bess_mb_client *c, uint64_t now) {
    if (c->transport_open) {
        c->hal.close(c->hal_context); c->transport_open=0;
        c->close_pending=(uint8_t)(c->hal.close_poll!=0);
        c->close_started_ms=now;
    }
}
static int pending_write(const struct bess_mb_client *c) {
    return c->monitor.p_outcome==BESS_MB_IN_FLIGHT ||
           c->monitor.q_outcome==BESS_MB_IN_FLIGHT;
}
static int partial_write(const struct bess_mb_client *c) {
    return c->monitor.p_outcome==BESS_MB_ACKNOWLEDGED &&
           c->monitor.q_outcome!=BESS_MB_ACKNOWLEDGED;
}
static int locked(const struct bess_mb_client *c) {
    return c->monitor.state==BESS_MB_UNKNOWN_LOCKED ||
           c->monitor.state==BESS_MB_PARTIAL_LOCKED ||
           c->monitor.state==BESS_MB_FAULT_LOCKED;
}
static void fail(struct bess_mb_client *c, enum bess_mb_error e, uint64_t now) {
    c->monitor.error=e; c->monitor.errors++; clear_sample(c); close_transport(c,now);
    if (pending_write(c)) {
        if (c->monitor.p_outcome==BESS_MB_IN_FLIGHT) c->monitor.p_outcome=BESS_MB_UNKNOWN;
        if (c->monitor.q_outcome==BESS_MB_IN_FLIGHT) c->monitor.q_outcome=BESS_MB_UNKNOWN;
        c->monitor.state=BESS_MB_UNKNOWN_LOCKED;
    } else if (partial_write(c)) c->monitor.state=BESS_MB_PARTIAL_LOCKED;
    else if (c->monitor.p_outcome!=BESS_MB_NOT_SENT ||
             c->monitor.q_outcome!=BESS_MB_NOT_SENT ||
             e==BESS_MB_ERR_CLOCK || e==BESS_MB_ERR_SUBMISSION || e==BESS_MB_ERR_STOPPED) {
        c->monitor.state=(e==BESS_MB_ERR_STOPPED)?BESS_MB_STOPPED:BESS_MB_FAULT_LOCKED;
    } else if (c->config.read_recovery_limit==BESS_MB_READ_RECOVERY_UNLIMITED ||
               c->monitor.read_recoveries<c->config.read_recovery_limit) {
        /* Recovery is only for this cycle's read/open/control-wait phase.
         * An initiated/acknowledged/rejected/unknown write never reaches here.
         * Saturate the observation counter: unlimited mode must not wrap. */
        if (c->monitor.read_recoveries<UINT32_MAX) c->monitor.read_recoveries++;
        c->backoff_started_ms=now;
        c->monitor.state=BESS_MB_READ_BACKOFF;
    } else c->monitor.state=BESS_MB_FAULT_LOCKED;
}
static int clock_ok(struct bess_mb_client *c, uint64_t now) {
    if (now<c->last_tick_ms) { if (!locked(c)) fail(c,BESS_MB_ERR_CLOCK,c->last_tick_ms); return 0; }
    c->last_tick_ms=now;
    if (c->monitor.sample_valid) c->monitor.rx_age_ms=now-c->monitor.read_received_ms;
    return 1;
}
static int fresh(struct bess_mb_client *c, uint64_t now) {
    return c->monitor.sample_valid && now>=c->monitor.read_received_ms &&
           now-c->monitor.read_received_ms<c->config.max_received_age_ms;
}
static int phase_ready(struct bess_mb_client *c, uint64_t now) {
    /* Shared by tick and APIs that expose a sample or start a write. An
     * integration callback must not bypass the whole control-wait deadline
     * just because the scheduler has not called tick since read completion. */
    if (now-c->phase_started_ms>=c->config.transaction_timeout_ms) {
        fail(c,BESS_MB_ERR_TIMEOUT,now); return 0;
    }
    enum bess_mb_state s=c->monitor.state;
    if ((s==BESS_MB_WAIT_CONTROL || s==BESS_MB_TX_P || s==BESS_MB_TX_Q) && !fresh(c,now)) {
        fail(c,BESS_MB_ERR_STALE,now); return 0;
    }
    return 1;
}
static void request(struct bess_mb_client *c, uint8_t fc, uint16_t addr,
                    uint16_t count, uint64_t now) {
    c->next_tid++; if (!c->next_tid) c->next_tid=1;
    c->monitor.transaction_id=c->next_tid;
    put16(c->tx,c->next_tid); put16(c->tx+2,0);
    put16(c->tx+4,fc==3?6:15); c->tx[6]=1; c->tx[7]=fc;
    put16(c->tx+8,addr); put16(c->tx+10,count);
    c->tx_length=fc==3?12u:21u;
    if (fc==16) {
        union { double d; uint64_t u; } v;
        v.d=(double)(addr==28?c->monitor.p_cmd:c->monitor.q_cmd);
        c->tx[12]=8;
        for (unsigned i=0;i<8;i++) c->tx[13+i]=(uint8_t)(v.u>>(56-8*i));
    }
    c->tx_offset=0; c->rx_length=0; c->rx_expected=7; c->phase_started_ms=now;
}
static void begin_read(struct bess_mb_client *c, uint64_t now) {
    clear_sample(c);
    c->monitor.p_outcome=BESS_MB_NOT_SENT; c->monitor.q_outcome=BESS_MB_NOT_SENT;
    c->cycle_started_ms=now; request(c,3,0,28,now); c->monitor.state=BESS_MB_TX_READ;
}

int bess_mb_init(struct bess_mb_client *c, const struct bess_mb_config *cfg,
                 const struct bess_mb_hal *hal, void *ctx, uint64_t now) {
    if (!c) return 0;
    clear_bytes(c,sizeof(*c)); c->last_tick_ms=now;
    c->monitor.source_age_ms=BESS_MB_UNKNOWN_AGE; c->monitor.rx_age_ms=BESS_MB_UNKNOWN_AGE;
    if (!cfg || !cfg->cycle_period_ms || !cfg->transaction_timeout_ms ||
        !cfg->max_received_age_ms || !cfg->read_backoff_ms || cfg->previous_write_unresolved>1) {
        c->monitor.error=BESS_MB_ERR_CONFIG; c->monitor.state=BESS_MB_FAULT_LOCKED; return 0;
    }
    c->config=*cfg; c->hal_context=ctx;
    if (hal) c->hal=*hal;
    c->monitor.hal_present=(uint8_t)(hal && hal->open_begin && hal->open_poll &&
                                    hal->send_some && hal->recv_some && hal->close);
    if (cfg->previous_write_unresolved) {
        c->monitor.state=BESS_MB_UNKNOWN_LOCKED; c->monitor.p_outcome=BESS_MB_UNKNOWN;
    } else {
        c->monitor.state=c->monitor.hal_present?BESS_MB_STOPPED:BESS_MB_UNBOUND;
        if (!c->monitor.hal_present) c->monitor.error=BESS_MB_ERR_UNBOUND;
    }
    return 1;
}
int bess_mb_start(struct bess_mb_client *c, uint64_t now) {
    if (!c || c->monitor.state!=BESS_MB_STOPPED || !clock_ok(c,now)) return 0;
    if (!c->monitor.hal_present) { c->monitor.error=BESS_MB_ERR_UNBOUND; return 0; }
    clear_sample(c); c->monitor.p_outcome=BESS_MB_NOT_SENT; c->monitor.q_outcome=BESS_MB_NOT_SENT;
    c->monitor.state=c->close_pending?BESS_MB_READ_BACKOFF:BESS_MB_OPEN_BEGIN;
    c->backoff_started_ms=now; c->phase_started_ms=now; return 1;
}
static int decode_measurements(struct bess_mb_client *c) {
    static const double lo[7]={0.5,-2.5,-2.5,0,0,-1,-1};
    static const double hi[7]={1.5,2.5,2.5,2,1,1,1};
    float values[7];
    for (unsigned i=0;i<7;i++) {
        union { uint64_t u; double d; } v; v.u=0;
        for (unsigned j=0;j<8;j++) v.u=(v.u<<8)|c->rx[9+8*i+j];
        /* Bounds reuse the current REAL32 strategy snapshot guard, not the
         * unbounded Python function's acceptance or a new physical rating. */
        if ((v.u&UINT64_C(0x7ff0000000000000))==UINT64_C(0x7ff0000000000000) ||
            v.d<lo[i] || v.d>hi[i]) return 0;
        values[i]=(float)v.d;
    }
    for (unsigned i=0;i<7;i++) c->monitor.measurements[i]=values[i];
    return 1;
}
static void response(struct bess_mb_client *c, uint64_t now) {
    uint8_t fc=c->tx[7];
    if (c->rx[7]==(uint8_t)(fc|128)) {
        if (c->rx_length!=9) { fail(c,BESS_MB_ERR_LENGTH,now); return; }
        c->monitor.exception_code=c->rx[8];
        /* Only illegal function/address/value is a definite protocol rejection.
         * E.g. exception 5 acknowledges ongoing processing; device failure or
         * gateway exceptions do not prove a write had no effect. */
        if (fc==16 && c->rx[8]>=1 && c->rx[8]<=3) {
            if (c->monitor.state==BESS_MB_RX_P) c->monitor.p_outcome=BESS_MB_REJECTED;
            else c->monitor.q_outcome=BESS_MB_REJECTED;
        }
        fail(c,BESS_MB_ERR_EXCEPTION,now); return;
    }
    if (c->rx[7]!=fc) { fail(c,BESS_MB_ERR_FUNCTION,now); return; }
    if (fc==3) {
        if (c->rx_length!=65 || c->rx[8]!=56) { fail(c,BESS_MB_ERR_LENGTH,now); return; }
        if (!decode_measurements(c)) { fail(c,BESS_MB_ERR_VALUE,now); return; }
        if (c->monitor.read_generation==UINT64_MAX) { fail(c,BESS_MB_ERR_SUBMISSION,now); return; }
        c->monitor.read_generation++; c->monitor.read_received_ms=now;
        c->monitor.error=BESS_MB_ERR_NONE;
        c->monitor.rx_age_ms=0; c->monitor.sample_valid=1;
        c->monitor.state=BESS_MB_WAIT_CONTROL; c->phase_started_ms=now;
    } else {
        if (c->rx_length!=12 || u16(c->rx+8)!=u16(c->tx+8) || u16(c->rx+10)!=4) {
            fail(c,BESS_MB_ERR_ACK,now); return;
        }
        if (c->monitor.state==BESS_MB_RX_P) {
            c->monitor.p_outcome=BESS_MB_ACKNOWLEDGED;
            if (!fresh(c,now)) { fail(c,BESS_MB_ERR_STALE,now); return; }
            request(c,16,32,4,now); c->monitor.state=BESS_MB_TX_Q;
        } else {
            c->monitor.q_outcome=BESS_MB_ACKNOWLEDGED; c->monitor.completed_cycles++;
            c->monitor.last_cycle_ms=now-c->cycle_started_ms;
            c->monitor.state=BESS_MB_WAIT_PERIOD; clear_sample(c);
        }
    }
}
void bess_mb_tick(struct bess_mb_client *c, uint64_t now) {
    if (!c || !clock_ok(c,now)) return;
    c->monitor.ticks++;
    enum bess_mb_state s=c->monitor.state;
    if (locked(c) || s==BESS_MB_STOPPED || s==BESS_MB_UNBOUND) return;
    if (s==BESS_MB_READ_BACKOFF) {
        /* close() may only queue a vendor FB. Poll its distinct bounded
         * cleanup before opening any new socket; a stalled/unsafe cleanup is
         * a hard fault, even under unlimited read-only reconnect mode. */
        if (c->close_pending) {
            int r=c->hal.close_poll(c->hal_context);
            if (r==1) c->close_pending=0;
            else if (r<0 || r>1 ||
                     now-c->close_started_ms>=c->config.transaction_timeout_ms) {
                c->monitor.error=(r==0)?BESS_MB_ERR_TIMEOUT:BESS_MB_ERR_HAL;
                c->monitor.errors++; c->monitor.state=BESS_MB_FAULT_LOCKED;
            }
            return;
        }
        if (now-c->backoff_started_ms>=c->config.read_backoff_ms) {
            c->monitor.state=BESS_MB_OPEN_BEGIN; c->phase_started_ms=now;
        }
        return;
    }
    if (s==BESS_MB_WAIT_PERIOD) {
        if (now-c->cycle_started_ms>=c->config.cycle_period_ms) begin_read(c,now);
        return;
    }
    if (!phase_ready(c,now)) return;
    if (s==BESS_MB_WAIT_CONTROL) return;
    if (s==BESS_MB_OPEN_BEGIN || s==BESS_MB_OPEN_POLL) {
        int r;
        if (s==BESS_MB_OPEN_BEGIN) {
            static const uint8_t ip[4]={192,168,5,13};
            c->transport_open=1; r=c->hal.open_begin(c->hal_context,2,ip,502);
        } else r=c->hal.open_poll(c->hal_context);
        if (r<0 || r>1) fail(c,BESS_MB_ERR_HAL,now);
        else if (r==1) begin_read(c,now);
        else c->monitor.state=BESS_MB_OPEN_POLL;
        return;
    }
    if (s==BESS_MB_TX_READ || s==BESS_MB_TX_P || s==BESS_MB_TX_Q) {
        size_t n=c->tx_length-c->tx_offset; if (n>BESS_MB_IO_BUDGET) n=BESS_MB_IO_BUDGET;
        /* Calling the first control send initiates an operation. Even a HAL
         * error may conceal enqueued bytes: its ACK must resolve this attempt. */
        if (s==BESS_MB_TX_P) c->monitor.p_outcome=BESS_MB_IN_FLIGHT;
        if (s==BESS_MB_TX_Q) c->monitor.q_outcome=BESS_MB_IN_FLIGHT;
        int r=c->hal.send_some(c->hal_context,c->tx+c->tx_offset,n);
        if (r<0 || (size_t)r>n) { fail(c,BESS_MB_ERR_HAL,now); return; }
        c->tx_offset+=(size_t)r; c->monitor.tx_bytes+=(unsigned)r;
        if (c->tx_offset==c->tx_length) c->monitor.state=
            s==BESS_MB_TX_READ?BESS_MB_RX_READ:(s==BESS_MB_TX_P?BESS_MB_RX_P:BESS_MB_RX_Q);
        return;
    }
    if (s==BESS_MB_RX_READ || s==BESS_MB_RX_P || s==BESS_MB_RX_Q) {
        size_t n=c->rx_expected-c->rx_length; if (n>BESS_MB_IO_BUDGET) n=BESS_MB_IO_BUDGET;
        int r=c->hal.recv_some(c->hal_context,c->rx+c->rx_length,n);
        if (r<0 || (size_t)r>n) { fail(c,BESS_MB_ERR_HAL,now); return; }
        c->rx_length+=(size_t)r; c->monitor.rx_bytes+=(unsigned)r;
        if (c->rx_length==7 && c->rx_expected==7) {
            uint16_t len=u16(c->rx+4);
            if (u16(c->rx)!=c->monitor.transaction_id || u16(c->rx+2)!=0 || c->rx[6]!=1) {
                fail(c,BESS_MB_ERR_MBAP,now); return;
            }
            if (len<3 || len>59) { fail(c,BESS_MB_ERR_LENGTH,now); return; }
            c->rx_expected=6u+len;
        }
        if (c->rx_length==c->rx_expected) response(c,now);
    }
}
uint64_t bess_mb_get_sample(struct bess_mb_client *c, float out[7], uint64_t now) {
    if (!out) return 0;
    for (unsigned i=0;i<7;i++) out[i]=0;
    if (!c || !clock_ok(c,now) || c->monitor.state!=BESS_MB_WAIT_CONTROL) return 0;
    if (!phase_ready(c,now)) return 0;
    for (unsigned i=0;i<7;i++) out[i]=c->monitor.measurements[i];
    return c->monitor.read_generation;
}
int bess_mb_submit_commands(struct bess_mb_client *c, uint64_t gen,
                            float p, float q, uint16_t mode, uint64_t now) {
    union { float f; uint32_t u; } a,b; a.f=p; b.f=q;
    if (!c || !clock_ok(c,now) || c->monitor.state!=BESS_MB_WAIT_CONTROL) return 0;
    if (!phase_ready(c,now)) return 0;
    if (gen!=c->monitor.read_generation || !gen || mode>3 ||
        (a.u&0x7f800000u)==0x7f800000u || (b.u&0x7f800000u)==0x7f800000u ||
        p<-.8f || p>.8f || q<0 || q>.4f) {
        fail(c,BESS_MB_ERR_SUBMISSION,now); return 0;
    }
    c->monitor.p_cmd=p; c->monitor.q_cmd=q; c->monitor.mode=mode;
    c->monitor.command_valid=1; c->monitor.submissions++;
    request(c,16,28,4,now); c->monitor.state=BESS_MB_TX_P; return 1;
}
void bess_mb_stop(struct bess_mb_client *c, uint64_t now) {
    if (!c || !clock_ok(c,now) || locked(c)) return;
    if (c->monitor.state==BESS_MB_UNBOUND) return;
    fail(c,BESS_MB_ERR_STOPPED,now);
}
