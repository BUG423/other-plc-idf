/* Bounded, callback-bound rawTCP FB adapter. No PLC addresses/ABI are invented.
 * The reference SEND FB accumulates progress while Busy and is not cancelled
 * by EN0. Therefore close changes scheduling ownership before any later tick;
 * it never invokes the former SEND again, including a misleading EN0 reset.
 */
#include "bess_native_raw_tcp_hal.h"

static void zero_bytes(void *p, size_t n) {
    volatile uint8_t *bytes=p;
    for (size_t i=0;i<n;i++) bytes[i]=0;
}
static void copy_bytes(uint8_t *to, const uint8_t *from, size_t n) {
    volatile uint8_t *dst=to;
    for (size_t i=0;i<n;i++) dst[i]=from[i];
}
static int same_bytes(const uint8_t *a, const uint8_t *b, size_t n) {
    for (size_t i=0;i<n;i++) if (a[i]!=b[i]) return 0;
    return 1;
}
static void queue_close(struct bess_raw_tcp *c, enum bess_raw_tcp_error error) {
    if (error!=BESS_RAW_OK) c->error=error;
    c->connected=0; c->completed=0;
    if (c->closing || c->close_failed) return;
    if (c->operation!=BESS_RAW_CLOSE && c->high_invoked)
        c->reopen_blocked=1;
    /* Even after a failed CONNECT there may be a socket to dispose. */
    c->closing=1; c->closed=0; c->operation=BESS_RAW_CLOSE;
    c->phase=BESS_RAW_RESET; c->operation_timed=0; c->high_invoked=0;
}
static int invalid(struct bess_raw_tcp *c, enum bess_raw_tcp_error error) {
    if (c && c->initialized) queue_close(c,error);
    return -1;
}
static void queued(struct bess_raw_tcp *c, enum bess_raw_tcp_fb op, size_t n) {
    c->operation=op; c->phase=BESS_RAW_RESET; c->requested=n;
    c->completed=0; c->operation_timed=0; c->high_invoked=0;
}

int bess_raw_tcp_init(struct bess_raw_tcp *c, const struct bess_raw_tcp_io *io,
                      const uint32_t ids[BESS_RAW_FB_COUNT], uint32_t timeout,
                      uint64_t now) {
    if (!c) return 0;
    zero_bytes(c,sizeof(*c));
    if (!io || !ids || !timeout || !io->word_read || !io->word_write ||
        !io->buffer_read || !io->buffer_write || !io->invoke) return 0;
    for (unsigned i=0;i<BESS_RAW_FB_COUNT;i++) {
        if (!ids[i]) return 0;
        for (unsigned j=0;j<i;j++) if (ids[i]==ids[j]) return 0;
        c->call_ids[i]=ids[i];
    }
    c->io=*io; c->operation_timeout_ms=timeout; c->last_tick_ms=now;
    c->closed=1; c->phase=BESS_RAW_IDLE; c->initialized=1;
    return 1;
}

