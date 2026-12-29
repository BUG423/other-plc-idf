"""Pinned MatIEC -> C -> real local scan runtime (Linux and macOS).

Both profiles use one MAIN/Config0/Res0/scan/instance0: legacy counter-v1 and
explicit typed scalar signals-v1. Real-time local scans and deterministic input
replay execute generated code. No physical I/O or industrial timing is claimed.
No Windows or PLC interfaces are imported or called.

New builds serialize MAIN locals, composite leaves and supported block pins at
scan end. Optional trace hooks capture assignments and block calls in MAIN
and instantiated user blocks in execution order. No device actions are added.

Host support: the same profile id ("open-linux") runs natively on Linux and on
macOS. The executable is a native local program in both cases: ELF on Linux and
Mach-O on macOS. Platform differences are confined to process observation
(`/proc` versus libproc), executable identity (`/proc/<pid>/exe` versus
`proc_pidpath`), exec-from-opened-inode (`/proc/self/fd/N` is unavailable on
macOS), signal delivery verification (pidfd is Linux-only) and the C runner's
absolute sleep (macOS has no `clock_nanosleep`). Every build, release and run
record carries the observed host platform, so a bundle built on one OS is not
accepted on the other.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import signal
import subprocess
import tempfile
import time
import uuid

from plc_idf.backends.watch import plan_watch, validate_watch
from plc_idf.backends.watch_layout import layout
from plc_idf.backends.dynamic_trace import HEADER as INDEXED_HEADER
from plc_idf.backends.scan_trace import TRACE_HEADER, instrument, render_trace, sites_for, validate_trace
from plc_idf.open_contract import validate_signals, validate_value, INTEGER_RANGES, structural_st_text

MATIEC_COMMIT = "3a41303bcb4e50403417bc39c63f88981d7d961e"
PROFILE = "open-linux-counter-v1"
SIGNALS_PROFILE = "open-linux-signals-v1"
BUILD_SCHEMA = "plcidf.open-linux.build.v1"
RELEASE_SCHEMA = "plcidf.open-linux.release.v1"
RUN_SCHEMA = "plcidf.open-linux.run.v1"
BUILD_SNAPSHOT = re.compile(r"build-[a-z0-9_]{8}\Z")
SUPPORTED_PLATFORMS = ("Linux", "Darwin")
MACHO_MAGICS = (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
                b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca")


class OpenLinuxError(ValueError):
    """Invalid, incompatible, changed, or unverifiable local runtime input."""


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _guard_inline_calls(path):
    """Keep MatIEC's executable call adapters out of the init-only C unit.

    In the pinned stage4/generate_c/generate_c_inlinefcall.cc, a function
    with writable arguments gets a static inline adapter in POUS.c. The
    matching declaration and implementation in generate_c.cc have the
    __POUS_INIT_ONLY__ guard but that adapter lacks it. Config0.c defines
    this macro and therefore sees an undeclared callee on C11 compilers.
    Apply the same guard to these exact adapters only, after trace generation
    has checked the unmodified compiler output. Res0.c retains every call.
    The local build snapshot records the resulting bytes and adapter count.
    """
    source = path.read_text()
    pattern = re.compile(
        r"^static inline (?P<type>[A-Z_][A-Z0-9_]*) __[A-Z_][A-Z0-9_]*[0-9]\("
        r"[^{};#]*_data__ \*data__\)\n\{\n  (?P=type) __res;\n"
        r"[^{}#]*?^  return __res;\n\}$", re.MULTILINE)
    guarded, count = pattern.subn(r"#ifndef __POUS_INIT_ONLY__\n\g<0>\n#endif", source)
    if count:
        path.write_text(guarded)
    return count


def _write_json(path, record):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".plcidf-")
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(record, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        if Path(temp).exists():
            Path(temp).unlink()


def _json_loads(raw):
    def reject_constant(token):
        raise ValueError("non-finite JSON token: " + token)

    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate JSON field in runtime data")
        return fields

    return json.loads(raw, parse_constant=reject_constant, object_pairs_hook=unique_fields)


def _read_json(path):
    try:
        value = _json_loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise OpenLinuxError(f"cannot read manifest {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise OpenLinuxError("manifest must be a JSON object")
    return value


def _build_snapshot(entry):
    """Recognize one direct build output created by ``OpenLinuxBackend.build``.

    Snapshots are ``mkdtemp`` directories named ``build-<8 characters>``. A
    completed build has ``build.json`` with the open-linux build schema; a
    failed build still has the copied ``source.st`` and ``generated/`` because
    both are written before the compiler runs. Other entries, including
    symlinks, are not snapshots and must be preserved.
    """
    if BUILD_SNAPSHOT.fullmatch(entry.name) is None or entry.is_symlink() or not entry.is_dir():
        return False
    manifest_path = entry / "build.json"
    if not manifest_path.is_symlink():
        try:
            manifest = _read_json(manifest_path)
        except OpenLinuxError:
            manifest = None
        if isinstance(manifest, dict) and manifest.get("schema") == BUILD_SCHEMA:
            return True
    source = entry / "source.st"
    generated = entry / "generated"
    return (not source.is_symlink() and source.is_file()
            and not generated.is_symlink() and generated.is_dir())


def _inside(root, relative):
    if not isinstance(relative, str) or not relative:
        raise OpenLinuxError("bundle path must be nonempty and relative")
    raw = PurePosixPath(relative)
    if raw.is_absolute() or ".." in raw.parts or "\\" in relative:
        raise OpenLinuxError("bundle path must stay inside the bundle")
    root = Path(root).resolve()
    path = root.joinpath(*raw.parts)
    cursor = root
    for part in raw.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise OpenLinuxError("symlink bundle members are refused")
    if not path.resolve().is_relative_to(root):
        raise OpenLinuxError("bundle member escapes its root")
    return path


def _profile(source, cycle_ms, signals=None):
    if type(cycle_ms) is not int or not 1 <= cycle_ms <= 1000:
        raise OpenLinuxError("cycle_ms must be an integer in 1..1000")
    if not source or "\0" in source:
        raise OpenLinuxError("source must be nonempty UTF-8 ST without NUL")
    clean = structural_st_text(source)
    # This profile deliberately has a single, fully hashed source. Do not permit
    # generated C pragmas, includes, or externally linked POUs to hide inputs.
    if any(char in clean for char in "{}") or re.search(r"(?m)^\s*#|#\s*(?:include|pragma)|\b(?:VAR_EXTERNAL|EXTERNAL)\b", clean, re.I):
        raise OpenLinuxError("external source references and inline C/pragmas are unsupported")
    patterns = [r"\bPROGRAM\s+MAIN\b", r"\bCONFIGURATION\s+Config0\b",
                r"\bRESOURCE\s+Res0\s+ON\s+PLC\b",
                r"\bPROGRAM\s+instance0\s+WITH\s+scan\s*:\s*MAIN\s*;"]
    if signals is None:
        patterns.extend([r"\bCOUNTER\s*:\s*DINT\b", r"\bHEARTBEAT\s*:\s*BOOL\b"])
    else:
        validate_signals(signals)
    if not all(re.search(pattern, clean, re.I) for pattern in patterns):
        raise OpenLinuxError("profile requires MAIN with COUNTER:DINT/HEARTBEAT:BOOL and Config0/Res0/scan/instance0")
    if len(re.findall(r"\bCONFIGURATION\b", clean, re.I)) != 1 or len(re.findall(r"\bRESOURCE\b", clean, re.I)) != 1:
        raise OpenLinuxError("profile supports one configuration and one resource")
    tasks = re.findall(r"\bTASK\s+(\w+)\s*\((.*?)\)\s*;", clean, re.I | re.S)
    if len(tasks) != 1 or tasks[0][0].lower() != "scan":
        raise OpenLinuxError("profile supports one periodic task named scan")
    match = re.fullmatch(r"\s*INTERVAL\s*:=\s*T#(\d+)ms\s*,\s*PRIORITY\s*:=\s*0\s*", tasks[0][1], re.I)
    if not match or int(match[1]) != cycle_ms:
        raise OpenLinuxError("ST scan interval must match cycle_ms exactly (T#Nms, priority 0)")
    if len(re.findall(r"\bPROGRAM\b", clean, re.I)) != 2:
        raise OpenLinuxError("profile supports one PROGRAM declaration and one instance")


# No ST application behavior is emulated here. config_init__/config_run__ and
# MAIN's fields come from MatIEC-generated C; this runner only schedules scans,
# supplies IEC time, and serializes the resulting fields.
RUNNER_C = r'''
#define _POSIX_C_SOURCE 200809L
#ifdef __APPLE__
/* Stay in the POSIX namespace. Darwin's extra math macros (e.g. HUGE)
 * can otherwise rewrite valid upper-case fields in MatIEC's POUS.h. */
#include <mach/mach_time.h>
#endif
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <signal.h>
#include <string.h>
#include <time.h>
#include <errno.h>
#include <math.h>
#include <float.h>
#include <pthread.h>
#include <unistd.h>
#include "iec_std_lib.h"
#include "accessor.h"
#include "POUS.h"
extern MAIN_data__ RES0__INSTANCE0;
extern unsigned long long common_ticktime__;
void config_init__(void);
void config_run__(unsigned long tick);
TIME __CURRENT_TIME;
BOOL __DEBUG = 0;
/* The pinned MatIEC lib/C/iec_std_lib.h declares these double-precision
 * host functions. MatIEC narrows REAL results and uses fmod even during
 * REAL-to-integer conversions. Keep all shims in the hashed runner source.
 * They bind the local math library only, with no device ABI assumptions. */
double iec_lib_acos(double value) { return acos(value); }
double iec_lib_asin(double value) { return asin(value); }
double iec_lib_atan(double value) { return atan(value); }
double iec_lib_cos(double value) { return cos(value); }
double iec_lib_exp(double value) { return exp(value); }
double iec_lib_fmod(double x, double y) { return fmod(x, y); }
double iec_lib_log(double value) { return log(value); }
double iec_lib_log10(double value) { return log10(value); }
double iec_lib_pow(double base, double power) { return pow(base, power); }
double iec_lib_sin(double value) { return sin(value); }
double iec_lib_sqrt(double value) { return sqrt(value); }
double iec_lib_tan(double value) { return tan(value); }
static volatile sig_atomic_t stopping = 0;
static const char *build_identity = NULL;
@INPUT_DECLARATIONS@
static void request_stop(int sig) { (void)sig; stopping = 1; }
static uint64_t monotonic_ns(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + ts.tv_nsec;
}
static struct timespec as_timespec(uint64_t ns) {
    struct timespec ts = { (time_t)(ns / 1000000000ULL), (long)(ns % 1000000000ULL) };
    return ts;
}
/* Absolute wait on the monotonic clock. macOS has no clock_nanosleep, so the
 * remaining interval is recomputed after every EINTR; an arriving signal can
 * only shorten the wait, never push the deadline past its target. Returns 0 on
 * success and -1 on an unexpected nanosleep error. */
static int sleep_until(uint64_t target) {
    for (;;) {
        const uint64_t now = monotonic_ns();
        if (now >= target) return 0;
        struct timespec nap = as_timespec(target - now);
        if (nanosleep(&nap, NULL) == 0) return 0;
        if (errno != EINTR) return -1;
        if (stopping) return 0;
    }
}
#ifdef __APPLE__
/* Darwin's mach/mach_time.h expresses deadlines in hardware ticks, whose
 * nanosecond ratio varies by host. Convert only the remaining scan interval
 * (at most one second) and round up. CLOCK_MONOTONIC remains the clock for
 * measured IEC time, observed lateness and the independent process deadline.
 * Never synthesize missed cycles to compensate for delayed scheduling. */
static mach_timebase_info_data_t tick_ratio;
static int wait_for_scan(uint64_t target) {
    while (!stopping) {
        uint64_t base = mach_absolute_time();
        uint64_t now = monotonic_ns();
        if (now >= target) break;
        uint64_t ticks = ((target - now) * tick_ratio.denom + tick_ratio.numer - 1) / tick_ratio.numer;
        kern_return_t status = mach_wait_until(base + ticks);
        if (status != KERN_SUCCESS && status != KERN_ABORTED) return -1;
    }
    return 0;
}
#else
#define wait_for_scan sleep_until
#endif
static uint64_t watchdog_deadline_ns = 0;
/* Whole-process deadline. SIGKILL bounds ST that never returns from a scan, so
 * it must come from outside the running scan: a detached thread delivers it.
 * Linux used timer_create(SIGEV_SIGNAL); a thread is the portable equivalent,
 * because macOS has no POSIX timer that raises a signal. */
static void *deadline_watchdog(void *unused) {
    (void)unused;
    while (sleep_until(watchdog_deadline_ns) == 0 && monotonic_ns() < watchdog_deadline_ns) {}
    kill(getpid(), SIGKILL);
    return NULL;
}
static int arm_deadline(uint64_t after_ns) {
    pthread_attr_t attr;
    pthread_t thread;
    watchdog_deadline_ns = monotonic_ns() + after_ns;
    if (pthread_attr_init(&attr)) return -1;
    if (pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED)) {
        pthread_attr_destroy(&attr); return -1;
    }
    const int started = pthread_create(&thread, &attr, deadline_watchdog, NULL);
    pthread_attr_destroy(&attr);
    return started ? -1 : 0;
}
static int print_real(double value) {
    if (!isfinite(value)) { printf("null"); return 0; }
    printf("%.17g", value); return 1;
}
@TRACE_CODE@
static void input_init(void) {
@INPUT_INITIALIZATION@
}
static void input_apply(void) {
@INPUT_ASSIGNMENTS@
}
static int read_inputs(char *line) {
    char *save = NULL;
    char *token = strtok_r(line, " \t\r\n", &save);
@INPUT_PARSING@
    return token == NULL;
}
static void emit(const char *run_id, const char *binary_hash, const char *state,
                 unsigned long scans, uint64_t elapsed, uint64_t max_late) {
    printf("{\"schema_version\":2,\"run_id\":\"%s\",\"program_hash\":\"@PROGRAM_HASH@\","
           "\"source_sha256\":\"@SOURCE_HASH@\",\"binary_sha256\":\"%s\","
           "\"build_hash\":\"%s\",\"profile\":\"@PROFILE@\","
           "\"runtime\":\"matiec-local-scan-v2\",\"state\":\"%s\",\"scan_count\":%lu,"
           "\"elapsed_ns\":%llu,\"cycle_ns\":%llu,\"max_observed_lateness_ns\":%llu,",
           run_id, binary_hash, build_identity, state, scans,
           (unsigned long long)elapsed, common_ticktime__, (unsigned long long)max_late);
@LEGACY_FIELDS@
    int valid = 1;
    printf("\"values\":{");
@EMIT_VALUES@
    printf("},\"values_valid\":%s,", valid ? "true" : "false");
@EMIT_TRACE@
@EMIT_WATCH@
    printf("}}\n");
    fflush(stdout);
}
int main(int argc, char **argv) {
    const int replay = argc == 7 && strcmp(argv[3], "--replay") == 0;
    if ((!replay && argc != 6) || strlen(argv[1]) != 32 || strlen(argv[2]) != 64) return 2;
    double duration = strtod(argv[replay ? 5 : 3], NULL);
    double sample_ms = replay ? 1 : strtod(argv[4], NULL);
    build_identity = argv[replay ? 6 : 5];
    if (strlen(build_identity) != 64 || !(duration > 0 && duration <= (replay ? 30 : 3600)
                                         && sample_ms >= 1 && sample_ms <= 10000)) return 2;
    unsigned long frame_count = replay ? strtoul(argv[4], NULL, 10) : 0;
    if (replay && (frame_count == 0 || frame_count > 10000)) return 2;
    // The kernel deadline also bounds ST that never returns from a scan.
    if (arm_deadline((uint64_t)((duration + 1.0) * 1000000000.0))) return 5;
    signal(SIGTERM, request_stop); signal(SIGINT, request_stop);
    setvbuf(stdout, NULL, _IOLBF, 0);
    config_init__(); input_init();
    if (!common_ticktime__) return 3;
    if (replay) {
        char frame[8192];
        for (unsigned long tick = 0; tick < frame_count; ++tick) {
            if (!fgets(frame, sizeof(frame), stdin) || !strchr(frame, '\n') || !read_inputs(frame)) return 6;
            uint64_t iec_ns = (uint64_t)tick * common_ticktime__;
            __CURRENT_TIME.tv_sec = (long)(iec_ns / 1000000000ULL);
            __CURRENT_TIME.tv_nsec = (long)(iec_ns % 1000000000ULL);
            @TRACE_RESET@
            input_apply(); config_run__(tick);
            emit(argv[1], argv[2], tick + 1 == frame_count ? "completed" : "replaying", tick + 1, iec_ns, 0);
        }
        return 0;
    }
#ifdef __APPLE__
    if (mach_timebase_info(&tick_ratio) != KERN_SUCCESS || !tick_ratio.numer || !tick_ratio.denom) return 4;
#endif
    const uint64_t start = monotonic_ns();
    const uint64_t duration_ns = (uint64_t)(duration * 1000000000.0);
    const uint64_t sample_ns = (uint64_t)(sample_ms * 1000000.0);
    uint64_t next = start, next_sample = start, max_late = 0;
    unsigned long scans = 0;
    while (!stopping && monotonic_ns() - start < duration_ns) {
        if (wait_for_scan(next)) return 4;
        if (stopping) break;
        const uint64_t now = monotonic_ns();
        if (now - start >= duration_ns) break;
        if (now > next && now - next > max_late) max_late = now - next;
        __CURRENT_TIME.tv_sec = (long)((now - start) / 1000000000ULL);
        __CURRENT_TIME.tv_nsec = (long)((now - start) % 1000000000ULL);
        @TRACE_RESET@
        input_apply(); config_run__(scans);
        ++scans;
        if (now >= next_sample) {
            emit(argv[1], argv[2], "running", scans, now - start, max_late);
            next_sample = now + sample_ns;
        }
        next += common_ticktime__;
        if (next < now) next = now + common_ticktime__;
    }
    emit(argv[1], argv[2], stopping ? "stopped" : "completed", scans,
         monotonic_ns() - start, max_late);
    return 0;
}
'''


def _runtime_metadata(manifest):
    if "runtime" not in manifest:
        if manifest.get("profile") == SIGNALS_PROFILE:
            raise OpenLinuxError("typed signals require runtime sample schema 2")
        return {"sample_schema": 1, "replay": False}
    runtime = manifest["runtime"]
    if (not isinstance(runtime, dict) or type(runtime.get("sample_schema")) is not int
            or runtime["sample_schema"] != 2 or runtime.get("replay") is not True
            or runtime.get("input_protocol") != "plcidf.scalar-frames.v1"):
        raise OpenLinuxError("unsupported or malformed runtime metadata")
    return runtime


def _signals_for(profile, signals=None):
    if profile == PROFILE:
        return {"inputs": {}, "outputs": {"COUNTER": "DINT", "HEARTBEAT": "BOOL"}}
    return validate_signals(signals)


def _main_members(header):
    """Read direct scalar and block members of MatIEC's MAIN structure only."""
    marker = re.search(r"__DECLARE_PROGRAM_TYPE\s*\(\s*MAIN\s*,", header)
    if not marker:
        raise OpenLinuxError("generated C has no direct MAIN program structure")
    depth, cursor = 1, marker.end()
    begin = cursor
    while cursor < len(header) and depth:
        depth += (header[cursor] == "(") - (header[cursor] == ")")
        cursor += 1
    if depth:
        raise OpenLinuxError("generated MAIN structure is incomplete")
    # accessor.h stores VAR data in .value, FB instances directly as structs.
    return [(category, kind.upper(), name.upper()) for category, kind, name in re.findall(
        r"__DECLARE_(VAR|FB)\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)", header[begin:cursor - 1], re.ASCII)]


