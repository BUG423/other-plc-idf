/* Original chart58 equations with fixed model parameters and FLOAT32 storage.
 * exp coefficients are rounded from exp(-0.005/0.1), exp(-0.005/0.05).
 * __builtin_sqrtf is lowered to target hardware with the native builder's
 * -fno-math-errno; ARM inspection must reject any new unresolved math symbol.
 * Host/Octave comparison checks source behavior, not physical BESS accuracy.
 */
#include "bess_native_bess_model.h"
#include <float.h>

_Static_assert(sizeof(float)==4 && FLT_RADIX==2 && FLT_MANT_DIG==24,
               "model requires IEEE binary32 feedback");

static int finite_value(float value) {
    union { float f; uint32_t u; } v;
    v.f=value;
    return (v.u & UINT32_C(0x7f800000))!=UINT32_C(0x7f800000);
}
static float smaller(float a,float b) { return a<b?a:b; }
static float larger(float a,float b) { return a>b?a:b; }
static float clamp(float value,float lower,float upper) {
    return smaller(upper,larger(lower,value));
}

int bess_native_bess_model_init(struct bess_native_bess_model *m) {
    if (!m) return 0;
    m->p_ess=0; m->q_ess=0; m->soc=0.6f;
    m->p_limited=0; m->q_limited=0; m->steps=0;
    m->error=BESS_NATIVE_BESS_OK; m->initialized=1;
    return 1;
}

int bess_native_bess_model_step(struct bess_native_bess_model *m,float p_cmd,float q_cmd) {
    if (!m) return 0;
    if (!finite_value(p_cmd) || !finite_value(q_cmd)) {
        m->error=BESS_NATIVE_BESS_BAD_ARGUMENT; return 0;
    }
    if (m->initialized!=1 || !finite_value(m->p_ess) || !finite_value(m->q_ess) ||
        m->p_ess < -1 || m->p_ess>1 || m->q_ess < -1 || m->q_ess>1 ||
        !finite_value(m->soc) || m->soc<0 || m->soc>1 || m->steps==UINT64_MAX) {
        m->error=BESS_NATIVE_BESS_BAD_STATE; return 0;
    }
    const float a_p=0.95122942450071400909f;
    const float a_q=0.90483741803595957316f;
    float q_lim=clamp(q_cmd,-0.4f,0.4f);
    float p_available=smaller(0.8f,__builtin_sqrtf(larger(1.0f-q_lim*q_lim,0.0f)));
    float p_lim=clamp(p_cmd,-p_available,p_available);
    if ((m->soc<=0.1f && p_lim>0) || (m->soc>=0.9f && p_lim<0)) p_lim=0;
    float p_next=a_p*m->p_ess+(1.0f-a_p)*p_lim;
    float q_next=a_q*m->q_ess+(1.0f-a_q)*q_lim;
    float s_mag=__builtin_sqrtf(p_next*p_next+q_next*q_next);
    /* Preserve source expression P/smag,Q/smag. With fixed Srated1 this
     * projects onto the rated circle; do not extrapolate to other Srated. */
    if (s_mag>1.0f) { p_next/=s_mag; q_next/=s_mag; }
    if ((m->soc<=0.1f && p_next>0) || (m->soc>=0.9f && p_next<0)) p_next=0;
    float d_soc=p_next>=0 ? -(p_next*2.0f/0.95f)/(3600.0f*0.5f)
                              : -(0.95f*p_next*2.0f)/(3600.0f*0.5f);
    float soc_next=clamp(m->soc+BESS_NATIVE_MODEL_TS_S*d_soc,0.1f,0.9f);
    if (!finite_value(p_next) || !finite_value(q_next) || !finite_value(soc_next)) {
        m->error=BESS_NATIVE_BESS_NUMERIC; return 0;
    }
    m->p_ess=p_next; m->q_ess=q_next; m->soc=soc_next;
    m->p_limited=p_lim; m->q_limited=q_lim; m->steps++;
    m->error=BESS_NATIVE_BESS_OK;
    return 1;
}
