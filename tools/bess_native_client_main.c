/* Easy521 native client MAIN candidate; no OS syscall or PC forwarding.
 *
 * Inputs: original real simulator Modbus values through the bound rawTCP HAL.
 * Outputs: FC16 P then Q through the engine, plus D200 output mailbox and a
 * guarded D220 diagnostic image for USB. Original ST is generated separately.
 *
 * Target binding is experimental until this application is independently read
 * back and observed on the target. D1000..1171 is the fixed rawTCP parameter/
 * socket/buffer area; D2000..3999 stores this version's private state. These
 * are native D-area byte arrays resolved through SInfo type8, not numeric RAM
 * pointers. The D-address formula is supported by historical native objects
 * and D200/D300 physical observations on this PLC, not a cross-model ABI.
 *
 * MAIN is inherited nominal5ms. Until a physical monotonic clock binding is
 * supplied, engine milliseconds below are EXPLICIT scan-derived nominal time.
 * They do not prove physical deadline/jitter or source-measurement freshness.
 * No automatic recovery of UNKNOWN/PARTIAL is provided in this running image.
 * A download/RUN starts a new provisioned session only after the coordinator
 * reconciles previous writes; power-loss retention is not certified.
 */
#include <stdint.h>
#include <stddef.h>
#include "bess_native_modbus_client.h"
#include "bess_native_raw_tcp_hal.h"
#include "bess_native_client_control_adapter.h"
#ifdef PLCIDF_BUILD_BINDINGS_HEADER
#include "easy521_raw_tcp_bindings.h"
/* A differently mapped metadata file must fail compilation, not silently
 * redirect this fixed application's arguments to other PLC words. */
_Static_assert(E521_TCP_SOCKET_D==1000 && E521_TCP_TX_BUFFER_D==1100 && E521_TCP_RX_BUFFER_D==1140,"shared D map mismatch");
_Static_assert(E521_TCP_CONNECT_CALL_ID==0x62010001u && E521_TCP_SEND_CALL_ID==0x62010002u && E521_TCP_RECEIVE_CALL_ID==0x62010003u && E521_TCP_CLOSE_CALL_ID==0x62010004u,"call ID mismatch");
_Static_assert(E521_TCP_CONNECT_EN_D==1020 && E521_TCP_CONNECT_REMOTE_IP_D==1021 && E521_TCP_CONNECT_REMOTE_PORT_D==1023 && E521_TCP_CONNECT_DONE_D==1025 && E521_TCP_CONNECT_BUSY_D==1026 && E521_TCP_CONNECT_ERROR_D==1027 && E521_TCP_CONNECT_ERROR_ID_D==1028,"CONNECT D map mismatch");
_Static_assert(E521_TCP_SEND_EN_D==1030 && E521_TCP_SEND_LENGTH_D==1031 && E521_TCP_SEND_DONE_D==1032 && E521_TCP_SEND_BUSY_D==1033 && E521_TCP_SEND_TRANSFERRED_D==1034 && E521_TCP_SEND_ERROR_D==1035 && E521_TCP_SEND_ERROR_ID_D==1036,"SEND D map mismatch");
_Static_assert(E521_TCP_RECEIVE_EN_D==1040 && E521_TCP_RECEIVE_LENGTH_D==1041 && E521_TCP_RECEIVE_DONE_D==1042 && E521_TCP_RECEIVE_BUSY_D==1043 && E521_TCP_RECEIVE_TRANSFERRED_D==1044 && E521_TCP_RECEIVE_ERROR_D==1045 && E521_TCP_RECEIVE_ERROR_ID_D==1046,"RECEIVE D map mismatch");
_Static_assert(E521_TCP_CLOSE_EN_D==1050 && E521_TCP_CLOSE_DONE_D==1051 && E521_TCP_CLOSE_BUSY_D==1052 && E521_TCP_CLOSE_ERROR_D==1053 && E521_TCP_CLOSE_ERROR_ID_D==1054,"CLOSE D map mismatch");
#endif

#ifndef PLCIDF_CLIENT_ENABLE
#error "The build must explicitly select business permission"
#endif
#ifndef PLCIDF_CLIENT_MAX_CYCLES
#error "The build must explicitly select finite acceptance or continuous mode"
#endif
#ifndef PLCIDF_CLIENT_READ_ONLY_PROBE
#define PLCIDF_CLIENT_READ_ONLY_PROBE 0
#endif
#ifndef PLCIDF_CLIENT_TARGET_DISPATCH_RETURN
#define PLCIDF_CLIENT_TARGET_DISPATCH_RETURN 0
#endif
_Static_assert(!PLCIDF_CLIENT_READ_ONLY_PROBE || !PLCIDF_CLIENT_ENABLE,
               "raw wrapper probe must have business writes disabled");
