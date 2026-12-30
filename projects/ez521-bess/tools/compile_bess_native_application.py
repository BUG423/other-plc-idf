#!/usr/bin/env python3
"""Build an experimental stateful BESS/mailbox ARM application candidate.

Actual MatIEC generates the unchanged controller/mailbox C. A stack-local IEC
instance is restored/saved through byte transfers to the ORIGINAL allocated
202-byte fbBESS region (113 bytes used), avoiding a new persistent .bss object.
Native Clang emits MAIN, a hardware VSQRT implementation and the audited fixed
D100/D200 mailbox adapter. Existing vendor runtime code is reused as an explicit
baseline bundle; old MAIN/SBR are renamed and never called by the new MAIN.

This tool is offline: no vendor executable, Windows process, USB, Ethernet,
CPU control or firmware operation. Binding/packaging is experimental; hardware
loader acceptance, D aliasing, first-scan semantics, stack and deadlines remain
unverified. Success is a linked/bound candidate, never proof of execution.
"""
from __future__ import annotations
# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()


import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
import random
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
from plc_idf.backends.open_linux import OpenLinuxBackend  # noqa: E402


def _module(name):
    spec = importlib.util.spec_from_file_location("_bess_native_" + name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


variables = _module("inspect_vendor_variables")
inspection = _module("inspect_vendor_application")
SCHEMA = "plcidf.bess.native-build.v1"
FBI_SHA256 = "a45ea7ff194093e45f9a4fa7b10961ebdf4f314b703ac06931582c9f0d9a15e6"
PROJECT_INPUTS = ("变量表.gvt", "VarNameAndAddr.csv", "VarsInfo.vi", "Output.prg", "Output.sdt", "Config.sdt",
                  "Temp/userprog.foid", "Temp/varsinfo.foid", "Temp/symbol.sym", "功能块实例.fbi",
                  "Temp/stprog.o", "STTemp/SBR_001.o")
# Compact serialization stores values only, not MatIEC's per-field force flags.
# Layout/version is our candidate protocol, not the original vendor FB layout.
STATE_FIELDS = [
    ("DIOUTPUTPUBLISHBEGIN", "DINT"), ("DIHELDINPUTSEQ", "DINT"),
    ("IAGESCANS", "INT"), ("IHELDFLAGS", "INT"),
    *[(name, "REAL") for name in ("RHELDVPU", "RHELDPLINE", "RHELDQLINE", "RHELDLOADING", "RHELDSOC", "RHELDPESS", "RHELDQESS")],
    ("XSEEN", "BOOL"), ("XRESETPENDING", "BOOL"),
    ("FBBESS.XLOW", "BOOL"), ("FBBESS.IRECOVERCOUNT", "INT"), ("FBBESS.IDIRECTION", "INT"),
    ("FBBESS.IUVCOUNT", "INT"), ("FBBESS.XQLATCHED", "BOOL"),
    *[("FBBESS." + name, "REAL") for name in ("RANCHORV", "RANCHORPLINE", "RANCHORQLINE", "RANCHORPESS", "RANCHORQESS")],
    ("FBBESS.IESTIMATORCOUNT", "INT"),
    *[("FBBESS." + name, "REAL") for name in ("RSVP", "RSVQ", "RKP", "RKQ", "RCVP", "RCVQ", "RCKP", "RCKQ")],
    ("FBBESS.XINITIALIZED", "BOOL"),
]
WIDTHS = {"BOOL": 1, "INT": 2, "DINT": 4, "REAL": 4}
STATE_BYTES = 8 + sum(WIDTHS[kind] for _, kind in STATE_FIELDS)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read(path, limit=4 * 1024 * 1024):
    path = Path(path).absolute()
    if path.is_symlink():
        raise ValueError("symlink input is unsupported: " + str(path))
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if not __import__("stat").S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError("input is not a bounded regular file: " + str(path))
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    if len(data) > limit or (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("input changed during read: " + str(path))
    return data


def _record(path, role):
    data = _read(path, 64 * 1024 * 1024)
    return {"role": role, "path": str(Path(path).absolute()), "size": len(data), "sha256": _sha(data)}


def elf_symbols(data):
    """Return bounded ELF32 ARM SYMTAB entries and patch offsets; read-only."""
    parsed = inspection.parse_elf(data)
    if (parsed["class_bits"], parsed["endianness"], parsed["machine_id"], parsed["type_id"]) != (32, "little", 40, 1):
        raise ValueError("expected little-endian ARM ELF32 ET_REL")
    shoff = struct.unpack_from("<I", data, 32)[0]
    count, stride = struct.unpack_from("<H", data, 48)[0], struct.unpack_from("<H", data, 46)[0]
    if stride != 40:
        raise ValueError("unsupported section stride")
    sections = [struct.unpack_from("<10I", data, shoff + i * 40) for i in range(count)]
    tables = [row for row in sections if row[1] == 2]
    if len(tables) != 1 or tables[0][9] != 16:
        raise ValueError("exactly one ordinary symbol table required")
    table = tables[0]
    strings = sections[table[6]]
    names = data[strings[4]:strings[4] + strings[5]]
    result = []
    for index in range(table[5] // 16):
        offset = table[4] + index * 16
        name, value, size, info, other, section = struct.unpack_from("<IIIBBH", data, offset)
        end = names.find(b"\0", name)
        if end < 0:
            raise ValueError("unterminated symbol")
        result.append({"name": names[name:end].decode("ascii"), "value": value, "size": size,
                       "info": info, "other": other, "section": section, "offset": offset})
    return result


def inspect_allocation(project):
    """Derive existing fbBESS allocation from pinned FBI, CSV and VarsInfo.

    No address is taken from an ELF. The known FBI profile is pinned because
    its general archive allocator is unimplemented. CSV root/children and the
    existing non-BOOL VarsInfo extent independently constrain the entire region.
    Raises on profile/address/size disagreement, returning evidence metadata.
    """
    project = Path(project)
    fbi = _read(project / "功能块实例.fbi")
    csv_rows = variables.parse_address_csv(_read(project / "VarNameAndAddr.csv"))
    info = _read(project / "VarsInfo.vi")
    if _sha(fbi) != FBI_SHA256 or fbi[229:237] != b"\x06fbBESS\0":
        raise ValueError("unsupported existing FB instance archive profile")
    address = struct.unpack_from("<I", fbi, 241)[0]
    root = csv_rows.get("fbbess")
    if not root or root["address"] != address or root["width_bits"] != 1616:
        raise ValueError("FBI/CSV allocation mismatch")
    if len(info) < 28 or struct.unpack_from("<I", info)[0] != 2:
        raise ValueError("unsupported VarsInfo allocation extent")
    region_start, region_bits, reserved = struct.unpack_from("<III", info, 16)
    if reserved or not region_start <= address or address + root["width_bits"] != region_start + region_bits:
        raise ValueError("FB region not covered by independent VarsInfo allocation")
    if address % 8 or STATE_BYTES * 8 > root["width_bits"]:
        raise ValueError("unaligned bit base or insufficient existing storage")
    children = [row for name, row in csv_rows.items() if name.startswith("fbbess.")]
    if len(children) < 50 or any(not address <= row["address"] or row["address"] + row["width_bits"] > address + 1616 for row in children):
        raise ValueError("CSV FB children escape the existing region")
    return {"symbol": "PLCIDF_BESS_STATE", "st_value": address, "st_info": 24,
            "allocated_bytes": 202, "used_bytes": STATE_BYTES, "new_bss_required": False,
            "fbi_address_offset": 241, "csv_line": root["line"], "csv_child_count": len(children),
            "varsinfo_region_start": region_start, "varsinfo_region_bits": region_bits,
            "physical_loader_verified": False, "layout": "plcidf-private-compact-v1-not-vendor-FB-layout"}


def original_bindings(project, baseline_data=None):
    """Reconstruct original type8 bindings from GVT/CSV, checking baseline ELF.

    LLD discards UND st_values even when it retains custom type8. We restore all
    baseline variable addresses after linking, not just the newly added symbols.
    Addresses come from GVT (globals) and independently exported CSV (FB members),
    with the latter bounded by inspect_allocation. The baseline is a comparison.
    """
    project = Path(project)
    parsed = variables.parse_gvt(_read(project / "变量表.gvt"))
    csv_rows = variables.parse_address_csv(_read(project / "VarNameAndAddr.csv"))
    expected = {}
    for row in parsed["records"]:
        other = csv_rows.get(row["name"].casefold())
        if not other or (other["address"], other["width_bits"]) != (row["address"], row["width_bits"]):
            raise ValueError("GVT/CSV mismatch")
        expected[row["name"].upper()] = row["address"]
    for name, row in csv_rows.items():
        if name.startswith("fbbess."):
            expected["_FB_FBBESS^" + row["name"].split(".", 1)[1].upper()] = row["address"]
    result = {}
    for symbol in elf_symbols(_read(project / "Temp/stprog.o") if baseline_data is None else baseline_data):
        if symbol["section"] == 0 and symbol["info"] == 24:
            if symbol["name"] not in expected or symbol["value"] != expected[symbol["name"]]:
                raise ValueError("baseline symbol disagrees with independent allocation: " + symbol["name"])
            result[symbol["name"]] = expected[symbol["name"]]
    if not result:
        raise ValueError("incomplete baseline variable bindings")
    return result


def bind_symbols(data, bindings):
    """Patch only UND st_value/st_info of explicitly named symbols; no allocation."""
    symbols = elf_symbols(data)
    patched = bytearray(data)
    applied, allowed = [], set()
    for name, value in bindings.items():
        rows = [row for row in symbols if row["name"] == name]
        if not rows:
            continue  # Baseline symbols do not exist in the first-stage object.
        if len(rows) != 1:
            raise ValueError("duplicate binding symbol: " + name)
        row = rows[0]
        if (row["section"], row["size"], row["other"], row["value"]) != (0, 0, 0, 0) or row["info"] not in (16, 24):
            raise ValueError("unexpected symbol before binding: " + name)
        struct.pack_into("<I", patched, row["offset"] + 4, value)
        patched[row["offset"] + 12] = 24
        allowed.update(range(row["offset"] + 4, row["offset"] + 8))
        allowed.add(row["offset"] + 12)
        applied.append({"name": name, "st_value": value, "st_info": 24})
    changed = [index for index, (before, after) in enumerate(zip(data, patched)) if before != after]
    if not set(changed) <= allowed:
        raise ValueError("binding changed bytes outside the allowlist")
    return bytes(patched), {"bindings": applied, "changed_byte_count": len(changed), "only_symbol_fields_changed": True}


def render_adapter(timeout_scans=20):
    """Return the stack/context adapter with byte-serialized persistent values.

    timeout_scans is an explicit 5 ms scan count (1..32767), default100ms. The
    integration assumes the inherited task actually calls MAIN each 5 ms; that
    remains a hardware acceptance item. No new persistent C allocation exists.
    """
    if type(timeout_scans) is not int or not 1 <= timeout_scans <= 32767:
        raise ValueError("timeout_scans must be 1..32767")
    restores, saves, offset = [], [], 8
    for field, kind in STATE_FIELDS:
        width = WIDTHS[kind]
        restores.append(f"    load_bytes(&ctx.{field}.value, {offset}, {width});")
        saves.append(f"    save_bytes({offset}, &ctx.{field}.value, {width});")
        offset += width
    return r'''/* WSL experimental BESS MAIN: original allocated state, no new BSS. */
#include <stdint.h>
#include <stddef.h>
#include "iec_std_lib.h"
#include "accessor.h"
#include "POUS.h"
/* MatIEC's double sqrt uses the CPU instruction directly, with -fno-math-errno.
 * This avoids importing a guessed vendor math helper or host libc into ARM. */
double iec_lib_sqrt(double value) { return __builtin_sqrt(value); }
#include "POUS.c"
#include "mailbox_io.c"
extern volatile uint8_t PLCIDF_BESS_STATE[];
extern uint32_t _HC_LD_DEV_MEM_READ_BITS(void *);
extern uint32_t _HC_INTERRUPTFCBYST(void);
typedef struct { uint32_t control, operand, count; } FirstScanDescriptor;
_Static_assert(sizeof(FirstScanDescriptor)==12, "observed bit-read descriptor changed");
_Static_assert(sizeof(IEC_REAL)==4 && sizeof(IEC_INT)==2 && sizeof(IEC_DINT)==4 && sizeof(IEC_BOOL)==1,
               "compact serialization requires fixed scalar widths");
static void load_bytes(void *target, unsigned offset, unsigned count) {
    uint8_t *bytes=target;
    for(unsigned i=0; i<count; ++i) bytes[i]=PLCIDF_BESS_STATE[offset+i];
}
static void save_bytes(unsigned offset, const void *source, unsigned count) {
    const uint8_t *bytes=source;
    for(unsigned i=0; i<count; ++i) PLCIDF_BESS_STATE[offset+i]=bytes[i];
}
static uint8_t first_scan(void) {
    volatile FirstScanDescriptor record;
    record.control=UINT32_MAX; record.operand=UINT32_C(0x06201802); record.count=1;
    uint32_t (*reader)(void *)=_HC_LD_DEV_MEM_READ_BITS;
    __asm__ volatile("" : "+r"(reader));
    return (uint8_t)reader((void *)&record);
}
static void put_u32(uint16_t *out, uint32_t value) { out[0]=(uint16_t)(value>>16); out[1]=(uint16_t)value; }
static void put_real(uint16_t *out, REAL value) {
    union { REAL value; uint32_t bits; } encoded;
    encoded.value=value; put_u32(out,encoded.bits);
}
void MAIN(void) {
    FB_BESS_MAILBOX_data__ ctx;
    uint16_t input[19], output[12];
    /* MatIEC init__ sets retain bits but does not clear preexisting force flags.
       A stack instance therefore needs deterministic byte initialization first.
       Volatile stores prevent an implicit target memset/memclr dependency. */
    volatile uint8_t *context_bytes=(volatile uint8_t *)&ctx;
    for(unsigned i=0;i<sizeof(ctx);++i) context_bytes[i]=0;
    FB_BESS_MAILBOX_init__(&ctx,0); /* Local flags/work values only. */
    const uint8_t first=first_scan();
    uint32_t (*hook)(void)=_HC_INTERRUPTFCBYST;
    __asm__ volatile("" : "+r"(hook));
    (void)hook(); /* Preserve observed vendor interrupt dispatch, return unused. */
    uint8_t magic[8]; load_bytes(magic,0,8);
    const int initialized=!first && magic[0]==0x50 && magic[1]==0x4c && magic[2]==0x43 && magic[3]==0x42
                          && magic[4]==1 && magic[5]==0 && magic[6]==0xa5 && magic[7]==0x5a;
    if(initialized) {
@RESTORE@
    }
    (void)bess_mailbox_read(input); /* Invalid staging gets zero sequence guards. */
    ctx.DIINPUTSEQBEGIN.value=(DINT)bess_mailbox_u32(input);
    ctx.IINPUTFLAGS.value=(INT)input[2];
    ctx.RINPUTVPU.value=bess_mailbox_real32(input+3);
    ctx.RINPUTPLINE.value=bess_mailbox_real32(input+5);
    ctx.RINPUTQLINE.value=bess_mailbox_real32(input+7);
    ctx.RINPUTLOADING.value=bess_mailbox_real32(input+9);
    ctx.RINPUTSOC.value=bess_mailbox_real32(input+11);
    ctx.RINPUTPESS.value=bess_mailbox_real32(input+13);
    ctx.RINPUTQESS.value=bess_mailbox_real32(input+15);
    ctx.DIINPUTSEQEND.value=(DINT)bess_mailbox_u32(input+17);
    ctx.ITIMEOUTSCANS.value=@TIMEOUT@;
    FB_BESS_MAILBOX_body__(&ctx); /* Unchanged MatIEC-generated ST execution. */
@SAVE@
    const uint8_t new_magic[8]={0x50,0x4c,0x43,0x42,1,0,0xa5,0x5a};
    save_bytes(0,new_magic,8); /* Publish layout tag only after the value stores. */
    put_u32(output,(uint32_t)ctx.DIOUTPUTPUBLISHBEGIN.value);
    put_u32(output+2,(uint32_t)ctx.DICONSUMEDINPUTSEQ.value);
    output[4]=(uint16_t)ctx.IOUTPUTFLAGS.value;
    put_real(output+5,ctx.ROUTPUTPCMD.value); put_real(output+7,ctx.ROUTPUTQCMD.value);
    output[9]=(uint16_t)ctx.IOUTPUTMODE.value;
    put_u32(output+10,(uint32_t)ctx.DIOUTPUTPUBLISHEND.value);
    (void)bess_mailbox_write(output); /* Stores only; no network/actuator ACK. */
}
'''.replace("@RESTORE@", "\n".join(restores)).replace("@SAVE@", "\n".join(saves)).replace("@TIMEOUT@", str(timeout_scans))


def verify_host_semantics(*, output, generated, frozen, matiec, run, timeout_scans):
    """Execute the exact adapter against a persistent generated-C reference.

    Stub storage is deliberately misaligned and surrounded by canaries. The
    reference owns a normal persistent MatIEC mailbox instance; the candidate
    instead reconstructs it each scan. This checks all12 published words, state
    serialization, startup/explicit reset/held frames/staleness and four modes.
    It does not execute ARM or verify physical runtime calls. No device effects.
    """
    host = output / "host"
    host.mkdir()
    stubs = r'''#include <stdint.h>
unsigned char state_storage[204];
__asm__(".globl PLCIDF_BESS_STATE\n.set PLCIDF_BESS_STATE,state_storage+1");
uint32_t first_flag, read_count, hook_count, bad_descriptor;
uint32_t _HC_LD_DEV_MEM_READ_BITS(void *pointer) {
 uint32_t *d=pointer; read_count++;
 if(d[0]!=UINT32_MAX || d[1]!=UINT32_C(0x06201802) || d[2]!=1) bad_descriptor++;
 uint32_t result=first_flag; first_flag=0; return result;
}
uint32_t _HC_INTERRUPTFCBYST(void) { hook_count++; return 1; }
'''
    stubs += "\n".join(f"uint16_t D{number};" for number in [*range(100,119), *range(200,212)])
    (host / "stubs.c").write_text(stubs)
    reference = r'''#include <stdint.h>
#include "iec_std_lib.h"
#include "accessor.h"
#include "POUS.h"
#include "POUS.c"
static FB_BESS_MAILBOX_data__ reference;
static uint32_t u32(const uint16_t *p) { return ((uint32_t)p[0]<<16)|p[1]; }
static REAL real(const uint16_t *p) { union { uint32_t bits; REAL value; } u; u.bits=u32(p); return u.value; }
static void put(uint16_t *p,uint32_t v) { p[0]=(uint16_t)(v>>16); p[1]=(uint16_t)v; }
static void put_real(uint16_t *p,REAL v) { union { uint32_t bits; REAL value; } u; u.value=v; put(p,u.bits); }
void reference_step(int reset,const uint16_t input[19],uint16_t output[12]) {
 if(reset) { volatile uint8_t *p=(volatile uint8_t *)&reference;
  for(unsigned i=0;i<sizeof(reference);++i) p[i]=0;
  FB_BESS_MAILBOX_init__(&reference,0);
 }
 reference.DIINPUTSEQBEGIN.value=(DINT)u32(input);
 reference.DIINPUTSEQEND.value=(DINT)u32(input+17);
 reference.IINPUTFLAGS.value=(INT)input[2];
 reference.RINPUTVPU.value=real(input+3); reference.RINPUTPLINE.value=real(input+5);
 reference.RINPUTQLINE.value=real(input+7); reference.RINPUTLOADING.value=real(input+9);
 reference.RINPUTSOC.value=real(input+11); reference.RINPUTPESS.value=real(input+13);
 reference.RINPUTQESS.value=real(input+15); reference.ITIMEOUTSCANS.value=@TIMEOUT@;
 FB_BESS_MAILBOX_body__(&reference);
 put(output,(uint32_t)reference.DIOUTPUTPUBLISHBEGIN.value);
 put(output+2,(uint32_t)reference.DICONSUMEDINPUTSEQ.value);
 output[4]=(uint16_t)reference.IOUTPUTFLAGS.value;
 put_real(output+5,reference.ROUTPUTPCMD.value); put_real(output+7,reference.ROUTPUTQCMD.value);
 output[9]=(uint16_t)reference.IOUTPUTMODE.value; put(output+10,(uint32_t)reference.DIOUTPUTPUBLISHEND.value);
}
'''.replace("@TIMEOUT@", str(timeout_scans))
    (host / "reference.c").write_text(reference)
    run(["gcc", "-std=c11", "-O2", "-shared", "-fPIC", "-fno-math-errno", "-I", matiec / "lib/C", "-I", generated, "-I", frozen,
         frozen / "adapter.c", host / "stubs.c", host / "reference.c", "-lm", "-o", host / "native-host.so"])
    library = ctypes.CDLL(str(host / "native-host.so"))
    words19, words12 = ctypes.c_uint16 * 19, ctypes.c_uint16 * 12
    library.reference_step.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint16), ctypes.POINTER(ctypes.c_uint16)]
    library.MAIN.argtypes, library.MAIN.restype = [], None
    storage = (ctypes.c_uint8 * 204).in_dll(library, "state_storage")
    for i in range(204):
        storage[i] = 0xCC
    cases = []
    def pack(sequence, values, flags=5):
        return struct.unpack(">19H", struct.pack(">IH7fI", sequence, flags, *values, sequence))
    normal = (1.0,0.5,0.2,0.5,0.6,0.0,0.0)
    for values in (normal,(0.94,0.5,0.2,0.5,0.6,0.0,0.4), (1.0,1.2,0.2,1.1,0.6,0.0,0.0), (1.0,-1.2,0.2,1.1,0.6,0.0,0.0)):
        cases.extend([(pack(1,values),i==0) for i in range(12)])
    # A held snapshot expires at the configured boundary, then a new frame must
    # reinitialize before output-valid can return. Bound the offline test size.
    for index in range(min(timeout_scans+2,1000)):
        cases.append((pack(1,normal),index==0))
    cases.extend([(pack(2,normal),False)]*2)
    cases.extend([(pack(3,normal,flags=7),False)]*2)
    rng = random.Random(0xB35520261201)
    current = None
    sequence = 0
    for index in range(600):
        if index % 4 == 0:
            sequence += 1
            values = (rng.uniform(0.82,1.10),rng.uniform(-1.8,1.8),rng.uniform(-0.8,0.8),rng.uniform(0,1.6),
                      rng.uniform(0,1),rng.uniform(-0.8,0.8),rng.uniform(-0.4,0.4))
            current = pack(sequence,values,7 if index%100==0 else 4 if index%44==0 else 5)
        cases.append((current,index==0))
    modes = set()
    for scan,(words,first) in enumerate(cases):
        for number,value in zip(range(100,119),words):
            ctypes.c_uint16.in_dll(library,f"D{number}").value=value
        ctypes.c_uint32.in_dll(library,"first_flag").value=int(first)
        library.MAIN()
        expected=words12()
        library.reference_step(int(first),words19(*words),expected)
        actual=[ctypes.c_uint16.in_dll(library,f"D{number}").value for number in range(200,212)]
        if actual != list(expected):
            raise ValueError(f"host scan{scan} native/reference output mismatch: {actual!r} != {list(expected)!r}")
        modes.add(actual[9])
    if modes != {0,1,2,3} or storage[0] != 0xCC or any(storage[i]!=0xCC for i in range(1+STATE_BYTES,204)):
        raise ValueError("host coverage or private-state canary failed")
    if ctypes.c_uint32.in_dll(library,"bad_descriptor").value or ctypes.c_uint32.in_dll(library,"read_count").value != len(cases) or ctypes.c_uint32.in_dll(library,"hook_count").value != len(cases):
        raise ValueError("host descriptor/first-scan/interrupt call count mismatch")
    return {"ok": True,"execution":"native-adapter-and-MatIEC-generated-C-on-host", "scans":len(cases),
            "published_word_comparisons":12*len(cases),"modes":sorted(modes), "max_word_difference":0,
            "private_storage_offset_bytes":1,"private_storage_used_bytes":STATE_BYTES,"canaries_unchanged":True,
            "force_flags_initialized":"explicit-volatile-zero-before-init", "physical_abi_verified":False}


def build(*, source, project_dir, io_adapter, io_bindings, matiec_root, output_dir, baseline_bundle=None,
          clang="/usr/bin/clang-20", lld="/usr/bin/ld.lld-20",
          objcopy="/usr/lib/llvm-20/bin/llvm-objcopy", timeout_scans=20):
    """Compile/link/bind once in a new private directory; return strict report.

    All inputs are local files with frozen copies and hashes. Each subprocess
    has a 30-second deadline and no retry. Any failure remains failed with its
    artifacts. Outputs are experimental and are not automatically downloaded.
    """
    output, project, matiec = Path(output_dir).absolute(), Path(project_dir).absolute(), Path(matiec_root).absolute()
    if output.exists() or not output.parent.is_dir():
        raise ValueError("output must be a new directory with an existing parent")
    verified = OpenLinuxBackend(matiec, output / "unused-state").install()
    if not verified["ok"]:
        raise ValueError("pinned MatIEC toolchain is not verified")
    allocation = inspect_allocation(project)
    baseline_path = Path(baseline_bundle).absolute() if baseline_bundle else project / "Temp/stprog.o"
    baseline_data = _read(baseline_path)
    old_bindings = original_bindings(project, baseline_data)
    binding_data = json.loads(_read(io_bindings))
    if binding_data.get("schema") != "plcidf.bess-native-mailbox-bindings.v1":
        raise ValueError("unexpected D binding schema")
    adapter_data = _read(io_adapter)
    if binding_data["adapter"]["sha256"] != _sha(adapter_data):
        raise ValueError("mailbox adapter hash mismatch")
    d_bindings = {}
    for row in binding_data["symbol_bindings"]:
        number = row["d_number"]
        if number not in [*range(100,119), *range(200,212)] or row["name"] != "D" + str(number) or row["st_value"] != 0x00400000 + 16 * number or row["st_info"] != 24:
            raise ValueError("D binding escaped fixed profile")
        d_bindings[row["name"]] = row["st_value"]
    if len(d_bindings) != 31:
        raise ValueError("complete 31 D bindings required")
    snapshots = {Path(source).absolute(): _read(source), Path(io_adapter).absolute(): adapter_data,
                 Path(io_bindings).absolute(): _read(io_bindings), Path(__file__).absolute(): _read(__file__)}
    snapshots.update({project / name: _read(project / name) for name in PROJECT_INPUTS})
    snapshots[baseline_path] = baseline_data
    for tool in (clang, lld, objcopy):
        resolved = Path(tool).resolve(strict=True)
        data = _read(resolved, 256 * 1024 * 1024)
        if data[:4] != b"\x7fELF":
            raise ValueError("native Linux ELF tools required")
        snapshots[resolved] = data
    output.mkdir()
    frozen, generated = output / "inputs", output / "generated"
    frozen.mkdir(); generated.mkdir()
    report = {"schema": SCHEMA, "ok": False, "status": "failed", "commands": [], "outputs": [],
              "created_at_utc": datetime.now(timezone.utc).isoformat(), "output_dir": str(output),
              "device_access": False, "windows_access": False, "source_compiled": False,
              "downloadable": False, "runtime_abi_verified": False, "complete_file_set": False,
              "source_sha256": _sha(snapshots[Path(source).absolute()]), "source_kind": "generated-complete-mailbox-ST",
              "allocation": allocation, "toolchain": verified, "link_mode": "baseline-bundle-renamed-old-MAIN-SBR",
              "task_period_ms_assumed": 5, "task_period_verified": False, "timeout_scans": timeout_scans,
              "entry_names": ["MAIN", "SBR_001"], "uses_vendor_fb_index": False,
              "old_entry_points_called_by_new_MAIN": False,
              "baseline_bundle": _record(baseline_path, "baseline-bundle"),
              "inputs": [_record(path, "mailbox-bindings-report" if path == Path(io_bindings).absolute()
                                 else "mailbox-io-adapter" if path == Path(io_adapter).absolute()
                                 else str(path.relative_to(project)) if path.is_relative_to(project) else path.name) for path in snapshots],
              "source_chain": [], "hardware_execution_verified": False}
    report["host_semantics_verified"] = False

    def run(argv):
        result = subprocess.run(list(map(str, argv)), cwd=output, capture_output=True, text=True, timeout=30, check=False)
        report["commands"].append({"argv": list(map(str, argv)), "returncode": result.returncode,
                                   "stdout": result.stdout, "stderr": result.stderr, "timeout_s": 30})
        if result.returncode:
            raise ValueError("command failed: " + str(argv[0]) + "\n" + result.stderr[-2500:])
        return result.stdout

    try:
        (frozen / "mailbox.st").write_bytes(snapshots[Path(source).absolute()])
        (frozen / "mailbox_io.c").write_bytes(adapter_data)
        (frozen / "adapter.c").write_text(render_adapter(timeout_scans))
        (frozen / "baseline-stprog.o").write_bytes(baseline_data)
        (frozen / "SBR_001.o").write_bytes(snapshots[project / "STTemp/SBR_001.o"])
        run([matiec / "bin/iec2c", "-I", matiec / "lib", "-T", generated, frozen / "mailbox.st"])
        target = [clang, "--target=armv7a-none-eabi", "-mthumb", "-mcpu=cortex-a8", "-mfpu=neon", "-mfloat-abi=softfp",
                  "-ffixed-r9", "-mno-unaligned-access", "-ffreestanding", "-fno-builtin", "-fno-pic", "-fno-math-errno",
                  "-fno-unwind-tables", "-fno-asynchronous-unwind-tables", "-fno-stack-protector", "-O2", "-std=c11",
                  "-fstack-usage", "-Werror=literal-range", "-I", matiec / "lib/C", "-I", generated, "-I", frozen]
        run([*target, "-S", "-emit-llvm", frozen / "adapter.c", "-o", output / "MAIN.ll"])
        run([*target, "-S", "-x", "ir", output / "MAIN.ll", "-o", output / "MAIN.s"])
        assembly = _read(output / "MAIN.s").decode()
        if "vsqrt.f64" not in assembly:
            raise ValueError("expected self-contained VSQRT.F64 implementation")
        run([*target, "-c", "-x", "assembler", output / "MAIN.s", "-o", output / "MAIN.o"])
        main_data = _read(output / "MAIN.o")
        main_info = inspection.parse_elf(main_data)
        expected_und = set(d_bindings) | {"PLCIDF_BESS_STATE", "_HC_LD_DEV_MEM_READ_BITS", "_HC_INTERRUPTFCBYST"}
        if set(main_info["undefined_global_weak"]["names"]) != expected_und:
            raise ValueError("unexpected ARM external symbols: " + repr(main_info["undefined_global_weak"]["names"]))
        if any(row["size"] and row["name"].startswith((".bss", ".data")) for row in main_info["sections"]):
            raise ValueError("new persistent C data allocation is forbidden")
        report["source_compiled"] = True
        report["main_inspection"] = main_info
        report["arm_attributes"] = run(["readelf", "-A", output / "MAIN.o"])
        if "Tag_ABI_PCS_R9_use: Unused" not in report["arm_attributes"] or "Tag_ABI_VFP_args: VFP registers" in report["arm_attributes"]:
            raise ValueError("unexpected ARM AAPCS/R9 attributes")
        run([objcopy, "--redefine-sym", "MAIN=PLCIDF_VENDOR_MAIN_OLD", "--redefine-sym", "SBR_001=PLCIDF_VENDOR_SBR_OLD",
             frozen / "baseline-stprog.o", output / "vendor-bundle.o"])
        run([lld, "-relocatable", output / "MAIN.o", frozen / "SBR_001.o", "-o", output / "stage1.o"])
        run([lld, "-relocatable", output / "stage1.o", output / "vendor-bundle.o", "-o", output / "stage2.o"])
        bindings = {**old_bindings, **d_bindings, "PLCIDF_BESS_STATE": allocation["st_value"]}
        report["binding_reports"] = {}
        for stage, name in (("stage1.o", "stuserprog.o"), ("stage2.o", "stprog.o")):
            data, checked = bind_symbols(_read(output / stage), bindings)
            (output / name).write_bytes(data)
            report["binding_reports"][name] = checked
        for path, data in snapshots.items():
            if _read(path, max(len(data), 1)) != data:
                raise ValueError("input changed during build: " + str(path))
        if not OpenLinuxBackend(matiec, output / "unused-state").install()["ok"]:
            raise ValueError("MatIEC toolchain changed during build")
        report["host_semantics"] = verify_host_semantics(output=output,generated=generated,frozen=frozen,matiec=matiec,run=run,timeout_scans=timeout_scans)
        report["host_semantics_verified"] = report["host_semantics"]["ok"]
        report["source_chain"] = [_record(path, path.name) for path in [frozen / "mailbox.st", frozen / "adapter.c", frozen / "mailbox_io.c",
                                    generated / "POUS.c", generated / "POUS.h", output / "MAIN.ll", output / "MAIN.s"]]
        report["outputs"] = [_record(output / name, role) for name, role in (("MAIN.o", "main-object"), ("stuserprog.o", "stuserprog"), ("stprog.o", "stprog"))]
        report.update(ok=True, status="experimental-linked-bound-candidate")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)
    (output / "build-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "project-dir", "io-adapter", "io-bindings", "matiec-root", "output-dir"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--clang", default="/usr/bin/clang-20")
    parser.add_argument("--baseline-bundle", help="fresh device stprog.o whose existing variable bindings agree with project")
    parser.add_argument("--lld", default="/usr/bin/ld.lld-20")
    parser.add_argument("--objcopy", default="/usr/lib/llvm-20/bin/llvm-objcopy")
    parser.add_argument("--timeout-scans", type=int, default=20)
    args = parser.parse_args(argv)
    try:
        report = build(**vars(args))
    except (OSError, ValueError) as exc:
        report = {"schema": SCHEMA, "ok": False, "status": "rejected", "error": str(exc), "device_access": False, "downloadable": False}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
