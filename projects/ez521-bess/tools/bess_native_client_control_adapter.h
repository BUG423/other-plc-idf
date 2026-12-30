#ifndef BESS_NATIVE_CLIENT_CONTROL_ADAPTER_H
#define BESS_NATIVE_CLIENT_CONTROL_ADAPTER_H
/* Bind the protocol engine to the ORIGINAL MatIEC FB_BESS_MAILBOX, without
 * mirroring or modifying its algorithm. Build against POUS.h/c generated from
 * examples/open_linux/bess_supervisor/mailbox/main.st. This header owns the
 * POUS type inclusion; a caller which already included POUS.h must define
 * PLCIDF_BESS_POUS_TYPES_INCLUDED first. Link the usual MatIEC runtime math.
 * No D mapping, target ABI, persistence placement or hard timing is asserted.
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
struct bess_control_monitor {
    uint64_t scans, source_frames, invalid_frames, submissions;
    uint64_t last_generation, pending_generation, submitted_generation;
    uint64_t last_scan_index, controller_time_ms, engine_time_ms, scan_interval_ms;
    uint64_t skipped_scan_indices;
    uint32_t engine_errors_seen;
    int32_t input_sequence, consumed_sequence, publish_sequence;
    int16_t output_flags, mode, age_scans;
    float p_cmd, q_cmd;
    enum bess_control_error error;
    uint8_t fault_latched, business_enable, have_scan, invalid_gate;
};
struct bess_control_adapter {
    FB_BESS_MAILBOX_data__ mailbox;
    struct bess_control_monitor monitor;
    uint16_t timeout_scans;
    int32_t pending_sequence;
};

/* Zero/init caller-owned persistent context. timeout_scans is explicit 1..32767,
 * counting real FB calls, not milliseconds. Returns 1 or 0 (config error). No
 * engine start, business enable, source injection, device I/O or retention is
 * implied. Context/engine must be jointly reinitialized between sessions;
 * unresolved engine writes must remain persisted/locked by the caller.
 */
int bess_control_init(struct bess_control_adapter *, uint16_t timeout_scans);

/* Call ONCE per original nominal5ms PLC scan, AFTER bess_mb_tick and BEFORE a
 * queued raw HAL tick. Caller supplies both controller scan time and engine
 * monotonic milliseconds; no clock/default EN is synthesized. enable is an
 * explicit 0/1 business permission (MatIEC FB.EN stays true so invalid/timeout
 * handling executes). This adapter does not itself call network HAL/tick.
 *
 * New validated engine generation -> one complete local mailbox frame. Every
 * normal scan runs the actual FB even without a new frame, preserving its
 * original held-snapshot counters and timeout. Only matching consumed sequence,
 * coherent published bookends and ready+valid allow a single submit for that
 * generation. Startup/recovery first-reset scan is never submitted.
 *
 * Fault/unknown/partial/disabled feed one invalid local frame, freeze the core,
 * and never transmit an implicit zero. Disable calls local engine stop; any
 * in-flight write becomes unknown/partial under the engine's existing rules.
 * A latched fault is not cleared here. Returns1 after one FB scan,0 for invalid
 * scan order/clock/config; diagnostics are logical memory only, not device or
 * task-execution proof. No atomic external publication mapping is provided.
 * Seven values keep the engine's [Vpu, Pline, Qline, loading, SOC, Pess, Qess]
 * order/units; Pess >0 denotes discharge, Qess >0 reactive support. The original
 * FB returns P/Q commands in pu and mode 0..3 without an adapter policy change.
 * Time inputs diagnose scan spacing; they do not synthesize missed FB calls or
 * change the original count-based ST timing. Skipped indices are recorded only.
 */
int bess_control_scan(struct bess_control_adapter *, struct bess_mb_client *,
                      uint64_t scan_index, uint64_t controller_now_ms,
                      uint64_t engine_now_ms, uint8_t enable);
#endif
