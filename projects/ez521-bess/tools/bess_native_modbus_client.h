#ifndef BESS_NATIVE_MODBUS_CLIENT_H
#define BESS_NATIVE_MODBUS_CLIENT_H
/* Offline-tested PLC-side protocol candidate, NOT a bound NET2 driver/app.
 * Source contract: modbus_realtime.py poll_loop and plc/modbus_register_map.csv:
 * FC03 0/28 -> seven BE binary64 values; FC16 28/4 then FC16 32/4.
 * No D-area mapping, socket/SVC ABI, physical NET2 routing or deployment is
 * asserted. The integrator supplies the original ST task and a verified HAL.
 */
#include <stdint.h>
#include <stddef.h>

#define BESS_MB_IO_BUDGET 64u
#define BESS_MB_FRAME_CAPACITY 65u
#define BESS_MB_UNKNOWN_AGE UINT64_MAX
/* Explicit opt-in; 0 disables recovery and 1..65534 retain finite semantics. */
#define BESS_MB_READ_RECOVERY_UNLIMITED UINT16_MAX

enum bess_mb_state {
    BESS_MB_UNBOUND, BESS_MB_STOPPED, BESS_MB_OPEN_BEGIN, BESS_MB_OPEN_POLL,
    BESS_MB_TX_READ, BESS_MB_RX_READ, BESS_MB_WAIT_CONTROL,
    BESS_MB_TX_P, BESS_MB_RX_P, BESS_MB_TX_Q, BESS_MB_RX_Q,
    BESS_MB_WAIT_PERIOD, BESS_MB_READ_BACKOFF,
    BESS_MB_FAULT_LOCKED, BESS_MB_UNKNOWN_LOCKED, BESS_MB_PARTIAL_LOCKED
};
enum bess_mb_outcome {
    BESS_MB_NOT_SENT, BESS_MB_IN_FLIGHT, BESS_MB_ACKNOWLEDGED,
    BESS_MB_REJECTED, BESS_MB_UNKNOWN
};
enum bess_mb_error {
    BESS_MB_ERR_NONE, BESS_MB_ERR_CONFIG, BESS_MB_ERR_UNBOUND,
    BESS_MB_ERR_HAL, BESS_MB_ERR_TIMEOUT, BESS_MB_ERR_MBAP,
    BESS_MB_ERR_FUNCTION, BESS_MB_ERR_EXCEPTION, BESS_MB_ERR_LENGTH,
    BESS_MB_ERR_VALUE, BESS_MB_ERR_ACK, BESS_MB_ERR_STALE,
    BESS_MB_ERR_CLOCK, BESS_MB_ERR_SUBMISSION, BESS_MB_ERR_STOPPED
};

/* All callbacks MUST be bounded, nonblocking, and single-owner. No callback
 * may retry/reconnect/replay invisibly. open_begin is called once per attempt;
 * open_poll only polls that same attempt: -1=failure,0=pending,1=connected.
 * logical_interface=2 REQUESTS NET2; it proves no physical port binding.
 * send_some/recv_some: -1=failure (recv includes EOF),0=would-block,
 * 1..capacity=bytes accepted/received. They may NOT return >capacity.
 * close disposes local transport once, without sending business data. An
 * asynchronous adapter supplies close_poll: -1=unsafe/failed cleanup,
 * 0=pending,1=closed and safe to reopen. NULL means close is synchronous.
 * Cleanup has transaction_timeout_ms as its own deadline. No reconnect may
 * start while cleanup remains pending, even when read_backoff_ms has elapsed.
 * One tick calls at most one open/poll/send/recv/close_poll plus close on failure;
 * send/recv capacity never exceeds BESS_MB_IO_BUDGET. Unknown writes latch.
 */
struct bess_mb_hal {
    int (*open_begin)(void *, unsigned logical_interface,
                      const uint8_t peer_ipv4[4], uint16_t port);
    int (*open_poll)(void *);
    int (*send_some)(void *, const uint8_t *, size_t capacity);
    int (*recv_some)(void *, uint8_t *, size_t capacity);
    void (*close)(void *);
    int (*close_poll)(void *);
};

