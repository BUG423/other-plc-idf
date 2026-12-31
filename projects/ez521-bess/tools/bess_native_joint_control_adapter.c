/* This unit includes the ACTUAL generated POUS.c because MatIEC emits static
 * FB bodies. It contains no C/Python mirror of the optimizer or safety policy.
 * QP and independent protection definitions are source-linked in the manifest.
 */
#include "bess_native_joint_control_adapter.h"
#include "POUS.c"
#ifdef PLCIDF_TRACE_V3
#include "joint_trace.h"
#endif
_Static_assert(sizeof(IEC_REAL)==4 && sizeof(IEC_DINT)==4 && sizeof(IEC_INT)==2,
               "joint bench requires generated REAL32 scalar ABI");

#if defined(__arm__)
/* Clang lowers MatIEC's zero array aggregate assignments to this ARM EABI
 * helper even in freestanding mode. Keep its implementation local to this
 * translation unit; no new manufacturer/runtime import is assumed. Volatile
 * byte stores deliberately prevent lowering this helper back into itself.
 * Arguments follow EABI: writable destination and byte count; no value is
 * returned, no alignment stronger than byte alignment is actually required. */
static void joint_zero_aggregate(void *,size_t) __asm__("__aeabi_memclr4");
__attribute__((used,noinline))
static void joint_zero_aggregate(void *destination,size_t count) {
    volatile uint8_t *bytes=(volatile uint8_t *)destination;
    for(size_t i=0;i<count;i++) bytes[i]=0;
}
#endif