def _check_fields(header, profile, signals):
    members = _main_members(header)
    fields = {name: kind for category, kind, name in members if category == "VAR"}
    contract = _signals_for(profile, signals)
    for direction in ("inputs", "outputs"):
        for name, kind in contract[direction].items():
            if fields.get(name.upper()) != kind:
                raise OpenLinuxError(f"signal {name}:{kind} must name a direct MAIN field with the same type")
    return plan_watch(members, contract)


def _emit_fields(fields, *, watch=False, addresses=None):
    """Generate read-only C for names from the I/O contract or MAIN metadata."""
    emission = []
    for index, (name, kind) in enumerate(fields.items()):
        member = addresses[name] if addresses is not None else "RES0__INSTANCE0." + name.upper() + ".value"
        prefix = ("," if index else "") + json.dumps(name) + ":"
        emission.append(f"    printf({json.dumps(prefix)});")
        if kind == "BOOL":
            emission.append(f'    printf("%s", {member} ? "true" : "false");')
        elif kind in ("REAL", "LREAL"):
            # A non-finite local is displayed as unknown. Only the I/O contract
            # participates in values_valid and therefore in scenario assertions.
            check = "" if watch else "valid &= "
            emission.append(f"    {check}print_real((double){member});")
        elif kind == "TIME":
            # Pinned MatIEC iec_types.h defines IEC_TIME as seconds/nanoseconds.
            emission.append(f'    print_real((double){member}.tv_sec * 1000.0 + {member}.tv_nsec / 1e6);')
        elif kind in ("UINT", "UDINT", "USINT", "BYTE", "WORD", "DWORD"):
            emission.append(f'    printf("%lu", (unsigned long){member});')
        else:
            emission.append(f'    printf("%ld", (long){member});')
    return "\n".join(emission)