_Static_assert(PLCIDF_CLIENT_TARGET_DISPATCH_RETURN==0 ||
               PLCIDF_CLIENT_TARGET_DISPATCH_RETURN==1,"explicit target return is0 or1");

extern volatile uint8_t PLCIDF_CLIENT_STORE[];
extern volatile uint8_t PLCIDF_CLIENT_IO[];
extern volatile uint8_t PLCIDF_CLIENT_PUBLISH[];
extern volatile uint8_t PLCIDF_CLIENT_DIAG[];
extern uint32_t _HC_LD_DEV_MEM_READ_BITS(void *);
extern uint32_t _HC_INTERRUPTFCBYST(void);
extern int TCP_CONNECT(const uint32_t *);
extern int TCP_SEND(const uint32_t *);
extern int TCP_RECEIVE(const uint32_t *);
extern int TCP_CLOSE(const uint32_t *);

/* Same self-contained VSQRT shape already used by the native mailbox build. */
double iec_lib_sqrt(double value) { return __builtin_sqrt(value); }

struct client_state {
    uint32_t magic, version;
    uint64_t scans, nominal_ms;
    struct bess_mb_client engine;
    struct bess_raw_tcp raw;
    struct bess_control_adapter control;
    uint32_t publication;
    int32_t last_dispatch_result;
};
_Static_assert(sizeof(struct client_state)<=4000,"private state escapes D2000..3999");
_Static_assert(PLCIDF_CLIENT_ENABLE==0 || PLCIDF_CLIENT_ENABLE==1,"explicit enable is boolean");

