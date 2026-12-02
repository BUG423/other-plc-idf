/* Native Easy521 BESS mailbox D-word adapter: experimental fixed binding.
 *
 * Interface: read19 uint16 words from D100..D118, write12 to D200..D211.
 * These are NEW experiment addresses, not a claim about a deployed mailbox.
 * Values are native uint16 register numbers. Within each DINT/REAL32 pair the
 * first word is the high16 bits, matching big-endian Modbus register encoding;
 * do not byteswap a uint16 merely because the ARM CPU is little-endian.
 *
 * Evidence: TEST/BENCH STTemp/MAIN.o directly use Dxxx variable symbols with
 * LDRSH/STRH, not READ_BITS helpers. Their final Temp/stuserprog.o leave Dxxx
 * global UND with type8 and bit-address st_value=0x00400000+16*D for all 42/43
 * observed symbols (D500..D628 subset). New D100/200 bindings use that explicit
 * inference; physical loader/page8 and Modbus-D aliasing require target proof.
 * tools/bess_native_mailbox.py records source hashes and exact observed values.
 * See report40 for the reference loader and why external alignment is unknown.
 *
 * Every external word has alignment1 and volatile byte-transfer compilation
 * (-mno-unaligned-access). Encoded st_values are ONLY loader metadata; they are
 * never cast to a pointer. Each external D symbol must be bound independently.
 * Input bookends are reread around the snapshot; output begin is stored first
 * and end last. Actual concurrent Ethernet-server access is still unverified.
 * No network, USB, CPU RUN/STOP, timing or control-policy implementation here.
 */
#include <stdint.h>
#include <stddef.h>
#include <float.h>
_Static_assert(sizeof(uint16_t)==2 && sizeof(uint32_t)==4, "fixed word widths required");
_Static_assert(sizeof(float)==4 && FLT_RADIX==2 && FLT_MANT_DIG==24,
               "REAL32 requires binary32 float");
typedef uint16_t bess_unaligned_word __attribute__((aligned(1)));
extern volatile bess_unaligned_word D100;
extern volatile bess_unaligned_word D101;
extern volatile bess_unaligned_word D102;
extern volatile bess_unaligned_word D103;
extern volatile bess_unaligned_word D104;
extern volatile bess_unaligned_word D105;
extern volatile bess_unaligned_word D106;
extern volatile bess_unaligned_word D107;
extern volatile bess_unaligned_word D108;
extern volatile bess_unaligned_word D109;
extern volatile bess_unaligned_word D110;
extern volatile bess_unaligned_word D111;
extern volatile bess_unaligned_word D112;
extern volatile bess_unaligned_word D113;
extern volatile bess_unaligned_word D114;
extern volatile bess_unaligned_word D115;
extern volatile bess_unaligned_word D116;
extern volatile bess_unaligned_word D117;
extern volatile bess_unaligned_word D118;
extern volatile bess_unaligned_word D200;
extern volatile bess_unaligned_word D201;
extern volatile bess_unaligned_word D202;
extern volatile bess_unaligned_word D203;
extern volatile bess_unaligned_word D204;
extern volatile bess_unaligned_word D205;
extern volatile bess_unaligned_word D206;
extern volatile bess_unaligned_word D207;
extern volatile bess_unaligned_word D208;
extern volatile bess_unaligned_word D209;
extern volatile bess_unaligned_word D210;
extern volatile bess_unaligned_word D211;

/* Decode two high-word-first register NUMBERS; no memory or I/O side effect. */
static uint32_t bess_mailbox_u32(const uint16_t words[2]) {
    return ((uint32_t)words[0] << 16) | words[1];
}
/* Decode a binary32 register pair in pu. IEEE finite/range checks are the
 * controller's responsibility for inputs and enforced below for outputs. */
static float bess_mailbox_real32(const uint16_t words[2]) {
    union { uint32_t bits; float value; } decoded;
    decoded.bits=bess_mailbox_u32(words);
    return decoded.value;
}
/* Read a candidate 19-word input snapshot. out must point to 19 local words.
 * Return1 if positive DINT bookends agree before/after data reads, else0.
 * On0 sequence bookends are cleared so the PLC rejects this staging snapshot;
 * held measurements/timeouts are owned by the PLC mailbox FB, not this shim.
 * Read cannot distinguish a bus/device-memory fault; it has no status helper.
 */
int bess_mailbox_read(uint16_t out[19]) {
    out[0]=D100;
    out[1]=D101;
    out[2]=D102;
    out[3]=D103;
    out[4]=D104;
    out[5]=D105;
    out[6]=D106;
    out[7]=D107;
    out[8]=D108;
    out[9]=D109;
    out[10]=D110;
    out[11]=D111;
    out[12]=D112;
    out[13]=D113;
    out[14]=D114;
    out[15]=D115;
    out[16]=D116;
    out[17]=D117;
    out[18]=D118;

    const uint16_t begin_hi=D100, begin_lo=D101;
    const uint16_t end_hi=D117, end_lo=D118;
    const uint32_t sequence=bess_mailbox_u32(out);
    if (sequence==0 || sequence>INT32_MAX || sequence!=bess_mailbox_u32(out+17)
        || out[0]!=begin_hi || out[1]!=begin_lo
        || out[17]!=end_hi || out[18]!=end_lo || out[2]>7) {
        out[0]=0; out[1]=0; out[17]=0; out[18]=0;
        return 0;
    }
    return 1;
}
/* Publish a 12-word output image, begin first/end last. in points to local
 * immutable words for this call. Return1 after stores,0 before ANY store if
 * guards/flags/mode/nonfinite/limits fail. Return1 proves local stores only,
 * not a network delivery, completed PLC scan, force ownership or persistence.
 * P/Q are pu. Mode0..3. Output flags ready1/valid2. Zero-sequence consumed ID
 * is permitted at startup while no input has yet been accepted.
 */
int bess_mailbox_write(const uint16_t in[12]) {
    const uint32_t publish=bess_mailbox_u32(in);
    const uint32_t pbits=bess_mailbox_u32(in+5), qbits=bess_mailbox_u32(in+7);
    const float pcmd=bess_mailbox_real32(in+5), qcmd=bess_mailbox_real32(in+7);
    if (publish==0 || publish>INT32_MAX || publish!=bess_mailbox_u32(in+10)
        || bess_mailbox_u32(in+2)>INT32_MAX || in[4]>3 || in[9]>3
        || (pbits & UINT32_C(0x7f800000))==UINT32_C(0x7f800000)
        || (qbits & UINT32_C(0x7f800000))==UINT32_C(0x7f800000)
        || !(pcmd>=-0.8000001f && pcmd<=0.8000001f && qcmd>=0.0f && qcmd<=0.4000001f))
        return 0;
    D200=in[0];
    D201=in[1];
    D202=in[2];
    D203=in[3];
    D204=in[4];
    D205=in[5];
    D206=in[6];
    D207=in[7];
    D208=in[8];
    D209=in[9];
    D210=in[10];
    D211=in[11];
    return 1;
}
