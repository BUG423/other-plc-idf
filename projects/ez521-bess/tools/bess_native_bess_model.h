#ifndef BESS_NATIVE_BESS_MODEL_H
#define BESS_NATIVE_BESS_MODEL_H
/* Fixed-parameter FLOAT32 estimate of the original SLX chart58 BESS object.
 * This is simulated/estimated feedback, NOT measured PCS power or BMS SOC.
 * Source: ieee33_bess_adaptiveys_R2022b.slx, chart58 and SID603/SID539;
 * model-audit.json bess_plant records parameters and initial [0,0,0.6].
 * No network, device, clock, heap or retained-storage operation is performed.
 */
#include <stdint.h>

#define BESS_NATIVE_MODEL_TS_S 0.005f

enum bess_native_bess_error {
    BESS_NATIVE_BESS_OK = 0,
    BESS_NATIVE_BESS_BAD_ARGUMENT = 1,
    BESS_NATIVE_BESS_BAD_STATE = 2,
    BESS_NATIVE_BESS_NUMERIC = 3
};

struct bess_native_bess_model {
    float p_ess, q_ess, soc;
    float p_limited, q_limited;
    uint64_t steps;
    enum bess_native_bess_error error;
    uint8_t initialized;
};

/* Initialize a fresh estimated BESS state P=Q=0pu, SOC=0.6 (ratio).
 * Returns1 success,0 for null. Overwrites only this supplied memory, without
 * device effects. Do not use as an automatic fault/SOC reset in a running
 * session: orchestration owns freeze/recovery and application lifecycle.
 */
int bess_native_bess_model_init(struct bess_native_bess_model *model);

/* Advance one original fixed Ts=0.005s step; p_cmd/q_cmd are finite pu.
 * Positive p means discharge, negative p charge. Source limits: Srated1,
 * Pmax0.8, Qmax0.4, SOC[0.1,0.9], E0.5MWh, etaDis/etaCh0.95,
 * tauP0.1s/tauQ0.05s and Sbase2MW. Q supports both signs in chart58;
 * the unchanged supervisor independently restricts its Qcmd to[0,0.4].
 * Success1 validates then replaces model state/limited commands, adds one
 * step, and clears error. Failure0 preserves feedback, limits and step count,
 * recording an error when model is nonnull. Invalid calls are not retried.
 * No wall time is inferred and no catch-up loop is run. Caller chooses the
 * drive (integration uses last acknowledged commands) and freezes on faults.
 * Single-owner use only; no concurrent snapshot atomicity is supplied.
 * Read model.p_ess/q_ess/soc BEFORE controller execution for x[n]; a subsequent
 * successful step yields x[n+1]. Never label these values measured feedback.
 */
int bess_native_bess_model_step(struct bess_native_bess_model *model,
                                float p_cmd, float q_cmd);
#endif