static int open_begin(void *context, unsigned interface,
                      const uint8_t ip[4], uint16_t port) {
    struct bess_raw_tcp *c=context;
    static const uint8_t peer[4]={192,168,5,13};
    if (!c || !c->initialized) return -1;
    if (!ip || interface!=2 || port!=502 || !same_bytes(ip,peer,4))
        return invalid(c,BESS_RAW_BAD_ARGUMENT);
    if (c->closing || c->close_failed || c->reopen_blocked || !c->closed || c->phase!=BESS_RAW_IDLE)
        return -1;
    c->error=BESS_RAW_OK; c->fb_error_id=0; c->closed=0;
    queued(c,BESS_RAW_CONNECT,0);
    return 0;
}
static int open_poll(void *context) {
    struct bess_raw_tcp *c=context;
    if (!c || !c->initialized || c->closing || c->close_failed) return -1;
    if (c->operation!=BESS_RAW_CONNECT) return invalid(c,BESS_RAW_BAD_ARGUMENT);
    if (c->phase==BESS_RAW_COMPLETE) {
        c->phase=BESS_RAW_IDLE;
        return c->connected?1:-1;
    }
    if (c->phase==BESS_RAW_IDLE) return invalid(c,BESS_RAW_BAD_ARGUMENT);
    return 0;
}
static int send_some(void *context, const uint8_t *data, size_t n) {
    struct bess_raw_tcp *c=context;
    if (!c || !c->initialized) return -1;
    if (!data || !n || n>BESS_RAW_TCP_BUFFER_BYTES) return invalid(c,BESS_RAW_BAD_ARGUMENT);
    if (!c->connected || c->closing || c->close_failed) return -1;
    if (c->phase==BESS_RAW_IDLE) {
        copy_bytes(c->tx,data,n);
        queued(c,BESS_RAW_SEND,n);
        return 0;
    }
    if (c->operation!=BESS_RAW_SEND) return invalid(c,BESS_RAW_BAD_ARGUMENT);
    if (n!=c->requested || !same_bytes(data,c->tx,n)) return invalid(c,BESS_RAW_BUFFER_CHANGED);
    if (c->phase==BESS_RAW_COMPLETE) {
        int result=(int)c->completed;
        c->phase=BESS_RAW_IDLE; c->completed=0;
        return result;
    }
    return 0;
}
static int recv_some(void *context, uint8_t *data, size_t n) {
    struct bess_raw_tcp *c=context;
    if (!c || !c->initialized) return -1;
    if (!data || !n || n>BESS_RAW_TCP_BUFFER_BYTES) return invalid(c,BESS_RAW_BAD_ARGUMENT);
    if (!c->connected || c->closing || c->close_failed) return -1;
    if (c->phase==BESS_RAW_IDLE) {
        queued(c,BESS_RAW_RECEIVE,n);
        return 0;
    }
    if (c->operation!=BESS_RAW_RECEIVE || n!=c->requested)
        return invalid(c,BESS_RAW_BAD_ARGUMENT);
    if (c->phase==BESS_RAW_COMPLETE) {
        int result=(int)c->completed;
        copy_bytes(data,c->rx,c->completed);
        c->phase=BESS_RAW_IDLE; c->completed=0;
        return result;
    }
    return 0;
}
static void close_transport(void *context) {
    struct bess_raw_tcp *c=context;
    if (!c || !c->initialized || c->closing || c->close_failed || c->closed) return;
    queue_close(c,BESS_RAW_OK);
}
struct bess_mb_hal bess_raw_tcp_callbacks(void) {
    struct bess_mb_hal callbacks={open_begin,open_poll,send_some,recv_some,close_transport};
    return callbacks;
}

static int write_word(struct bess_raw_tcp *c, enum bess_raw_tcp_word slot, uint16_t value) {
    return c->io.word_write(c->io.context,c->operation,slot,value)==1;
}
static void failed_operation(struct bess_raw_tcp *c, enum bess_raw_tcp_error error) {
    if (c->operation==BESS_RAW_CLOSE) {
        c->error=error; c->close_failed=1; c->closing=0; c->phase=BESS_RAW_IDLE;
    } else queue_close(c,error);
}
static int prepare_reset(struct bess_raw_tcp *c) {
    if (!write_word(c,BESS_RAW_EN,0)) return 0;
    if (c->operation==BESS_RAW_CONNECT) {
        /* Numeric DWORDs as low/high WORD slots; metadata owns their actual
         * storage and the opaque socket. No NET2-select descriptor is guessed. */
        return write_word(c,BESS_RAW_REMOTE_IP_LO,0x050d) &&
               write_word(c,BESS_RAW_REMOTE_IP_HI,0xc0a8) &&
               write_word(c,BESS_RAW_REMOTE_PORT_LO,502) &&
               write_word(c,BESS_RAW_REMOTE_PORT_HI,0);
    }
    if (c->operation==BESS_RAW_SEND || c->operation==BESS_RAW_RECEIVE) {
        if (!c->requested || c->requested>BESS_RAW_TCP_BUFFER_BYTES ||
            !write_word(c,BESS_RAW_LENGTH,(uint16_t)c->requested)) return 0;
        if (c->operation==BESS_RAW_SEND)
            return c->io.buffer_write(c->io.context,BESS_RAW_SEND,c->tx,c->requested)==1;
    }
    return 1;
}
static int status(struct bess_raw_tcp *c, uint16_t *done, uint16_t *busy) {
    uint16_t error=0, error_id=0;
    if (c->io.word_read(c->io.context,c->operation,BESS_RAW_DONE,done)!=1 ||
        c->io.word_read(c->io.context,c->operation,BESS_RAW_BUSY,busy)!=1 ||
        c->io.word_read(c->io.context,c->operation,BESS_RAW_ERROR,&error)!=1 ||
        c->io.word_read(c->io.context,c->operation,BESS_RAW_ERROR_ID,&error_id)!=1) {
        failed_operation(c,BESS_RAW_BINDING_ERROR); return 0;
    }
    /* Target observation2026-12-02T08:30Z: CONNECT finishes with Done1,
     * Busy1, Error0 and a populated socket. Busy is retained while connected
     * on this target; it must not mask a fresh Done after the EN0 reset.
     * Other FBs retain the stricter rule until independently observed. */
    if (*done>1 || *busy>1 || error>1 ||
        (*done && *busy && c->operation!=BESS_RAW_CONNECT)) {
        failed_operation(c,BESS_RAW_BAD_STATUS); return 0;
    }
    if (error) { c->fb_error_id=error_id; failed_operation(c,BESS_RAW_FB_ERROR); return 0; }
    return 1;
}

