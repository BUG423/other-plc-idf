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
    /* CONNECT/RECEIVE have no business transmit buffer to replay; successful
     * CLOSE disposes their old socket before their next EN0 reset. A busy
     * SEND is different: EN0 may still transmit its retained old buffer, so
     * its FB must never be reused on a fresh socket in this lifecycle. */
    if (c->operation==BESS_RAW_SEND && c->high_invoked)
        c->reopen_blocked=1;
    /* Even after a failed CONNECT there may be a socket to dispose. */
    c->close_done_verified=0;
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
    c->error=BESS_RAW_OK; c->fb_error_id=0; c->closed=0; c->close_done_verified=0;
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
static int close_poll(void *context) {
    struct bess_raw_tcp *c=context;
    if (!c || !c->initialized || c->close_failed || c->reopen_blocked) return -1;
    return (c->closed && !c->closing && c->phase==BESS_RAW_IDLE)?1:0;
}
struct bess_mb_hal bess_raw_tcp_callbacks(void) {
    struct bess_mb_hal callbacks={open_begin,open_poll,send_some,recv_some,close_transport,close_poll};
    return callbacks;
}

static int write_word(struct bess_raw_tcp *c, enum bess_raw_tcp_word slot, uint16_t value) {
    return c->io.word_write(c->io.context,c->operation,slot,value)==1;
}
static void failed_operation(struct bess_raw_tcp *c, enum bess_raw_tcp_error error) {
    if (c->operation==BESS_RAW_CLOSE || c->retiring) {
        c->error=error; c->close_failed=1; c->closing=0; c->phase=BESS_RAW_IDLE;
    } else queue_close(c,error);
}
static int invoke_once(struct bess_raw_tcp *c) {
    c->invoke_count++;
    return c->io.invoke(c->io.context,c->call_ids[c->operation])==1;
}
static void next_retirement(struct bess_raw_tcp *c) {
    if (c->retire_mask && !c->reopen_blocked) {
        c->retiring=1; c->retire_attempts=0;
        c->operation=(c->retire_mask&(1u<<BESS_RAW_CONNECT))?BESS_RAW_CONNECT:BESS_RAW_RECEIVE;
        c->phase=BESS_RAW_RESET;
    } else {
        c->retiring=0; c->connected=0; c->closing=0; c->closed=1;
        c->operation=BESS_RAW_CLOSE; c->phase=BESS_RAW_IDLE; c->high_invoked=0;
    }
}
static void retire_once(struct bess_raw_tcp *c) {
    /* A Done CLOSE disposed the old socket, but its other FB instances can
     * retain Busy. Reference CONNECT+0x35 reports103 on the first EN0 against
     * that dead socket, then the next EN0 clears outputs. Target evidence:
     * 20261203T043730Z-slx-recovery-implementation/first-run-io.json has a zero
     * socket, CONNECT EN0/Error103 and a subsequent redundant CLOSE/Error9.
     * Retire before exposing closed=1; never fabricate FB output/state writes,
     * open a new socket, or invoke SEND as a cancellation procedure. */
    uint16_t done=0,busy=0,error=0,error_id=0;
    if (!write_word(c,BESS_RAW_EN,0) || !invoke_once(c) ||
        c->io.word_read(c->io.context,c->operation,BESS_RAW_DONE,&done)!=1 ||
        c->io.word_read(c->io.context,c->operation,BESS_RAW_BUSY,&busy)!=1 ||
        c->io.word_read(c->io.context,c->operation,BESS_RAW_ERROR,&error)!=1 ||
        c->io.word_read(c->io.context,c->operation,BESS_RAW_ERROR_ID,&error_id)!=1) {
        failed_operation(c,BESS_RAW_BINDING_ERROR); return;
    }
    c->retire_attempts++;
    if (!done && !busy && !error && !error_id) {
        c->retire_mask=(uint8_t)(c->retire_mask&~(1u<<c->operation));
        c->fb_error_id=0; next_retirement(c); return;
    }
    c->fb_error_id=error_id;
    /* Only this first post-CLOSE terminal status is expected. Other errors,
     * live Busy/Done, or a second uncleared error make cleanup fail closed. */
    uint16_t expected=c->operation==BESS_RAW_CONNECT?103u:107u;
    int accepted=error_id==expected;
    /* Same-target evidence2026-12-04 lowQ-stopped-io.json: after the bounded
     * read pause, CLOSE had completed and retained RECEIVE EN0 reported103;
     * an independent USB read found all40 socket bytes zero. Accept that one
     * retirement status only with a fresh callback proof here. Error103 alone
     * does not prove disposal, and normal RECEIVE/status() errors still fail.
     * The NEXT EN0 must clear every status; persistent103 remains fatal. */
    if (!accepted && c->operation==BESS_RAW_RECEIVE && error_id==103u &&
        c->closing && c->close_done_verified && !done && !busy && error==1 &&
        c->retire_attempts==1 && c->io.socket_disposed &&
        c->io.socket_disposed(c->io.context)==1) accepted=1;
    if (done || busy || error!=1 || !accepted || c->retire_attempts!=1 ||
        c->retire_attempts>=3) failed_operation(c,BESS_RAW_FB_ERROR);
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
    if (error) {
        c->fb_error_id=error_id;
        /* Target first-run-io-r2.json: a CONNECT can terminate, clear the
         * shared40-byte socket itself, and report113. CLOSE on that empty
         * record then reports9. Do not infer disposal from an error number:
         * require the exact terminal flags, a reviewed error observed in this
         * integration, and independent all-zero socket readback. Unknown
         * writes/SEND instances can never use this read-only startup path. */
        if (c->operation==BESS_RAW_CONNECT && !*done && !*busy && !c->reopen_blocked &&
            (error_id==103 || error_id==111 || error_id==113) &&
            c->io.socket_disposed && c->io.socket_disposed(c->io.context)==1) {
            c->error=BESS_RAW_FB_ERROR; c->connected=0; c->completed=0;
            c->closing=1; c->closed=0; c->operation_timed=0; c->high_invoked=0;
            c->retire_mask=(uint8_t)(c->retire_mask|(1u<<BESS_RAW_CONNECT));
            next_retirement(c);
        } else failed_operation(c,BESS_RAW_FB_ERROR);
        return 0;
    }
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
    if (c->retiring) { retire_once(c); return; }
    enum bess_raw_tcp_phase phase=c->phase;
    if (phase==BESS_RAW_RESET) {
        if (!prepare_reset(c)) { failed_operation(c,BESS_RAW_BINDING_ERROR); return; }
    } else if (phase==BESS_RAW_START) {
        if (!write_word(c,BESS_RAW_EN,1)) { failed_operation(c,BESS_RAW_BINDING_ERROR); return; }
    }
    /* Callback polling and close() never invoke a FB,
     * so an engine failure and its cleanup cannot cause two calls in one tick. */
    if (phase!=BESS_RAW_RESET) {
        c->high_invoked=1;
        if (c->operation==BESS_RAW_CONNECT || c->operation==BESS_RAW_RECEIVE)
            c->retire_mask=(uint8_t)(c->retire_mask|(1u<<c->operation));
    }
    if (!invoke_once(c)) {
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
        /* Set only after CLOSE Done passed status validation. The terminal
         * CONNECT/socket-disposed shortcut deliberately cannot set this. */
        c->close_done_verified=1;
        c->high_invoked=0; next_retirement(c);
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
