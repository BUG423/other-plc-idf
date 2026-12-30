#ifndef BESS_NATIVE_JOINT_BENCH_PROVISION_H
#define BESS_NATIVE_JOINT_BENCH_PROVISION_H
/* This profile is bench-only. Its build/deploy wrappers require explicit
 * --bench-initial-zero-provisioned and root's independent server readback
 * of command28..35=0 while the old PLC application is stopped. This is the
 * known server-held initial setpoint, NOT evidence of a PLC write ACK.
 * Do not use this header as a general field/cold-start initialization policy.
 */
#define PLCIDF_JOINT_INITIAL_ZERO_PROVISIONED 1
#endif