void bess_raw_tcp_tick(struct bess_raw_tcp *c, uint64_t now) {
    if (!c || !c->initialized || c->close_failed) return;
    if (now<c->last_tick_ms) queue_close(c,BESS_RAW_CLOCK_ERROR);
    else c->last_tick_ms=now;
    if (c->phase==BESS_RAW_IDLE || c->phase==BESS_RAW_COMPLETE) return;
    if (!c->operation_timed) {
        c->operation_started_ms=c->last_tick_ms; c->operation_timed=1;
    } else if (c->last_tick_ms-c->operation_started_ms>=c->operation_timeout_ms) {
        failed_operation(c,BESS_RAW_TIMEOUT);
        return; /* CLOSE starts on a later scheduler tick; no replay. */
    }
    enum bess_raw_tcp_phase phase=c->phase;
    if (phase==BESS_RAW_RESET) {
        if (!prepare_reset(c)) { failed_operation(c,BESS_RAW_BINDING_ERROR); return; }
    } else if (phase==BESS_RAW_START) {
        if (!write_word(c,BESS_RAW_EN,1)) { failed_operation(c,BESS_RAW_BINDING_ERROR); return; }
    }
    /* Sole invocation site. Callback polling and close() never invoke a FB,
     * so an engine failure and its cleanup cannot cause two calls in one tick. */
    c->invoke_count++;
    if (phase!=BESS_RAW_RESET) c->high_invoked=1;
    if (c->io.invoke(c->io.context,c->call_ids[c->operation])!=1) {
        failed_operation(c,BESS_RAW_BINDING_ERROR); return;
    }
    uint16_t done=0,busy=0;
    if (!status(c,&done,&busy)) return;
    if (phase==BESS_RAW_RESET) {
        if (done || busy) { failed_operation(c,BESS_RAW_BAD_STATUS); return; }
        c->phase=BESS_RAW_START;
        return;
    }
    c->phase=BESS_RAW_POLL;
    if (!done) return;
    if (c->operation==BESS_RAW_CLOSE) {
        c->connected=0; c->closing=0; c->closed=1; c->phase=BESS_RAW_IDLE; c->high_invoked=0;
    } else if (c->operation==BESS_RAW_CONNECT) {
        c->connected=1; c->phase=BESS_RAW_COMPLETE; c->high_invoked=0;
    } else {
        uint16_t transferred=0;
        if (c->io.word_read(c->io.context,c->operation,BESS_RAW_TRANSFERRED,&transferred)!=1) {
            failed_operation(c,BESS_RAW_BINDING_ERROR); return;
        }
        if (!transferred || transferred>c->requested) {
            failed_operation(c,!transferred && c->operation==BESS_RAW_RECEIVE?BESS_RAW_EOF:BESS_RAW_BAD_LENGTH);
            return;
        }
        if (c->operation==BESS_RAW_RECEIVE &&
            c->io.buffer_read(c->io.context,BESS_RAW_RECEIVE,c->rx,transferred)!=1) {
            failed_operation(c,BESS_RAW_BINDING_ERROR); return;
        }
        c->completed=transferred; c->phase=BESS_RAW_COMPLETE; c->high_invoked=0;
    }
}
