/* Actual generated ST glue. The translation unit includes POUS.c because
 * this MatIEC revision emits static FB functions. Do not also compile another
 * copy of POUS.c in this unit or link the legacy device MAIN adapter. Source
 * provenance/numeric validation belongs to the build manifest; no Python
 * strategy, controller rewrite, guessed native ABI or device mapping is used.
 */
#include "bess_native_client_control_adapter.h"
#include "POUS.c"

_Static_assert(sizeof(IEC_REAL)==4 && sizeof(IEC_DINT)==4 && sizeof(IEC_INT)==2,
               "adapter requires the existing REAL32 mailbox scalar ABI");

static int blocked(enum bess_mb_state state) {
    return state==BESS_MB_UNKNOWN_LOCKED || state==BESS_MB_PARTIAL_LOCKED ||
           state==BESS_MB_FAULT_LOCKED || state==BESS_MB_UNBOUND ||
           state==BESS_MB_STOPPED || state==BESS_MB_READ_BACKOFF;
}
static void latch(struct bess_control_adapter *a, struct bess_mb_client *c,
                  enum bess_control_error error, uint64_t now) {
    a->monitor.error=error; a->monitor.fault_latched=1;
    a->monitor.pending_generation=0;
    bess_mb_stop(c,now); /* Local cancellation only; never an actuator zero. */
}
static int frame(struct bess_control_adapter *a, const float *v, int16_t flags) {
    /* Reserve the final sequence for an invalidation frame. Sequence rollover
     * is unsupported; exhaustion must not leave a valid held snapshot active. */
    if (a->monitor.input_sequence==INT32_MAX ||
        (flags!=0 && a->monitor.input_sequence>=INT32_MAX-1)) {
        a->monitor.error=BESS_CONTROL_SEQUENCE_EXHAUSTED;
        a->monitor.fault_latched=1; return 0;
    }
    a->monitor.input_sequence++;
    FB_BESS_MAILBOX_data__ *fb=&a->mailbox;
    fb->DIINPUTSEQBEGIN.value=a->monitor.input_sequence;
    fb->IINPUTFLAGS.value=flags;
    if (v) {
        fb->RINPUTVPU.value=v[0]; fb->RINPUTPLINE.value=v[1];
        fb->RINPUTQLINE.value=v[2]; fb->RINPUTLOADING.value=v[3];
        fb->RINPUTSOC.value=v[4]; fb->RINPUTPESS.value=v[5]; fb->RINPUTQESS.value=v[6];
    }
    fb->DIINPUTSEQEND.value=a->monitor.input_sequence;
    return 1;
}
int bess_control_init(struct bess_control_adapter *a, uint16_t timeout) {
    if (!a) return 0;
    volatile uint8_t *p=(volatile uint8_t *)a;
    for (size_t i=0;i<sizeof(*a);i++) p[i]=0;
    if (!timeout || timeout>32767) {
        a->monitor.error=BESS_CONTROL_CONFIG; a->monitor.fault_latched=1; return 0;
    }
    a->timeout_scans=timeout;
    FB_BESS_MAILBOX_init__(&a->mailbox,0);
    a->mailbox.ITIMEOUTSCANS.value=(INT)timeout;
    a->monitor.invalid_gate=1;
    return 1;
}
int bess_control_scan(struct bess_control_adapter *a, struct bess_mb_client *c,
                      uint64_t scan, uint64_t control_now, uint64_t engine_now,
                      uint8_t enable) {
    if (!a || !c || !a->timeout_scans) return 0;
    if (enable>1) { latch(a,c,BESS_CONTROL_CONFIG,engine_now); return 0; }
    if (a->monitor.have_scan) {
        if (scan<=a->monitor.last_scan_index) {
            latch(a,c,BESS_CONTROL_SCAN_ORDER,engine_now); return 0;
        }
        if (control_now<a->monitor.controller_time_ms || engine_now<a->monitor.engine_time_ms) {
            latch(a,c,BESS_CONTROL_CLOCK,engine_now); return 0;
        }
        a->monitor.scan_interval_ms=control_now-a->monitor.controller_time_ms;
        a->monitor.skipped_scan_indices+=scan-a->monitor.last_scan_index-1;
    }
    a->monitor.have_scan=1; a->monitor.last_scan_index=scan;
    a->monitor.controller_time_ms=control_now; a->monitor.engine_time_ms=engine_now;
    a->monitor.business_enable=enable;
    if (!enable && c->monitor.state!=BESS_MB_STOPPED && !blocked(c->monitor.state))
        bess_mb_stop(c,engine_now);

    uint8_t new_error=c->monitor.errors!=a->monitor.engine_errors_seen;
    a->monitor.engine_errors_seen=c->monitor.errors;
    int invalid=!enable || a->monitor.fault_latched || new_error || blocked(c->monitor.state);
    uint64_t generation=0;
    if (!invalid && c->monitor.state==BESS_MB_WAIT_CONTROL) {
        float values[7];
        generation=bess_mb_get_sample(c,values,engine_now);
        if (!generation) invalid=1; /* get_sample also enforces full deadline. */
        else if (generation<a->monitor.last_generation ||
                 (a->monitor.pending_generation && generation!=a->monitor.pending_generation)) {
            latch(a,c,BESS_CONTROL_GENERATION,engine_now); invalid=1;
        } else if (generation>a->monitor.last_generation) {
            if (!frame(a,values,5)) {
                latch(a,c,BESS_CONTROL_SEQUENCE_EXHAUSTED,engine_now); invalid=1;
            } else {
                a->monitor.last_generation=generation;
                a->monitor.pending_generation=generation;
                a->pending_sequence=a->monitor.input_sequence;
                a->monitor.source_frames++; a->monitor.invalid_gate=0;
            }
        }
    }
    if (invalid) {
        a->monitor.pending_generation=0;
        if (!a->monitor.invalid_gate) {
            if (!frame(a,0,0)) latch(a,c,BESS_CONTROL_SEQUENCE_EXHAUSTED,engine_now);
            a->monitor.invalid_frames++; a->monitor.invalid_gate=1;
        }
    }

    /* This is the sole FB call per accepted PLC scan, including no-new-data,
     * disabled, and communication failure scans. Core code remains unchanged. */
    a->mailbox.EN.value=1;
    a->mailbox.ITIMEOUTSCANS.value=(INT)a->timeout_scans;
    FB_BESS_MAILBOX_body__(&a->mailbox);
    a->monitor.scans++;
    a->monitor.consumed_sequence=a->mailbox.DICONSUMEDINPUTSEQ.value;
    a->monitor.publish_sequence=a->mailbox.DIOUTPUTPUBLISHBEGIN.value;
    a->monitor.output_flags=a->mailbox.IOUTPUTFLAGS.value;
    a->monitor.age_scans=a->mailbox.IAGESCANS.value;
    a->monitor.p_cmd=a->mailbox.ROUTPUTPCMD.value;
    a->monitor.q_cmd=a->mailbox.ROUTPUTQCMD.value;
    a->monitor.mode=a->mailbox.IOUTPUTMODE.value;

    if (!invalid && enable && generation && generation==a->monitor.pending_generation &&
        c->monitor.state==BESS_MB_WAIT_CONTROL &&
        a->monitor.consumed_sequence==a->pending_sequence &&
        a->monitor.publish_sequence>0 &&
        a->monitor.publish_sequence==a->mailbox.DIOUTPUTPUBLISHEND.value &&
        a->monitor.output_flags==3) {
        if (bess_mb_submit_commands(c,generation,a->monitor.p_cmd,a->monitor.q_cmd,
                                    (uint16_t)a->monitor.mode,engine_now)) {
            a->monitor.submitted_generation=generation;
            a->monitor.pending_generation=0; a->monitor.submissions++;
        } else latch(a,c,BESS_CONTROL_SUBMISSION,engine_now);
    }
    return 1;
}
