#ifndef BESS_NATIVE_JOINT_CONTROL_ADAPTER_H
#define BESS_NATIVE_JOINT_CONTROL_ADAPTER_H
/* Real MatIEC-generated QP+SOC-supervisor integration for this USB bench.
 * Inputs: qualified FC03 seven-slot snapshot, explicit feedback mode and
 * most recently ACKed channel setpoints. Outputs: one candidate per read
 * generation, ready/invalid logical publication and bounded diagnostics.
 * Source ST: safety.st + main.st from examples/open_linux/bess_joint_pq.
 * No target ABI, D-address, device transport or physical timing is asserted
 * by this adapter alone. Header owns generated POUS type inclusion.
 */
#include "bess_native_modbus_client.h"
#include "iec_std_lib.h"
#include "accessor.h"
#ifndef PLCIDF_BESS_POUS_TYPES_INCLUDED
#define PLCIDF_BESS_POUS_TYPES_INCLUDED
#include "POUS.h"
#endif

enum bess_control_error {
    BESS_CONTROL_OK, BESS_CONTROL_CONFIG, BESS_CONTROL_SCAN_ORDER,
    BESS_CONTROL_CLOCK, BESS_CONTROL_GENERATION, BESS_CONTROL_SEQUENCE_EXHAUSTED,
    BESS_CONTROL_SUBMISSION
};
struct bess_joint_control_monitor {
    uint64_t scans, source_frames, invalid_frames, submissions;
    uint64_t last_generation, submitted_generation, last_scan_index;
    uint64_t controller_time_ms, engine_time_ms, last_received_ms;
    uint32_t engine_errors_seen;
    int32_t input_sequence, consumed_sequence, publish_sequence;
    int16_t output_flags, mode, age_scans, solver_status, safety_status;
    float p_cmd, q_cmd, dt_s;
    float used_values[7], used_previous_p, used_previous_q;
    float optimizer_p, optimizer_q, calculated_p, calculated_q;
    uint16_t candidate_count, read_transaction_id;
    uint8_t calculated_valid;
    enum bess_control_error error;
    uint8_t fault_latched, business_enable, have_scan, feedback_estimated;
};
/* The generated optimizer uses ~3KB including MatIEC per-element flags.
 * It is stateless and remains per-call scratch, not D-area persistent state. */
struct bess_joint_control_adapter {
    struct bess_joint_control_monitor monitor;
    uint16_t timeout_scans;
    uint8_t use_model_feedback;
    float model_soc, model_p, model_q, previous_p, previous_q;
};
/* Zero/init caller storage and generated FB defaults. timeout is a positive
 * hold count of nominal5ms scans. No write/start/implicit ACK occurs. Caller
 * must establish initial previous_p/q from the explicit bench provision and
 * retain all unresolved writes across reinitialization boundaries. */
int bess_joint_control_init(struct bess_joint_control_adapter *, uint16_t timeout);
/* Execute once per scheduler scan AFTER engine.tick and BEFORE raw HAL tick.
 * Only WAIT_CONTROL with a new, fresh engine generation invokes the actual
 * QP and safety ST. Calls do not advance command history: caller separately
 * updates previous_p/q from strict per-channel ACKs. External feedback comes
 * from slots4..6 unless use_model_feedback explicitly selects supplied model
 * values; both are simulated/estimated in this bench profile. dt is receive-
 * to-receive scan-derived time, conservatively capped
 * at .2s; first-frame .2s is an explicit bench design interval. No physical
 * clock guarantee. Healthy frames remain valid until timeout/fault; held grid
 * data never causes a second submission for the same read generation.
 *
 * Mode0 means JOINT_OPTIMIZED, mode1 means SOC_PROTECTIVE_P_ZERO in this profile,
 * not the legacy normal/low-voltage enum. Failure invalidates and stops local
 * protocol work without an implicit zero. UNKNOWN/PARTIAL cannot reach a new
 * solver call and are never cleared. Returns1 for an accepted scan,0 on
 * ordering/config error; neither result proves network or physical execution.
 */
int bess_joint_control_scan(struct bess_joint_control_adapter *, struct bess_mb_client *,
                           uint64_t scan_index, uint64_t controller_now_ms,
                           uint64_t engine_now_ms, uint8_t enable);
#endif