def _observation(header, source, contract, trace, *, dynamic=True):
    """Resolve paths strictly from MatIEC metadata for build and verification."""
    inventory = {} if trace and dynamic else None
    watch, addresses, instances = layout(header, source, contract, trace=trace, inventory=inventory)
    offsets = []
    if trace:
        types = dict(watch["watch_types"])
        for fields in contract.values():
            for name, kind in fields.items():
                types[name.upper()] = kind
                addresses[name.upper()] = "RES0__INSTANCE0." + name.upper() + ".value"
        leaves = None
        if inventory is not None:
            watch["trace_layout"] = 2
            leaves = {key: field[0] for key, field in inventory.items()}
            addresses.update({key: field[1] for key, field in inventory.items()})
        watch["trace_sites"], offsets = sites_for(source, types, instances, dynamic=dynamic, leaves=leaves)
    return watch, addresses, offsets


def _render_runner(profile, signals, watch_types, addresses, sites):
    contract = _signals_for(profile, signals)
    declarations, initialization, assignments, parsing = [], [], [], []
    for name, kind in contract["inputs"].items():
        member, image = "RES0__INSTANCE0." + name.upper() + ".value", "image_" + name.upper()
        declarations.append(f"static IEC_{kind} {image};")
        initialization.append(f"    {image} = {member};")
        assignments.append(f"    {member} = {image};")
        parsing.append('    if (!token) return 0;\n    if (strcmp(token, "-") != 0) {')
        if kind == "BOOL":
            parsing.append(f'        if (strcmp(token, "0") && strcmp(token, "1")) return 0;\n        {image} = token[0] == \'1\';')
        elif kind == "REAL":
            parsing.append(f'        char *end = NULL;\n        double value = strtod(token, &end);\n        if (!end || *end || !isfinite(value) || fabs(value) > FLT_MAX) return 0;\n        {image} = (IEC_REAL)value;')
        else:
            minimum, maximum = INTEGER_RANGES[kind]
            parsing.append(f'        char *end = NULL; errno = 0;\n        long long value = strtoll(token, &end, 10);\n        if (errno || !end || *end || value < {minimum}LL || value > {maximum}LL) return 0;\n        {image} = (IEC_{kind})value;')
        parsing.append('    }\n    token = strtok_r(NULL, " \\t\\r\\n", &save);')
    if not contract["inputs"]:
        parsing.append('    if (!token || strcmp(token, "-")) return 0;\n    token = strtok_r(NULL, " \\t\\r\\n", &save);')
    all_values = {**contract["inputs"], **contract["outputs"]}
    watch_prefix = '"watch_types":' + _canonical(watch_types).decode() + ',"watch":{'
    replacements = {
        "@TRACE_CODE@": render_trace(sites, addresses) if sites else "",
        "@TRACE_RESET@": "trace_reset();" if sites else "",
        "@EMIT_TRACE@": "    emit_trace();" if sites else "",
        "@INPUT_DECLARATIONS@": "\n".join(declarations),
        "@INPUT_INITIALIZATION@": "\n".join(initialization),
        "@INPUT_ASSIGNMENTS@": "\n".join(assignments),
        "@INPUT_PARSING@": "\n".join(parsing), "@EMIT_VALUES@": _emit_fields(all_values),
        "@EMIT_WATCH@": f"    fputs({json.dumps(watch_prefix)}, stdout);\n" + _emit_fields(watch_types, watch=True, addresses=addresses),
        "@PROFILE@": profile,
        "@LEGACY_FIELDS@": ('    printf("\\\"counter\\\":%d,\\\"heartbeat\\\":%s,", (int)RES0__INSTANCE0.COUNTER.value, RES0__INSTANCE0.HEARTBEAT.value ? "true" : "false");' if profile == PROFILE else ""),
    }
    runner = RUNNER_C
    for old, new in replacements.items():
        runner = runner.replace(old, new)
    return runner


