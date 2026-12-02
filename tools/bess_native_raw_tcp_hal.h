#ifndef BESS_NATIVE_RAW_TCP_HAL_H
#define BESS_NATIVE_RAW_TCP_HAL_H
/* Candidate adapter for bess_native_modbus_client, with NO physical binding.
 * Four explicit callback-bound IDs select CONNECT/SEND/RECEIVE/CLOSE. Their
 * logical word slots below must be mapped by separately reviewed symbol/PLC
 * metadata. No descriptor second DWORD, D address or native syscall is guessed.
 * Static reference: korea-v410-rawtcp-bridge-facts.json, TCP_* operand lists
 * and Busy/EN behavior; current physical firmware acceptance remains unknown.
 */
#include "bess_native_modbus_client.h"

#define BESS_RAW_TCP_SOCKET_BYTES 40u
#define BESS_RAW_TCP_BUFFER_BYTES 64u

enum bess_raw_tcp_fb {
    BESS_RAW_CONNECT, BESS_RAW_SEND, BESS_RAW_RECEIVE, BESS_RAW_CLOSE,
    BESS_RAW_FB_COUNT
};
enum bess_raw_tcp_word {
    BESS_RAW_EN, BESS_RAW_DONE, BESS_RAW_BUSY, BESS_RAW_ERROR, BESS_RAW_ERROR_ID,
    BESS_RAW_LENGTH, BESS_RAW_TRANSFERRED,
    BESS_RAW_REMOTE_IP_LO, BESS_RAW_REMOTE_IP_HI,
    BESS_RAW_REMOTE_PORT_LO, BESS_RAW_REMOTE_PORT_HI,
    BESS_RAW_WORD_COUNT
};
enum bess_raw_tcp_phase {
    BESS_RAW_IDLE, BESS_RAW_RESET, BESS_RAW_START, BESS_RAW_POLL, BESS_RAW_COMPLETE
};
enum bess_raw_tcp_error {
    BESS_RAW_OK, BESS_RAW_BAD_ARGUMENT, BESS_RAW_BINDING_ERROR,
    BESS_RAW_FB_ERROR, BESS_RAW_BAD_STATUS, BESS_RAW_BAD_LENGTH,
    BESS_RAW_BUFFER_CHANGED, BESS_RAW_TIMEOUT, BESS_RAW_CLOCK_ERROR,
    BESS_RAW_EOF, BESS_RAW_CLOSE_FAILED
};

/* All callbacks are bounded/nonblocking, return exactly1 on local success,
 * anything else on failure/unknown. invoke's normalized local success is NOT
 * TCP completion and is NOT the unexamined raw wrapper return convention.
 * word_read canonicalizes BOOL slots to0/1. DWORD inputs use numeric low/high
 * words. SEND/RECEIVE buffer callbacks map separate stable64-byte buffers.
 * invoke may call only the four fixed IDs supplied at initialization, with
 * r0=&ID according to separately validated metadata. It must never reconnect,
 * replay, invoke another FB or run a background network operation itself.
 * The opaque shared40-byte socket object is owned by the bound FBs; this HAL
 * never changes its internal fields or fabricates memory-pointer descriptors.
 */
struct bess_raw_tcp_io {
    int (*word_read)(void *, enum bess_raw_tcp_fb, enum bess_raw_tcp_word, uint16_t *);
    int (*word_write)(void *, enum bess_raw_tcp_fb, enum bess_raw_tcp_word, uint16_t);
    int (*buffer_read)(void *, enum bess_raw_tcp_fb, uint8_t *, size_t);
    int (*buffer_write)(void *, enum bess_raw_tcp_fb, const uint8_t *, size_t);
    int (*invoke)(void *, uint32_t call_id);
    void *context;
};

struct bess_raw_tcp {
    struct bess_raw_tcp_io io;
    uint32_t call_ids[BESS_RAW_FB_COUNT];
    uint32_t operation_timeout_ms;
    uint64_t last_tick_ms, operation_started_ms, invoke_count;
    enum bess_raw_tcp_fb operation;
    enum bess_raw_tcp_phase phase;
    enum bess_raw_tcp_error error;
    uint16_t fb_error_id;
    size_t requested, completed;
    uint8_t tx[BESS_RAW_TCP_BUFFER_BYTES], rx[BESS_RAW_TCP_BUFFER_BYTES];
    uint8_t initialized, connected, closing, closed, close_failed, operation_timed;
    uint8_t high_invoked, reopen_blocked;
    /* Unconditional scope flags: this source alone never verifies binding. */
    uint8_t physical_binding_verified, deployed;
};

/* Initialize a single-owner context with fresh/quiescent FB instances.
 * call_ids[CONNECT,SEND,RECEIVE,CLOSE] must be nonzero/distinct and remain fixed.
 * timeout is a positive whole-operation millisecond bound including reset.
 * Returns1 success/0 invalid, no callback or device side effects. Reinitializing
 * active FBs is NOT a cancellation or a persisted-unknown resolution procedure.
 */
int bess_raw_tcp_init(struct bess_raw_tcp *, const struct bess_raw_tcp_io *,
                      const uint32_t call_ids[BESS_RAW_FB_COUNT],
                      uint32_t operation_timeout_ms, uint64_t now_ms);
/* Return engine callbacks; they only queue/poll and perform NO FB invocation.
 * Open accepts only logicalNET2/192.168.5.13:502, without proving port routing.
 * send/recv return positive byte counts only after Done with validated status.
 * Pending SEND retains its original bytes; differing subsequent bytes fail.
 * close discards pending success, stops ALL subsequent SEND invocations and
 * queues CLOSE. It is socket disposal, never a zero business command.
 */
struct bess_mb_hal bess_raw_tcp_callbacks(void);
/* Sole invocation scheduler: call once per PLC task after bess_mb_tick and
 * control submission. At most one invoke per call; all lengths are1..64.
 * Every new independent FB operation gets an EN0 invocation before EN1.
 * Busy SEND continues at highEN with the same buffer. EN0 is not cancellation.
 * Error/timeout only queue CLOSE; no operation is replayed or reconnected.
 * An interrupted active FB latches reopen_blocked: its old instance must never
 * be reset against a fresh socket. Fresh metadata/state plus persisted outer
 * unknown policy requires a separate reviewed integration lifecycle.
 * Engine whole-write UNKNOWN/PARTIAL locks remain the outer policy authority.
 */
void bess_raw_tcp_tick(struct bess_raw_tcp *, uint64_t now_ms);
#endif