static void zero_local(void *target, size_t length) {
    volatile uint8_t *out=target;
    for (size_t i=0;i<length;i++) out[i]=0;
}
static uint16_t io_read(unsigned d) {
    unsigned offset=2u*(d-1000u);
    return (uint16_t)(PLCIDF_CLIENT_IO[offset] | ((uint16_t)PLCIDF_CLIENT_IO[offset+1]<<8));
}
static void io_write(unsigned d, uint16_t value) {
    unsigned offset=2u*(d-1000u);
    PLCIDF_CLIENT_IO[offset]=(uint8_t)value;
    PLCIDF_CLIENT_IO[offset+1]=(uint8_t)(value>>8);
}
static unsigned word_address(enum bess_raw_tcp_fb op, enum bess_raw_tcp_word word) {
    /* Mirrors the explicit metadata profile, checked again by the builder.
     * 0 means a slot not present for this FB; never dereference it. */
    static const uint16_t map[4][BESS_RAW_WORD_COUNT]={
        {1020,1025,1026,1027,1028,0,0,1021,1022,1023,1024},
        {1030,1032,1033,1035,1036,1031,1034,0,0,0,0},
        {1040,1042,1043,1045,1046,1041,1044,0,0,0,0},
        {1050,1051,1052,1053,1054,0,0,0,0,0,0},
    };
    return op<BESS_RAW_FB_COUNT && word<BESS_RAW_WORD_COUNT ? map[op][word] : 0;
}
static int native_word_read(void *context, enum bess_raw_tcp_fb op,
                             enum bess_raw_tcp_word word, uint16_t *out) {
    (void)context;
    unsigned d=word_address(op,word);
    if (!out || !d) return 0;
    uint16_t value=io_read(d);
    *out=word<=BESS_RAW_ERROR ? (value&1u) : value;
    return 1;
}
static int native_word_write(void *context, enum bess_raw_tcp_fb op,
                              enum bess_raw_tcp_word word, uint16_t value) {
    (void)context;
    unsigned d=word_address(op,word);
    if (!d || !(word==BESS_RAW_EN || word==BESS_RAW_LENGTH || word>=BESS_RAW_REMOTE_IP_LO)) return 0;
    io_write(d,value); return 1;
}
static int native_buffer_read(void *context, enum bess_raw_tcp_fb op, uint8_t *out, size_t n) {
    (void)context;
    if (op!=BESS_RAW_RECEIVE || !out || !n || n>64) return 0;
    for (size_t i=0;i<n;i++) out[i]=PLCIDF_CLIENT_IO[2u*(1140u-1000u)+i];
    return 1;
}
static int native_buffer_write(void *context, enum bess_raw_tcp_fb op, const uint8_t *in, size_t n) {
    (void)context;
    if (op!=BESS_RAW_SEND || !in || !n || n>64) return 0;
    for (size_t i=0;i<n;i++) PLCIDF_CLIENT_IO[2u*(1100u-1000u)+i]=in[i];
    return 1;
}
static int native_invoke(void *context, uint32_t id) {
    struct client_state *s=context;
    int result;
    /* -mlong-calls emits UND NOTYPE + ABS32 literal loads, matching the
     * observed vendor call shape. Only these four checked registry names. */
    switch (id) {
        case UINT32_C(0x62010001): result=TCP_CONNECT(&id); break;
        case UINT32_C(0x62010002): result=TCP_SEND(&id); break;
        case UINT32_C(0x62010003): result=TCP_RECEIVE(&id); break;
        case UINT32_C(0x62010004): result=TCP_CLOSE(&id); break;
        default: return 0;
    }
    s->last_dispatch_result=result;
    /* Public Windows simulator dispatch returns0. On this ARM target the
     * separately flashed read-only probe returned1 and really set CONNECT
     * ErrorID111 and CLOSE ErrorID9 (2026-12-02 probe-io-first evidence).
     * An explicitly selected target profile may require1; do not silently
     * infer a convention or accept arbitrary values. SEND/RECEIVE under this
     * target profile still require real-device acceptance. Return values are
     * local dispatch evidence only; status()/strict Modbus ACKs decide I/O.
     * Probe mode alone can examine either0/1 with all FC16 paths removed. */
    return (result==PLCIDF_CLIENT_TARGET_DISPATCH_RETURN ||
            (PLCIDF_CLIENT_READ_ONLY_PROBE && (result==0 || result==1))) ? 1 : 0;
}
static void publish_word(volatile uint8_t *base, unsigned index, uint16_t value) {
    base[2u*index]=(uint8_t)value; base[2u*index+1]=(uint8_t)(value>>8);
}
static void publish_u32(volatile uint8_t *base, unsigned index, uint32_t value) {
    publish_word(base,index,(uint16_t)(value>>16));
    publish_word(base,index+1,(uint16_t)value);
}
static void publish_real(volatile uint8_t *base, unsigned index, float value) {
    union {float value;uint32_t bits;} v;v.value=value;
    publish_u32(base,index,v.bits);
}
static void publish(struct client_state *s) {
    uint32_t sequence=s->publication+1u;
    if (!sequence || sequence>INT32_MAX) sequence=1;
    s->publication=sequence;
    publish_u32(PLCIDF_CLIENT_PUBLISH,0,sequence);
    publish_u32(PLCIDF_CLIENT_PUBLISH,2,(uint32_t)s->control.monitor.consumed_sequence);
    publish_word(PLCIDF_CLIENT_PUBLISH,4,(uint16_t)s->control.monitor.output_flags);
    publish_real(PLCIDF_CLIENT_PUBLISH,5,s->control.monitor.p_cmd);
    publish_real(PLCIDF_CLIENT_PUBLISH,7,s->control.monitor.q_cmd);
    publish_word(PLCIDF_CLIENT_PUBLISH,9,(uint16_t)s->control.monitor.mode);
    publish_u32(PLCIDF_CLIENT_PUBLISH,10,sequence);
    /* Fixed diagnostic v1: 32 words D220..251, high word first for DWORDs.
     * Last guard is written last. Source age remains unknown in the engine. */
    publish_u32(PLCIDF_CLIENT_DIAG,0,sequence);
    publish_word(PLCIDF_CLIENT_DIAG,2,1);
    publish_word(PLCIDF_CLIENT_DIAG,3,(uint16_t)s->engine.monitor.state);
    publish_word(PLCIDF_CLIENT_DIAG,4,(uint16_t)s->engine.monitor.error);
    publish_word(PLCIDF_CLIENT_DIAG,5,(uint16_t)s->raw.error);
    publish_u32(PLCIDF_CLIENT_DIAG,6,(uint32_t)s->engine.monitor.read_generation);
    publish_u32(PLCIDF_CLIENT_DIAG,8,(uint32_t)s->engine.monitor.completed_cycles);
    publish_u32(PLCIDF_CLIENT_DIAG,10,(uint32_t)s->engine.monitor.tx_bytes);
    publish_u32(PLCIDF_CLIENT_DIAG,12,(uint32_t)s->engine.monitor.rx_bytes);
    publish_word(PLCIDF_CLIENT_DIAG,14,(uint16_t)s->engine.monitor.p_outcome);
    publish_word(PLCIDF_CLIENT_DIAG,15,(uint16_t)s->engine.monitor.q_outcome);
    publish_word(PLCIDF_CLIENT_DIAG,16,(uint16_t)s->raw.fb_error_id);
    publish_word(PLCIDF_CLIENT_DIAG,17,(uint16_t)s->raw.operation);
    publish_word(PLCIDF_CLIENT_DIAG,18,(uint16_t)s->raw.phase);
    publish_word(PLCIDF_CLIENT_DIAG,19,(uint16_t)s->last_dispatch_result);
    publish_u32(PLCIDF_CLIENT_DIAG,20,(uint32_t)s->nominal_ms);
    publish_word(PLCIDF_CLIENT_DIAG,22,(uint16_t)s->control.monitor.error);
    publish_word(PLCIDF_CLIENT_DIAG,23,(uint16_t)PLCIDF_CLIENT_ENABLE);
    publish_u32(PLCIDF_CLIENT_DIAG,24,(uint32_t)s->control.monitor.submissions);
    publish_u32(PLCIDF_CLIENT_DIAG,26,(uint32_t)s->raw.invoke_count);
    publish_word(PLCIDF_CLIENT_DIAG,28,s->raw.connected);
    publish_word(PLCIDF_CLIENT_DIAG,29,0); /* physical clock binding unverified */
    publish_u32(PLCIDF_CLIENT_DIAG,30,sequence);
}
void MAIN(void) {
    struct client_state s;
    uint8_t *bytes=(uint8_t *)&s;
    for (size_t i=0;i<sizeof(s);i++) bytes[i]=PLCIDF_CLIENT_STORE[i];
    struct {uint32_t control,operand,count;} first={UINT32_MAX,UINT32_C(0x06201802),1};
    uint8_t first_scan=(uint8_t)_HC_LD_DEV_MEM_READ_BITS(&first);
    (void)_HC_INTERRUPTFCBYST();
    struct bess_raw_tcp_io io={native_word_read,native_word_write,native_buffer_read,
                              native_buffer_write,native_invoke,&s};
    struct bess_mb_hal hal=bess_raw_tcp_callbacks();
    if (first_scan || s.magic!=UINT32_C(0x42434c50) || s.version!=1) {
        zero_local(&s,sizeof(s));
        for (unsigned i=0;i<2u*(1172u-1000u);i++) PLCIDF_CLIENT_IO[i]=0;
        const uint32_t ids[4]={0x62010001u,0x62010002u,0x62010003u,0x62010004u};
        const struct bess_mb_config config={20,1000,100,500,0,0};
        (void)bess_raw_tcp_init(&s.raw,&io,ids,1000,0);
        (void)bess_mb_init(&s.engine,&config,&hal,&s.raw,0);
        /* NET2 hardware observation2026-12-02: healthy read/compute/P/Q
         * cycles span about200ms, longer than the former20-scan/100ms hold.
         * Keep the mailbox alive for200 nominal5ms scans (1s), matching the
         * engine's whole-phase bound. Engine faults still invalidate it on
         * the next scan; new submissions retain the100ms receive-age gate.
         * This changes integration timing only, not the original ST policy.
         * Physical deadline/jitter and source age remain unverified. */
        (void)bess_control_init(&s.control,200);
        s.magic=UINT32_C(0x42434c50); s.version=1;
        if (PLCIDF_CLIENT_ENABLE || PLCIDF_CLIENT_READ_ONLY_PROBE)
            (void)bess_mb_start(&s.engine,0);
    }
    /* Repair stack-local callback contexts after restoring private state. */
    s.raw.io=io; s.engine.hal=hal; s.engine.hal_context=&s.raw;
    s.scans++; s.nominal_ms+=5;
    bess_mb_tick(&s.engine,s.nominal_ms);
    if (PLCIDF_CLIENT_READ_ONLY_PROBE) {
        /* Skip the complete control/submission path. Even a successful raw
         * wrapper probe cannot construct FC16; stop after the first FC03. */
        if (s.engine.monitor.read_generation)
            bess_mb_stop(&s.engine,s.nominal_ms);
    } else {
        (void)bess_control_scan(&s.control,&s.engine,s.scans,s.nominal_ms,
                                s.nominal_ms,PLCIDF_CLIENT_ENABLE);
    }
    if (PLCIDF_CLIENT_MAX_CYCLES &&
        s.engine.monitor.completed_cycles>=PLCIDF_CLIENT_MAX_CYCLES)
        bess_mb_stop(&s.engine,s.nominal_ms);
    bess_raw_tcp_tick(&s.raw,s.nominal_ms);
    publish(&s);
    for (size_t i=0;i<sizeof(s);i++) PLCIDF_CLIENT_STORE[i]=bytes[i];
}