def _validate_sample(sample, record, *, scan_count=None):
    if not isinstance(sample, dict):
        raise OpenLinuxError("runtime sample must be an object")
    identity_keys = ["run_id", "program_hash", "source_sha256", "binary_sha256"]
    if record.get("sample_schema", 1) >= 2:
        identity_keys.append("build_hash")
    if any(sample.get(key) != record[key] for key in identity_keys):
        raise OpenLinuxError("runtime sample identity mismatch")
    if type(sample.get("scan_count")) is not int or sample["scan_count"] < 1:
        raise OpenLinuxError("runtime scan count is invalid")
    if scan_count is not None and sample["scan_count"] != scan_count:
        raise OpenLinuxError("replay samples must contain exactly one consecutive scan per frame")
    if type(sample.get("elapsed_ns")) is not int or sample["elapsed_ns"] < 0 or type(sample.get("cycle_ns")) is not int or sample["cycle_ns"] <= 0:
        raise OpenLinuxError("runtime sample timing fields are invalid")
    if type(sample.get("max_observed_lateness_ns")) is not int or sample["max_observed_lateness_ns"] < 0:
        raise OpenLinuxError("runtime observed lateness is invalid")
    supported_states = ("replaying", "completed") if record.get("schema") == "plcidf.open-linux.replay.v1" else ("running", "stopped", "completed")
    if sample.get("state") not in supported_states:
        raise OpenLinuxError("runtime sample state is unsupported")
    if "cycle_ms" in record and sample["cycle_ns"] != record["cycle_ms"] * 1000000:
        raise OpenLinuxError("runtime cycle differs from its bound task")
    if record.get("sample_schema", 1) >= 2:
        if sample.get("schema_version") != 2 or sample.get("profile") != record.get("profile"):
            raise OpenLinuxError("runtime sample schema/profile mismatch")
        if sample.get("values_valid") is not True:
            raise OpenLinuxError("runtime produced an invalid/non-finite signal value")
        contract = _signals_for(record.get("profile", PROFILE), record.get("signals"))
        values = sample.get("values")
        expected = {**contract["inputs"], **contract["outputs"]}
        if not isinstance(values, dict) or set(values) != set(expected):
            raise OpenLinuxError("runtime values do not match the signal contract")
        for name, kind in expected.items():
            validate_value(values[name], kind)
    validate_watch(sample, record.get("watch_types"))
    validate_trace(sample, record.get("trace_sites"))
    return sample


def _host_os():
    """Observed host platform name recorded in build/release/run identities."""
    return platform.system().lower()


def _darwin():
    from plc_idf.backends import darwin_proc
    return darwin_proc


def _cc():
    """Return the C compiler command used for the local runtime build, or None.

    An explicit CC wins; otherwise gcc, cc and clang are tried in that order.
    On macOS /usr/bin/gcc is Apple clang, and the recorded version string is
    the compiler's own, so the build record never claims GNU GCC on Darwin.
    """
    for name in (os.environ.get("CC"), "gcc", "cc", "clang"):
        if name and shutil.which(name):
            return name
    return None


def _compiler_step(command, stage, root, source_hash, timeout_s=60):
    """Return compiler text or one local failure report, without retrying.

    Preserve partial diagnostics in the build snapshot. A timed-out child
    can leave output files, but they must never acquire a build manifest.
    """
    failure = {"ok": False, "status": "failed", "stage": stage,
               "source_sha256": source_hash, "build_dir": str(root)}
    log = root / f"{stage}.log"
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace",
                                timeout=timeout_s, cwd=root)
    except subprocess.TimeoutExpired as exc:
        # TimeoutExpired can carry bytes even with text=True, including a
        # final partial character. Put the stage and deadline first for CLI.
        error = f"{stage} compiler process timed out after {timeout_s} s"
        partial = "".join(part.decode(errors="replace") if isinstance(part, bytes) else part or ""
                          for part in (exc.stdout, exc.stderr))
        diagnostics = error + "\n" + partial
        failure.update(error=error, timeout_s=timeout_s, error_code="E_TIMEOUT")
    else:
        diagnostics = result.stdout + result.stderr
        if result.returncode:
            failure.update(returncode=result.returncode, error=f"{stage} exited with code {result.returncode}")
        elif stage == "cc-version" and not result.stdout.partition("\n")[0].strip():
            failure.update(error="C compiler did not report its version")
        else:
            log.write_text(diagnostics, encoding="utf-8")
            return (result.stdout if stage == "cc-version" else diagnostics), None
    log.write_text(diagnostics, encoding="utf-8")
    return None, {**failure, "diagnostics": diagnostics}


def _process(pid):
    """Observe process start time, state and argv without sending signals.

    Linux reads /proc/<pid>/{stat,cmdline}; macOS reads libproc and sysctl.
    Both return None when the process cannot be observed.
    """
    if platform.system() == "Darwin":
        return _darwin().observe(pid)
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text()
        fields = raw[raw.rfind(")") + 2:].split()
        argv = Path(f"/proc/{int(pid)}/cmdline").read_bytes().split(b"\0")
        return {"start_ticks": fields[19], "state": fields[0],
                "argv": [item.decode() for item in argv if item]}
    except (OSError, ValueError, IndexError, UnicodeError):
        return None


def _executable_path(pid):
    """Return the observable executable path of a live process, or None."""
    if platform.system() == "Darwin":
        return _darwin().executable_path(pid)
    return f"/proc/{int(pid)}/exe"


def _executable_digest(pid):
    """Hash the executable the live process is running, or raise OSError."""
    path = _executable_path(pid)
    if not path:
        raise OSError(f"executable of process {pid} is not observable")
    return _sha(Path(path))


def _executable_magic_ok(binary):
    """Accept the host's real executable format: ELF on Linux, Mach-O on macOS."""
    header = Path(binary).read_bytes()[:4]
    if platform.system() == "Darwin":
        return header in MACHO_MAGICS
    return header == b"\x7fELF"