struct bess_mb_config {
    uint32_t cycle_period_ms;       /* Minimum read-cycle start spacing, >0. */
    uint32_t transaction_timeout_ms;/* Whole send+response/open/control/close. */
    uint32_t max_received_age_ms;   /* Local receive age; NOT source age. */
    uint32_t read_backoff_ms;       /* Explicit delay before read-only reopen. */
    uint16_t read_recovery_limit;   /* 0=off; finite total, or UNLIMITED sentinel. */
    uint8_t previous_write_unresolved; /* Persisted unresolved write -> lock. */
};

/* Logical monitoring snapshot only; NONE of these members has a verified
 * USB/D-register address. Copy under the caller's coherent publication scheme.
 * ACK means Modbus acceptance, not ST execution or physical actuator response.
 * source_age_ms stays UNKNOWN: original FC03 data has no source timestamp.
 * rx_age_ms measures only time since this engine accepted a complete reply.
 */
struct bess_mb_monitor {
    enum bess_mb_state state;
    enum bess_mb_error error;
    enum bess_mb_outcome p_outcome, q_outcome;
    uint64_t tx_bytes, rx_bytes, ticks, completed_cycles, submissions;
    uint64_t read_generation, last_cycle_ms, rx_age_ms, source_age_ms;
    uint64_t read_received_ms;
    uint32_t read_recoveries, errors;
    uint16_t transaction_id, mode;
    uint8_t exception_code, sample_valid, command_valid;
    uint8_t hal_present, transport_binding_verified, deployed;
    float measurements[7], p_cmd, q_cmd;
};

/* Fixed allocation, no heap. Caller must not mutate internals while active. */
struct bess_mb_client {
    struct bess_mb_config config;
    struct bess_mb_hal hal;
    void *hal_context;
    struct bess_mb_monitor monitor;
    uint8_t tx[BESS_MB_FRAME_CAPACITY], rx[BESS_MB_FRAME_CAPACITY];
    size_t tx_length, tx_offset, rx_length, rx_expected;
    uint64_t phase_started_ms, cycle_started_ms, last_tick_ms, backoff_started_ms;
    uint64_t close_started_ms;
    uint16_t next_tid;
    uint8_t transport_open, close_pending;
};

/* Returns 1 for valid config (even when HAL absent/unbound), 0 otherwise.
 * All time arguments are monotonic milliseconds, uint64 without wrap. Config
 * has no inferred periods. This is NOT an unknown-resolution operation:
 * orchestration must persist/pass previous_write_unresolved across restarts.
 */
int bess_mb_init(struct bess_mb_client *, const struct bess_mb_config *,
                 const struct bess_mb_hal *, void *hal_context, uint64_t now_ms);
/* Start only a stopped, bound candidate. Locked states are never cleared. */
int bess_mb_start(struct bess_mb_client *, uint64_t now_ms);
/* Advance bounded protocol work. No network/PLC call exists without HAL. */
void bess_mb_tick(struct bess_mb_client *, uint64_t now_ms);
/* Copies seven REAL32 values only in WAIT_CONTROL with fresh receive age.
 * Returns generation token (0 on unavailable), after checking the same whole
 * phase deadline and receive age as tick. Zeroes values when unavailable.
 * Tokens identify reads within this initialized instance, not persisted
 * sessions or another/reinitialized controller instance. Integration must
 * separately prevent stale controller submissions across such boundaries.
 */
uint64_t bess_mb_get_sample(struct bess_mb_client *, float values[7], uint64_t now_ms);
/* Submit output from the separately integrated ST for exactly this generation.
 * Finite P[-.8,.8], Q[0,.4], mode0..3 required. Returns1 accepted locally,
 * 0 rejected/latched. Acceptance does not prove ST execution/physical response.
 */
int bess_mb_submit_commands(struct bess_mb_client *, uint64_t generation,
                            float p, float q, uint16_t mode, uint64_t now_ms);
/* Local transport stop only: no zero command, CPU STOP or device write.
 * Any unresolved write -> UNKNOWN; P-only acknowledgement -> PARTIAL lock.
 */
void bess_mb_stop(struct bess_mb_client *, uint64_t now_ms);
#endif