static int blocked(enum bess_mb_state state) {
    return state==BESS_MB_UNKNOWN_LOCKED || state==BESS_MB_PARTIAL_LOCKED ||
           state==BESS_MB_FAULT_LOCKED || state==BESS_MB_UNBOUND ||
           state==BESS_MB_STOPPED || state==BESS_MB_READ_BACKOFF;
}
static void invalidate(struct bess_joint_control_adapter *a) {
    if(a->monitor.output_flags) a->monitor.invalid_frames++;
    a->monitor.output_flags=0; a->monitor.p_cmd=0; a->monitor.q_cmd=0;
}
static void latch(struct bess_joint_control_adapter *a, struct bess_mb_client *c,
                  enum bess_control_error error, uint64_t now) {
    a->monitor.error=error; a->monitor.fault_latched=1;
    invalidate(a); bess_mb_stop(c,now);
}
int bess_joint_control_init(struct bess_joint_control_adapter *a,uint16_t timeout) {
    if(!a) return 0;
    volatile uint8_t *bytes=(volatile uint8_t *)a;
    for(size_t i=0;i<sizeof(*a);i++) bytes[i]=0;
    if(!timeout || timeout>32767) {
        a->monitor.error=BESS_CONTROL_CONFIG; a->monitor.fault_latched=1; return 0;
    }
    a->timeout_scans=timeout;
    return 1;
}
int bess_joint_control_scan(struct bess_joint_control_adapter *a,struct bess_mb_client *c,
                            uint64_t scan,uint64_t control_now,uint64_t engine_now,
                            uint8_t enable) {
    if(!a || !c || !a->timeout_scans) return 0;
    if(enable>1) {latch(a,c,BESS_CONTROL_CONFIG,engine_now);return 0;}
    if(a->monitor.have_scan) {
        if(scan<=a->monitor.last_scan_index) {latch(a,c,BESS_CONTROL_SCAN_ORDER,engine_now);return 0;}
        if(control_now<a->monitor.controller_time_ms || engine_now<a->monitor.engine_time_ms) {
            latch(a,c,BESS_CONTROL_CLOCK,engine_now);return 0;
        }
    }
    a->monitor.have_scan=1; a->monitor.last_scan_index=scan;
    a->monitor.controller_time_ms=control_now; a->monitor.engine_time_ms=engine_now;
    a->monitor.scans++; a->monitor.business_enable=enable;
    if(a->monitor.publish_sequence>=INT32_MAX-1) a->monitor.publish_sequence=1;
    else a->monitor.publish_sequence++;
    if(a->monitor.age_scans<32767) a->monitor.age_scans++;
    if(!enable && c->monitor.state!=BESS_MB_STOPPED && !blocked(c->monitor.state))
        bess_mb_stop(c,engine_now);
    uint8_t new_error=c->monitor.errors!=a->monitor.engine_errors_seen;
    a->monitor.engine_errors_seen=c->monitor.errors;
    if(!enable || a->monitor.fault_latched || new_error || blocked(c->monitor.state) ||
       a->monitor.age_scans>=(int16_t)a->timeout_scans) invalidate(a);
    if(!enable || a->monitor.fault_latched || blocked(c->monitor.state) || new_error ||
       c->monitor.state!=BESS_MB_WAIT_CONTROL) return 1;
    float values[7];
    uint64_t generation=bess_mb_get_sample(c,values,engine_now);
    if(!generation) {invalidate(a);return 1;}
    if(generation<a->monitor.last_generation) {latch(a,c,BESS_CONTROL_GENERATION,engine_now);return 0;}
    if(generation==a->monitor.last_generation) return 1;
    if(a->monitor.input_sequence>=INT32_MAX-1) {
        latch(a,c,BESS_CONTROL_SEQUENCE_EXHAUSTED,engine_now);return 0;
    }
    float dt=.2f;
    if(a->monitor.last_generation) {
        if(c->monitor.read_received_ms<=a->monitor.last_received_ms) {
            latch(a,c,BESS_CONTROL_CLOCK,engine_now);return 0;
        }
        uint64_t elapsed=c->monitor.read_received_ms-a->monitor.last_received_ms;
        /* The short branch is proved <200ms, so REAL conversion needs no
         * unbound 64-bit integer-to-float runtime helper on this target. */
        dt=elapsed>=200u?.2f:(float)(uint32_t)elapsed/1000.0f;
    }
    a->monitor.last_generation=generation;
    a->monitor.last_received_ms=c->monitor.read_received_ms;
    a->monitor.source_frames++; a->monitor.input_sequence++;
    a->monitor.consumed_sequence=a->monitor.input_sequence;
    a->monitor.age_scans=0; a->monitor.dt_s=dt;
    if(a->use_model_feedback) {
        values[4]=a->model_soc; values[5]=a->model_p; values[6]=a->model_q;
    }
    /* Stateless FB scratch is shared between QP and safety to bound task
     * stack. Force/retain wrapper bits must be zeroed before generated init. */
    union {FB_BESS_JOINT_PQ_data__ optimizer; FB_BESS_JOINT_SAFETY_data__ safety;} scratch;
    volatile uint8_t *scratch_bytes=(volatile uint8_t *)&scratch;
    for(size_t i=0;i<sizeof(scratch);i++) scratch_bytes[i]=0;
    for(unsigned i=0;i<7;i++) a->monitor.used_values[i]=values[i];
    a->monitor.used_previous_p=a->previous_p;
    a->monitor.used_previous_q=a->previous_q;
    a->monitor.read_transaction_id=c->monitor.transaction_id;
    a->monitor.calculated_valid=0;
    a->monitor.calculated_p=0;a->monitor.calculated_q=0;
    FB_BESS_JOINT_PQ_data__ *q=&scratch.optimizer;
    FB_BESS_JOINT_PQ_init__(q,0);
    q->EN.value=1; q->XEXECUTE.value=1; q->XINPUTVALID.value=1;
    /* Both choices in this explicit bench profile are simulated feedback:
     * either the PC's seven-slot proxy or PLC chart58's internal estimate. */
    q->XESTIMATEDFEEDBACK.value=1;
    q->RVPU.value=values[0];q->RPLINE.value=values[1];q->RQLINE.value=values[2];
    q->RLOADING.value=values[3];q->RSOC.value=values[4];q->RPESS.value=values[5];q->RQESS.value=values[6];
    q->RPREVP.value=a->previous_p;q->RPREVQ.value=a->previous_q;q->RDTS.value=dt;
    FB_BESS_JOINT_PQ_body__(q);
#ifdef PLCIDF_TRACE_V3
    capture_FB_BESS_JOINT_PQ(q, (uint32_t)generation);
#endif
    int16_t solver_status=q->ISTATUS.value;
    uint8_t solver_valid=q->XVALID.value;
    float solver_p=q->RPCMD.value,solver_q=q->RQCMD.value;
    a->monitor.optimizer_p=solver_p;a->monitor.optimizer_q=solver_q;
    a->monitor.candidate_count=(uint16_t)q->DICANDIDATECOUNT.value;
    FB_BESS_JOINT_SAFETY_data__ *s=&scratch.safety;
    for(size_t i=0;i<sizeof(*s);i++) scratch_bytes[i]=0;
    FB_BESS_JOINT_SAFETY_init__(s,0);
    s->EN.value=1;s->XMEASUREMENTVALID.value=1;
    s->XESTIMATEDFEEDBACK.value=1;
    /* WAIT_CONTROL precedes any control SEND for this generation. The engine
     * would be locked instead if an earlier write remained unresolved. */
    s->XWRITEUNRESOLVED.value=0;
    s->RSOC.value=values[4];s->RLASTACKP.value=a->previous_p;s->RLASTACKQ.value=a->previous_q;
    s->XSOLVERVALID.value=solver_valid;s->RCANDIDATEP.value=solver_p;s->RCANDIDATEQ.value=solver_q;
    FB_BESS_JOINT_SAFETY_body__(s);
#ifdef PLCIDF_TRACE_V3
    capture_FB_BESS_JOINT_SAFETY(s, (uint32_t)generation);
#endif
    a->monitor.solver_status=solver_status;a->monitor.safety_status=s->ISTATUS.value;
    a->monitor.feedback_estimated=1;
    if(!s->XVALID.value) {latch(a,c,BESS_CONTROL_CONFIG,engine_now);return 1;}
    a->monitor.p_cmd=s->RPCMD.value;a->monitor.q_cmd=s->RQCMD.value;
    a->monitor.calculated_p=a->monitor.p_cmd;a->monitor.calculated_q=a->monitor.q_cmd;
    a->monitor.calculated_valid=1;
    a->monitor.mode=s->XRATETRUSTOVERRIDE.value?1:0;
    a->monitor.output_flags=3;
    if(!bess_mb_submit_commands(c,generation,a->monitor.p_cmd,a->monitor.q_cmd,
                                (uint16_t)a->monitor.mode,engine_now)) {
        latch(a,c,BESS_CONTROL_SUBMISSION,engine_now);return 1;
    }
    a->monitor.submitted_generation=generation; a->monitor.submissions++;
    return 1;
}