def _stage_executable(binary, binary_hash, destination):
    """Place the verified bytes at a private path and re-hash what will run.

    Linux can exec the already-hashed inode through `/proc/self/fd/N`. macOS
    refuses to exec an inherited descriptor (`/dev/fd/3` -> EACCES), so the
    bytes are copied into `destination.parent`, which this function restricts
    to mode 0700, and the copy is created with O_EXCL|O_NOFOLLOW under mode
    0500. Only that private path is executed, and its digest is compared with
    the manifest hash before execve, so a pathname swap between verification
    and execution is refused instead of executed.

    Returns the staged path. Raises OpenLinuxError when the bytes read differ
    from `binary_hash`; no process is started in that case.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(destination.parent, 0o700)
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o500)
    digest = hashlib.sha256()
    try:
        target = os.fdopen(fd, "wb", closefd=True)
    except BaseException:
        os.close(fd)
        destination.unlink(missing_ok=True)
        raise
    try:
        with binary.open("rb") as source, target:
            for chunk in iter(lambda: source.read(1 << 20), b""):
                digest.update(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    if digest.hexdigest() != binary_hash:
        destination.unlink(missing_ok=True)
        raise OpenLinuxError("opened executable differs from manifest")
    return destination


def _prewarm_executable(destination, timeout_s=30):
    """Execute a freshly staged copy once before the sampled window opens.

    A newly written Mach-O is validated by the platform's code-signing service
    on its first exec; the same measurement on Linux shows no such delay. That
    validation happens in the child before `main`, so it competes with sampling
    while looking like a runtime that never started: the run record is already
    written and the process is observable, but no sample can appear yet.
    Measured on macOS 27.2.1 arm64, the first exec of a copy took 140-160 ms
    normally and 1.2-1.9 s while other copies were being validated, which is
    long enough to exhaust the 2 s first-sample window.

    The staged copy is launched with an argument count that the runner rejects
    with exit status 2 before it configures the toolchain, reads inputs or runs
    a scan, so this call cannot produce control output or touch a physical
    device. It only moves first-exec validation out of the timed window and
    confirms the copy starts. Raises OpenLinuxError when the copy does not
    start within `timeout_s` or does not answer with the expected status.
    """
    try:
        done = subprocess.run([str(destination), "0" * 32],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout_s,
                              start_new_session=True)
    except subprocess.TimeoutExpired:
        raise OpenLinuxError(
            f"staged runtime did not start within {timeout_s} s") from None
    if done.returncode != 2:
        raise OpenLinuxError(
            "staged runtime rejected its launch probe unexpectedly: exit status "
            + str(done.returncode))


class OpenLinuxBackend:
    name = "open_linux"

    def __init__(self, toolchain_dir, state_dir):
        self.toolchain_dir = Path(toolchain_dir).expanduser().resolve()
        self.state_dir = Path(state_dir).expanduser().resolve()
        self._children = {}
        if platform.system() not in SUPPORTED_PLATFORMS:
            raise OpenLinuxError(
                "the local scan runtime requires Linux or macOS; observed "
                + platform.system())

    def install(self):
        """Read-only validation of a toolchain created by bootstrap_open_linux.py."""
        root = self.toolchain_dir
        try:
            record = _read_json(root / "toolchain.json")
            if record.get("schema") != "plcidf.open-linux.toolchain.v1" or record.get("matiec_commit") != MATIEC_COMMIT:
                raise OpenLinuxError("unsupported toolchain schema or MatIEC commit")
            compiler = _inside(root, "bin/iec2c")
            if _sha(compiler) != record.get("iec2c_sha256"):
                raise OpenLinuxError("iec2c hash mismatch")
            libraries = record.get("library_sha256")
            if not isinstance(libraries, dict) or not libraries:
                raise OpenLinuxError("toolchain library hashes are missing")
            for path, digest in libraries.items():
                if not isinstance(path, str) or not path.startswith("lib/") or not isinstance(digest, str) or _sha(_inside(root, path)) != digest:
                    raise OpenLinuxError("toolchain library hash mismatch: " + path)
            if not _cc():
                raise OpenLinuxError("no C compiler is available (tried gcc, cc, clang)")
        except (OpenLinuxError, OSError) as exc:
            return {"ok": False, "status": "unavailable", "error": str(exc),
                    "toolchain_dir": str(root)}
        return {"ok": True, "status": "verified", "toolchain_dir": str(root),
                "matiec_commit": MATIEC_COMMIT, "iec2c_sha256": record["iec2c_sha256"],
                "toolchain_hash": _digest(record), "licenses": record.get("licenses", {})}

    def build(self, source, build_dir, cycle_ms=20, signals=None, *, trace=False):
        """Compile one ST path to a new local bundle under build_dir.

        cycle_ms must match the task period. signals selects the scalar I/O
        contract. trace=True instruments supported statements in MAIN and
        instantiated user blocks. The ST and C compilers each have 60 s,
        the C version probe 10 s. Failures return the stage and diagnostics.
        Only success returns a manifest path. Invalid metadata or unsafe trace
        mapping raises ValueError. No release is installed or run here.
        """
        if type(trace) is not bool:
            raise OpenLinuxError("trace must be boolean")
        installed = self.install()
        if not installed["ok"]:
            raise OpenLinuxError(installed["error"])
        normalized_signals = validate_signals(signals) if signals is not None else None
        profile = SIGNALS_PROFILE if normalized_signals is not None else PROFILE
        text = Path(source).read_text(encoding="utf-8-sig")
        _profile(text, cycle_ms, normalized_signals)
        parent = Path(build_dir).expanduser().resolve()
        parent.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="build-", dir=parent))
        source_path = root / "source.st"
        source_path.write_text(text, encoding="utf-8")
        source_hash = _sha(source_path)
        generated = root / "generated"
        generated.mkdir()
        compiler = self.toolchain_dir / "bin/iec2c"
        command = [str(compiler), "-I", str(self.toolchain_dir / "lib"), "-T", str(generated), str(source_path)]
        diagnostics, failure = _compiler_step(command, "iec2c", root, source_hash)
        if failure:
            return failure
        generated_names = {path.name.lower(): path for path in generated.iterdir() if path.is_file()}
        for name in ("Config0.c", "Config0.h", "Res0.c", "POUS.h", "POUS.c"):
            if name.lower() not in generated_names:
                raise OpenLinuxError("compiler did not produce the required profile file: " + name)
        config_path, resource_path = generated_names["config0.c"], generated_names["res0.c"]
        config_c = config_path.read_text()
        tick = re.search(r"common_ticktime__\s*=\s*(\d+)", config_c)
        if not tick or int(tick[1]) != cycle_ms * 1000000:
            raise OpenLinuxError("generated task period differs from requested cycle_ms")
        header = generated_names["pous.h"].read_text()
        _check_fields(header, profile, normalized_signals)
        contract = _signals_for(profile, normalized_signals)
        watch, addresses, offsets = _observation(header, text, contract, trace)
        if trace:
            instrument(text, compiler, self.toolchain_dir / "lib", generated, offsets, sites=watch["trace_sites"])
        adapters = _guard_inline_calls(generated_names["pous.c"])
        runner_template = _render_runner(profile, normalized_signals, watch["watch_types"],
                                         addresses, watch.get("trace_sites"))
        runner_hash = hashlib.sha256(runner_template.encode()).hexdigest()
        cc = _cc()
        if not cc:
            raise OpenLinuxError("no C compiler is available (tried gcc, cc, clang)")
        version, failure = _compiler_step([cc, "--version"], "cc-version", root, source_hash, timeout_s=10)
        if failure:
            return failure
        cc_record = {"command": cc, "version": version.splitlines()[0]}
        if adapters:
            cc_record["init_guard"] = {"adapters": adapters, "pous_sha256": _sha(generated_names["pous.c"])}
        # Host platform is part of the program identity: identical machine
        # architectures (x86_64/arm64) must not collide across Linux and macOS.
        program_hash = _digest({"source_sha256": source_hash, "profile": profile, "signals": normalized_signals, "cycle_ms": cycle_ms,
                                "toolchain_hash": installed["toolchain_hash"], "runner_sha256": runner_hash,
                                "compiler": cc_record, "platform": platform.system(),
                                "machine": platform.machine()})
        runner = runner_template.replace("@PROGRAM_HASH@", program_hash).replace("@SOURCE_HASH@", source_hash)
        (root / "runner.c").write_text(runner)
        command_c = [cc, "-std=c11", "-O2", "-pthread", "-I", str(self.toolchain_dir / "lib/C"),
                     "-I", str(generated), str(config_path), str(resource_path),
                     str(root / "runner.c"), "-lm", "-o", str(root / "plc_runtime")]
        compile_inputs = [source_path, root / "runner.c", *sorted(path for path in generated.iterdir() if path.is_file())]
        compile_snapshot = {path.relative_to(root).as_posix(): _sha(path) for path in compile_inputs}
        _, failure = _compiler_step(command_c, "cc", root, source_hash)
        if failure:
            return failure
        after_snapshot = {path.relative_to(root).as_posix(): _sha(path) for path in compile_inputs}
        if compile_snapshot != after_snapshot or _sha(source_path) != source_hash:
            raise OpenLinuxError("compiler source or generated inputs changed during the C build")
        final_toolchain = self.install()
        if not final_toolchain["ok"] or final_toolchain["toolchain_hash"] != installed["toolchain_hash"]:
            raise OpenLinuxError("toolchain changed during build")
        artifacts = []
        for path in [source_path, root / "runner.c", root / "plc_runtime", *sorted(generated.glob("*"))]:
            if path.is_file():
                artifacts.append({"path": path.relative_to(root).as_posix(), "sha256": _sha(path), "size": path.stat().st_size})
        manifest = {"schema": BUILD_SCHEMA, "profile": profile, "status": "verified",
                    "created_at": datetime.now(timezone.utc).isoformat(), "program_hash": program_hash,
                    "source_sha256": source_hash, "source": "source.st", "executable": "plc_runtime",
                    "target": {"os": _host_os(), "platform": platform.system(),
                               "architecture": platform.machine(), "physical_io": False},
                    "cycle_ms": cycle_ms, "toolchain": installed,
                    "compiler": cc_record, "executable_format": "macho" if platform.system() == "Darwin" else "elf",
                    "commands": [command, command_c], "artifacts": artifacts,
                    "observation": {"program": "MAIN", "instance": "RES0__INSTANCE0", "counter_type": "DINT", "heartbeat_type": "BOOL"}}
        manifest["runtime"] = {"sample_schema": 2, "replay": True,
                               "input_protocol": "plcidf.scalar-frames.v1", **watch}
        if normalized_signals is not None:
            manifest["signals"] = normalized_signals
            manifest["observation"] = {"program": "MAIN", "instance": "RES0__INSTANCE0"}
        manifest["build_hash"] = _digest(manifest)
        manifest_path = root / "build.json"
        _write_json(manifest_path, manifest)
        self._verify(manifest_path)
        return {"ok": True, "status": "verified", "manifest_path": str(manifest_path),
                "build_hash": manifest["build_hash"], "program_hash": program_hash,
                "source_sha256": source_hash, "binary_sha256": _sha(root / "plc_runtime"),
                "build_dir": str(root), "diagnostics": diagnostics, "cycle_ms": cycle_ms, **watch}

    def clean(self, build_dir, execute=False):
        """Preview or remove local build snapshots under one build directory.

        Only direct children recognized by ``_build_snapshot`` are candidates:
        the name pattern plus either a build-schema ``build.json`` or the
        partial-build shape. Preview performs no deletion and creates nothing.
        With ``execute=True`` only those candidates are removed; user files,
        symlinks, deployed releases and runtime state are left alone. A
        build-pointer file that references a removed snapshot becomes stale
        and must be rebuilt. Concurrent builds in the same directory are not
        coordinated, so do not clean while a build is running.
        """
        if type(execute) is not bool:
            raise ValueError("execute must be a bool")
        root = Path(build_dir).expanduser().resolve()
        result = {"ok": True, "status": "preview", "executed": False,
                  "build_dir": str(root), "candidates": [], "removed": [],
                  "skipped": [], "device_access": False}
        if not root.exists():
            return result
        if not root.is_dir():
            raise OpenLinuxError("build path must be a directory")
        candidates, skipped = [], []
        for entry in sorted(root.iterdir(), key=lambda path: path.name):
            (candidates if _build_snapshot(entry) else skipped).append(entry)
        result["candidates"] = [path.name for path in candidates]
        result["skipped"] = [path.name for path in skipped]
        if not execute:
            return result
        for entry in candidates:
            # Re-check immediately before deletion: the entry may have been
            # replaced between listing and removal.
            if not _build_snapshot(entry):
                result["skipped"].append(entry.name)
                continue
            shutil.rmtree(entry)
            result["removed"].append(entry.name)
        result.update(status="cleaned", executed=True)
        return result

    def _verify(self, manifest_path):
        path = Path(manifest_path).expanduser().absolute()
        if path.is_symlink():
            raise OpenLinuxError("symlink manifest refused")
        manifest = _read_json(path)
        if manifest.get("schema") == RELEASE_SCHEMA:
            if manifest.get("release_hash") != _digest({k: v for k, v in manifest.items() if k != "release_hash"}):
                raise OpenLinuxError("release manifest integrity mismatch")
            if manifest.get("build_manifest") != "build.json":
                raise OpenLinuxError("release must reference its adjacent build.json")
            build_path = _inside(path.parent, manifest.get("build_manifest"))
            build, binary = self._verify(build_path)
            if build["build_hash"] != manifest.get("build_hash") or manifest.get("release_id") != build["build_hash"]:
                raise OpenLinuxError("release build hash/identity mismatch")
            return build, binary
        if manifest.get("schema") != BUILD_SCHEMA or manifest.get("profile") not in (PROFILE, SIGNALS_PROFILE):
            raise OpenLinuxError("unsupported open-linux build schema/profile")
        if manifest.get("build_hash") != _digest({k: v for k, v in manifest.items() if k != "build_hash"}):
            raise OpenLinuxError("build manifest integrity mismatch")
        target = manifest.get("target")
        # Host platform and architecture are both part of the accepted identity:
        # a Linux bundle is never executed on macOS even on the same architecture.
        if (not isinstance(target, dict) or manifest.get("status") != "verified"
                or target.get("os") != _host_os()
                or target.get("architecture") != platform.machine()):
            raise OpenLinuxError(
                "unverified or incompatible build target; bundle is "
                f"{target.get('os') if isinstance(target, dict) else None}/"
                f"{target.get('architecture') if isinstance(target, dict) else None}, host is "
                f"{_host_os()}/{platform.machine()}")
        if not isinstance(manifest.get("program_hash"), str) or not re.fullmatch(r"[a-f0-9]{64}", manifest["program_hash"]):
            raise OpenLinuxError("missing or invalid program identity")
        if manifest.get("source") != "source.st" or manifest.get("executable") != "plc_runtime":
            raise OpenLinuxError("unsupported bundle source or executable path")
        artifacts = manifest.get("artifacts")
        if not isinstance(artifacts, list) or not artifacts:
            raise OpenLinuxError("empty build bundle")
        paths = set()
        for item in artifacts:
            if not isinstance(item, dict):
                raise OpenLinuxError("malformed artifact record")
            member = _inside(path.parent, item.get("path"))
            if item["path"] in paths or not member.is_file() or _sha(member) != item.get("sha256") or member.stat().st_size != item.get("size"):
                raise OpenLinuxError("changed, missing or duplicate bundle artifact")
            paths.add(item["path"])
        if not {"source.st", "runner.c", "plc_runtime"}.issubset(paths):
            raise OpenLinuxError("required bundle artifacts missing")
        if _sha(path.parent / "source.st") != manifest.get("source_sha256"):
            raise OpenLinuxError("source identity mismatch")
        contract = None
        if manifest["profile"] == SIGNALS_PROFILE:
            contract = validate_signals(manifest.get("signals"))
            if contract != manifest.get("signals"):
                raise OpenLinuxError("manifest signals must use their normalized mapping")
        elif "signals" in manifest:
            raise OpenLinuxError("legacy counter profile cannot contain a signal mapping")
        source_text = (path.parent / "source.st").read_text()
        _profile(source_text, manifest.get("cycle_ms"), contract)
        runtime = _runtime_metadata(manifest)
        if runtime["sample_schema"] >= 2:
            if "generated/POUS.h" not in paths:
                raise OpenLinuxError("typed runtime requires its generated MAIN type metadata")
            header = (path.parent / "generated/POUS.h").read_text()
            watch = _check_fields(header, manifest["profile"], contract)
            if "watch_layout" in runtime or "trace_sites" in runtime or "trace_layout" in runtime:
                if "generated/POUS.c" not in paths:
                    raise OpenLinuxError("runtime requires its generated program body")
                traced = "trace_sites" in runtime
                indexed = "trace_layout" in runtime
                if indexed and (not traced or runtime["trace_layout"] != 2):
                    raise OpenLinuxError("unsupported trace layout")
                with (path.parent / "generated/POUS.c").open("rb") as body:
                    if traced != (body.read(len(TRACE_HEADER)) == TRACE_HEADER.encode()):
                        raise OpenLinuxError("trace metadata differs from the generated hooks")
                    if indexed != (body.read(len(INDEXED_HEADER)) == INDEXED_HEADER.encode()):
                        raise OpenLinuxError("trace layout differs from the generated hooks")
                watch, _, _ = _observation(header, source_text, _signals_for(manifest["profile"], contract),
                                           traced, dynamic=indexed)
            # Schema 2 bundles predating watch observations omit both fields.
            if set(watch).intersection(runtime):
                if _canonical({key: runtime.get(key) for key in watch}) != _canonical(watch):
                    raise OpenLinuxError("runtime watch metadata differs from generated MAIN fields")
        binary = path.parent / "plc_runtime"
        if not os.access(binary, os.X_OK) or not _executable_magic_ok(binary):
            expected = "Mach-O" if platform.system() == "Darwin" else "ELF"
            raise OpenLinuxError(f"bundle executable is not an executable {expected}")
        return manifest, binary

    def deploy(self, manifest_path, execute=False):
        """Install a verified local application bundle; no PLC or firmware writes."""
        build, binary = self._verify(manifest_path)
        release_id = build["build_hash"]
        destination = self.state_dir / "releases" / release_id
        result = {"ok": True, "status": "preview", "release_id": release_id,
                  "build_hash": build["build_hash"], "program_hash": build["program_hash"],
                  "manifest_path": str(destination / "release.json")}
        if not execute:
            return result
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with self._lock():
            if destination.exists():
                self._verify(destination / "release.json")
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                stage = Path(tempfile.mkdtemp(prefix=".release-", dir=destination.parent))
                try:
                    for item in build["artifacts"]:
                        src = _inside(binary.parent, item["path"])
                        dst = _inside(stage, item["path"])
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dst)
                    _write_json(stage / "build.json", build)
                    release = {"schema": RELEASE_SCHEMA, "release_id": release_id,
                               "build_hash": build["build_hash"], "build_manifest": "build.json",
                               "created_at": datetime.now(timezone.utc).isoformat()}
                    release["release_hash"] = _digest(release)
                    _write_json(stage / "release.json", release)
                    self._verify(stage / "release.json")
                    os.rename(stage, destination)
                finally:
                    if stage.exists():
                        shutil.rmtree(stage)
        result["status"] = "deployed"
        return result

    @contextmanager
    def _lock(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with (self.state_dir / ".operations.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def run(self, manifest_path, duration_s=5.0, sample_interval_ms=100):
        """Launch bounded real ST execution in a separate local process."""
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or not math.isfinite(duration_s) or not 0 < duration_s <= 3600:
            raise OpenLinuxError("duration_s must be finite and in (0, 3600]")
        if type(sample_interval_ms) is not int or not 1 <= sample_interval_ms <= 10000:
            raise OpenLinuxError("sample_interval_ms must be an integer in 1..10000")
        release_path = Path(manifest_path).expanduser().absolute()
        release = _read_json(release_path)
        if release.get("schema") != RELEASE_SCHEMA:
            raise OpenLinuxError("run requires a deployed release.json; deploy the build first")
        build, binary = self._verify(release_path)
        expected = self.state_dir / "releases" / build["build_hash"] / "release.json"
        if release_path != expected or release_path.resolve() != expected:
            raise OpenLinuxError("run requires a release installed in this backend state_dir")
        run_id = uuid.uuid4().hex
        root = self.state_dir / "runs" / run_id
        root.mkdir(parents=True, exist_ok=False)
        binary_hash = next(item["sha256"] for item in build["artifacts"] if item["path"] == "plc_runtime")
        if _sha(binary) != binary_hash:
            raise OpenLinuxError("executable changed after manifest verification")
        runtime = _runtime_metadata(build)
        sample_schema = runtime["sample_schema"]
        with self._lock():
            # Execute a private copy whose bytes were hashed while copying. The
            # staged path cannot be swapped by another process (0700 directory,
            # O_EXCL creation), which replaces Linux' exec-from-inode trick with
            # an approach that also works on macOS.
            staged = _stage_executable(binary, binary_hash, root / "plc_runtime")
            _prewarm_executable(staged)
            argv = [str(staged), run_id, binary_hash, str(float(duration_s)), str(sample_interval_ms)]
            if sample_schema >= 2:
                argv.append(build["build_hash"])
            with (root / "samples.jsonl").open("wb") as out, (root / "stderr.txt").open("wb") as err:
                proc = subprocess.Popen(argv, stdout=out, stderr=err,
                                        cwd=root, start_new_session=True)
            self._children[proc.pid] = proc
            observed = _process(proc.pid)
            if not observed:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
                raise OpenLinuxError("could not observe newly started runtime process")
            if observed["argv"] != argv:
                proc.kill()
                proc.wait(timeout=3)
                raise OpenLinuxError("started runtime argv differs from the verified launch vector")
            try:
                if _executable_digest(proc.pid) != binary_hash:
                    proc.kill()
                    proc.wait(timeout=3)
                    raise OpenLinuxError("running executable differs from the verified bytes")
            except OSError:
                proc.kill()
                proc.wait(timeout=3)
                raise OpenLinuxError("could not verify the running executable identity")
            record = {"schema": RUN_SCHEMA, "run_id": run_id, "pid": proc.pid,
                      "start_ticks": observed["start_ticks"], "argv": argv,
                      "program_hash": build["program_hash"], "source_sha256": build["source_sha256"],
                      "binary_sha256": binary_hash, "build_hash": build["build_hash"],
                      "duration_s": duration_s, "sample_interval_ms": sample_interval_ms,
                      "sample_schema": sample_schema, "profile": build["profile"], "signals": build.get("signals"),
                      "watch_types": runtime.get("watch_types"), "watch_omitted": runtime.get("watch_omitted", 0),
                      "watch_limited": runtime.get("watch_limited", False),
                      "trace_sites": runtime.get("trace_sites"),
                      "cycle_ms": build["cycle_ms"],
                      "manifest_path": str(Path(manifest_path).resolve()),
                      "created_at": datetime.now(timezone.utc).isoformat(),
                      "started_monotonic": time.monotonic(), "hard_deadline_grace_s": 1.0}
            record["record_hash"] = _digest(record)
            try:
                _write_json(root / "run.json", record)
            except BaseException:
                proc.terminate()
                proc.wait(timeout=3)
                raise
        # Wait only for first actual application sample, not its full duration.
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            current = self.monitor(run_id)
            if current.get("sample_error"):
                return current
            if current.get("sample"):
                return {"ok": current["ok"], "status": current["status"], "run_id": run_id,
                        "state_path": str(root / "run.json"), "program_hash": build["program_hash"],
                        "binary_sha256": binary_hash, "source_sha256": build["source_sha256"],
                        "build_hash": build["build_hash"], "sample": current["sample"]}
            if not current.get("process_alive"):
                return current
            time.sleep(.01)
        return {"ok": False, "status": "unverified", "run_id": run_id, "error": "no runtime sample within startup timeout"}

    def replay(self, release_manifest, frames, timeout_s=5):
        """Execute one deterministic IEC scan per frame in a fresh local process.

        The first scan uses IEC time 0; following scans add exactly cycle_ms.
        Inputs omitted by a frame retain their previous input image, initially
        read from ST initialization. This does not drive any physical I/O.
        """
        if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
                or not math.isfinite(timeout_s) or not 0 < timeout_s <= 30):
            raise OpenLinuxError("replay timeout_s must be finite and in (0, 30]")
        if not isinstance(frames, list) or not 1 <= len(frames) <= 10000:
            raise OpenLinuxError("replay requires 1..10000 input frames")
        release_path = Path(release_manifest).expanduser().absolute()
        release = _read_json(release_path)
        if release.get("schema") != RELEASE_SCHEMA:
            raise OpenLinuxError("replay requires a deployed release.json; deploy the build first")
        build, binary = self._verify(release_path)
        expected = self.state_dir / "releases" / build["build_hash"] / "release.json"
        if release_path != expected or release_path.resolve() != expected:
            raise OpenLinuxError("replay requires a release installed in this backend state_dir")
        runtime = _runtime_metadata(build)
        if runtime.get("sample_schema") != 2 or runtime.get("replay") is not True:
            raise OpenLinuxError("this older runtime has no deterministic replay; rebuild it first")
        contract = _signals_for(build["profile"], build.get("signals"))
        input_names = {name.casefold(): name for name in contract["inputs"]}
        normalized_frames, protocol_lines = [], []
        for index, frame in enumerate(frames):
            if not isinstance(frame, dict):
                raise OpenLinuxError(f"frame {index + 1} must be an input mapping")
            normalized = {}
            for key, value in frame.items():
                if not isinstance(key, str) or key.casefold() not in input_names:
                    raise OpenLinuxError(f"frame {index + 1} writes an unknown/non-input signal: {key!r}")
                name = input_names[key.casefold()]
                if name in normalized:
                    raise OpenLinuxError(f"frame {index + 1} repeats an IEC input name: {key}")
                normalized[name] = validate_value(value, contract["inputs"][name])
            normalized_frames.append(normalized)
            tokens = []
            for name, kind in contract["inputs"].items():
                value = normalized.get(name)
                if name not in normalized:
                    tokens.append("-")
                elif kind == "BOOL":
                    tokens.append("1" if value else "0")
                else:
                    tokens.append(str(value))
            protocol_lines.append(" ".join(tokens) if tokens else "-")
        run_id = uuid.uuid4().hex
        root = self.state_dir / "replays" / run_id
        root.mkdir(parents=True, exist_ok=False)
        input_path, samples_path = root / "frames.txt", root / "samples.jsonl"
        input_path.write_text("\n".join(protocol_lines) + "\n")
        _write_json(root / "frames.json", {"frames": normalized_frames})
        binary_hash = next(item["sha256"] for item in build["artifacts"] if item["path"] == "plc_runtime")
        record = {"schema": "plcidf.open-linux.replay.v1", "run_id": run_id,
                  "program_hash": build["program_hash"], "build_hash": build["build_hash"],
                  "source_sha256": build["source_sha256"], "binary_sha256": binary_hash,
                  "profile": build["profile"], "signals": build.get("signals"), "sample_schema": 2,
                  "watch_types": runtime.get("watch_types"), "watch_omitted": runtime.get("watch_omitted", 0),
                  "watch_limited": runtime.get("watch_limited", False),
                  "trace_sites": runtime.get("trace_sites"),
                  "frame_count": len(frames), "cycle_ms": build["cycle_ms"],
                  "frames_sha256": _digest(normalized_frames), "timeout_s": timeout_s,
                  "release_manifest": str(release_path), "created_at": datetime.now(timezone.utc).isoformat()}
        record["record_hash"] = _digest(record)
        _write_json(root / "replay.json", record)
        started, timed_out = time.monotonic(), False
        with self._lock():
            staged = _stage_executable(binary, binary_hash, root / "plc_runtime")
            _prewarm_executable(staged)
            argv = [str(staged), run_id, binary_hash, "--replay", str(len(frames)),
                    str(float(timeout_s)), build["build_hash"]]
            with input_path.open("rb") as inputs, samples_path.open("wb") as out, (root / "stderr.txt").open("wb") as err:
                proc = subprocess.Popen(argv, stdin=inputs, stdout=out, stderr=err,
                                        cwd=root, start_new_session=True)
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=3)
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=3)
            raise
        samples, errors = [], []
        if samples_path.stat().st_size > 128 * 1024 * 1024:
            errors.append("replay evidence exceeds the 128 MiB parsing limit")
            raw = b""
        else:
            raw = samples_path.read_bytes()
        for index, line in enumerate(raw.splitlines(keepends=True), 1):
            try:
                if not line.endswith(b"\n"):
                    raise OpenLinuxError("replay output contains an incomplete sample")
                sample = _json_loads(line)
                _validate_sample(sample, record, scan_count=index)
                if sample.get("cycle_ns") != build["cycle_ms"] * 1000000 or sample.get("elapsed_ns") != (index - 1) * build["cycle_ms"] * 1000000:
                    raise OpenLinuxError("replay sample IEC time differs from its deterministic scan")
                samples.append(sample)
            except (OpenLinuxError, ValueError, UnicodeError) as exc:
                errors.append(f"sample {index}: {exc}")
                break
        try:
            current_build, current_binary = self._verify(release_path)
            if current_build["build_hash"] != build["build_hash"] or _sha(current_binary) != binary_hash:
                raise OpenLinuxError("deployed release changed during replay")
        except (OpenLinuxError, OSError) as exc:
            errors.append(str(exc))
        complete = (not timed_out and proc.returncode == 0 and not errors and len(samples) == len(frames)
                    and samples[-1].get("state") == "completed")
        status = "completed" if complete else "timeout" if timed_out else "failed"
        result = {"ok": complete, "status": status, "run_id": run_id,
                  "program_hash": build["program_hash"], "build_hash": build["build_hash"],
                  "source_sha256": build["source_sha256"], "binary_sha256": binary_hash,
                  "samples": samples, "samples_path": str(samples_path),
                  "frames_path": str(root / "frames.json"), "record_path": str(root / "replay.json"),
                  "frame_count": len(frames), "returncode": proc.returncode,
                  "wall_duration_s": time.monotonic() - started, "errors": errors,
                  "quality": {"execution": "actual-matiec-generated-code", "physical_io": "not-provided",
                              "timebase": "deterministic-one-frame-one-IEC-scan", "program_identity": "verified" if complete else "unverified"}}
        _write_json(root / "result.json", result)
        return result

    def _run_record(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise OpenLinuxError("run_id must be 32 lowercase hex characters")
        root = self.state_dir / "runs" / run_id
        record = _read_json(root / "run.json")
        if record.get("schema") != RUN_SCHEMA or record.get("run_id") != run_id or record.get("record_hash") != _digest({k: v for k, v in record.items() if k != "record_hash"}):
            raise OpenLinuxError("run record integrity mismatch")
        return root, record

    def monitor(self, run_id):
        """Read the last complete sample for a local run ID without writing.

        Includes the I/O map, watch types, omitted count and identity/quality flags.
        Only use values from a successful report, checking freshness separately.
        Invalid run records raise OpenLinuxError.
        """
        root, record = self._run_record(run_id)
        child = self._children.get(record["pid"])
        exit_code = child.poll() if child else None
        process = _process(record["pid"])
        match = bool(process and process["start_ticks"] == record["start_ticks"] and process["argv"] == record["argv"] and process["state"] != "Z")
        if match:
            try:
                match = _executable_digest(record["pid"]) == record["binary_sha256"]
            except OSError:
                match = False
        sample, sample_error = None, None
        try:
            with (root / "samples.jsonl").open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - 32768))
                lines = handle.read().splitlines(keepends=True)
            for line in reversed(lines):
                if not line.endswith(b"\n"):
                    continue
                try:
                    candidate = _json_loads(line)
                except (ValueError, UnicodeError) as exc:
                    sample_error = str(exc)
                    break
                try:
                    sample = _validate_sample(candidate, record)
                except ValueError as exc:
                    sample, sample_error = candidate if isinstance(candidate, dict) else None, str(exc)
                break
        except FileNotFoundError:
            pass
        terminal = sample and not sample_error and sample.get("state") in ("stopped", "completed")
        status = sample["state"] if terminal and not match else ("running" if match and sample else "starting" if match else "exited-unverified")
        if not match and not terminal and time.monotonic() - record["started_monotonic"] >= record["duration_s"]:
            status = "faulted"
        bundle_integrity, integrity_error = "verified", None
        try:
            current_build, current_binary = self._verify(record["manifest_path"])
            if current_build["build_hash"] != record["build_hash"] or _sha(current_binary) != record["binary_sha256"]:
                raise OpenLinuxError("deployed bundle differs from the run record")
            runtime = _runtime_metadata(current_build)
            if (record.get("signals") != current_build.get("signals")
                    or record.get("watch_types") != runtime.get("watch_types")
                    or record.get("trace_sites") != runtime.get("trace_sites")
                    or record.get("watch_limited", False) != runtime.get("watch_limited", False)
                    or record.get("watch_omitted", 0) != runtime.get("watch_omitted", 0)):
                raise OpenLinuxError("run observation metadata differs from its build")
        except (OpenLinuxError, OSError) as exc:
            bundle_integrity, integrity_error = "changed-or-unavailable", str(exc)
        sample_age_s = (max(0.0, time.monotonic() - record["started_monotonic"] - sample.get("elapsed_ns", 0) / 1e9)
                        if sample and not sample_error else None)
        stale = bool(match and sample and sample_age_s is not None and not terminal and sample_age_s > max(.5, 3 * record["sample_interval_ms"] / 1000))
        if stale:
            status = "stale-unverified"
        if sample_error:
            status = "sample-unverified"
        if bundle_integrity != "verified":
            status = "bundle-changed-unverified"
        return {"ok": bool(sample) and not sample_error and (match or bool(terminal)) and not stale and bundle_integrity == "verified", "status": status,
                "sample_error": sample_error,
                "sample_age_s": sample_age_s, "sample_interval_ms": record["sample_interval_ms"],
                "bundle_integrity": bundle_integrity, "integrity_error": integrity_error,
                "exit_code": exit_code,
                "run_id": run_id, "process_alive": match,
                "signals": _signals_for(record.get("profile", PROFILE), record.get("signals")),
                "watch_types": record.get("watch_types") or {}, "watch_omitted": record.get("watch_omitted", 0),
                "watch_limited": record.get("watch_limited", False),
                "trace_sites": record.get("trace_sites"),
                "program_hash": record["program_hash"], "source_sha256": record["source_sha256"],
                "binary_sha256": record["binary_sha256"], "build_hash": record["build_hash"], "sample": sample,
                "quality": {"program_identity": ("verified" if bundle_integrity == "verified" else "historical-sample-only") if sample and not sample_error else "unverified",
                            "signal_values": "verified" if sample and not sample_error else "unverified",
                            "bundle_integrity": bundle_integrity,
                            "freshness": "terminal-historical" if terminal else "stale" if stale else "current" if match and sample else "unverified",
                            "execution": "actual-matiec-generated-code" if sample else "unverified",
                            "timing": f"observed-local-{_host_os()}-not-hard-realtime",
                            "physical_io": "not-provided"},
                "samples_path": str(root / "samples.jsonl")}

    def stop(self, run_id):
        """Stop only the process whose starttime, argv and executable still match."""
        with self._lock():
            root, record = self._run_record(run_id)
            current = self.monitor(run_id)
            if not current["process_alive"]:
                if current["status"] in ("stopped", "completed"):
                    return {**current, "already_exited": True}
                return {**current, "ok": False, "status": "identity-mismatch-or-exited",
                        "error": "no signal sent: process identity is not verified"}
            # Linux: pidfd ties the signal to this process, closing PID reuse
            # between /proc validation and signal delivery.
            # macOS: no pidfd equivalent exists, so identity (start time, argv,
            # executable digest) is re-read immediately before kill(2). A PID
            # reuse in that final window cannot be ruled out by the kernel; the
            # remaining window is a few syscalls between re-check and delivery,
            # and a mismatch detected here still sends no signal.
            if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
                try:
                    fd = os.pidfd_open(record["pid"])
                except ProcessLookupError:
                    return self.monitor(run_id)
                try:
                    again = _process(record["pid"])
                    if not again or again["start_ticks"] != record["start_ticks"] or again["argv"] != record["argv"]:
                        raise OpenLinuxError("process identity changed before stop; no signal sent")
                    signal.pidfd_send_signal(fd, signal.SIGTERM)
                finally:
                    os.close(fd)
            else:
                again = _process(record["pid"])
                if not again or again["start_ticks"] != record["start_ticks"] or again["argv"] != record["argv"]:
                    raise OpenLinuxError("process identity changed before stop; no signal sent")
                try:
                    digest = _executable_digest(record["pid"])
                except OSError:
                    # The process became unobservable between the two checks,
                    # so it has already gone: report what monitor now sees.
                    return self.monitor(run_id)
                if digest != record["binary_sha256"]:
                    raise OpenLinuxError("running executable changed before stop; no signal sent")
                try:
                    os.kill(record["pid"], signal.SIGTERM)
                except ProcessLookupError:
                    return self.monitor(run_id)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            current = self.monitor(run_id)
            if not current["process_alive"]:
                return current
            time.sleep(.02)
        return {**self.monitor(run_id), "ok": False, "status": "stop-unverified"}
