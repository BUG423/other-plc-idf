#!/usr/bin/env python3
"""Audit observed vendor D bindings and describe the new BESS D mailbox.

Linux/offline only: reads four pinned historical objects (three ARM and one i386 simulator), checks 42/43
D-word symbols against direct-variable bindings, and emits 31 NEW experimental
bindings for the C adapter. No vendor executable, device, network or firmware
operation exists. Exact D100/200 operands are inferred from the observed D500..
D628 samples and report40's reference loader; physical acceptance remains false.

Source objects are read only. They and complete disassembly must not be copied
to public reports. The output contains hashes, symbol metadata and a tiny code
excerpt showing the directly observed word-access shape, not full vendor code.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import struct

ROOT = Path(__file__).resolve().parents[1]
ADAPTER_PATH = Path(__file__).with_suffix('.c')
SCHEMA = 'plcidf.bess-native-mailbox-bindings.v1'
PINNED = {
    'BESS_E521_TEST/STTemp/MAIN.o': '36e504d00a812c07e9f62a6233c9848e5d9cd1570b6e96cdd9fcb2b7e8ac12f3',
    'BESS_E521_TEST/Temp/stuserprog.o': 'd589d5318d7a227aba5b38d860f40ff91f138da368e2f3b40191ecb191864067',
    'BESS_E521_BENCH/STTemp/MAIN.o': '397ec09ae914a493af869618f32454f23b5f32819bb1c11a25014037b273e5b4',
    'BESS_E521_BENCH/Temp/stuserprog.o': '71a67240f16773d103976349bd1ef3a5a451c6dcbf30420cb433b705da4971d7',
}
INPUT_D = tuple(range(100, 119))
OUTPUT_D = tuple(range(200, 212))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _parse(data: bytes):
    spec = importlib.util.spec_from_file_location('_bess_elf_inspector', Path(__file__).with_name('inspect_vendor_application.py'))
    inspector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inspector)
    parsed = inspector.parse_elf(data)
    if ((parsed['class_bits'], parsed['endianness'], parsed['type_id']) != (32, 'little', 1)
            or parsed['machine_id'] not in (3, 40)):
        raise ValueError('expected ARM/i386 ELF32 little-endian relocatable object')
    shoff = struct.unpack_from('<I', data, 32)[0]
    shentsize = struct.unpack_from('<H', data, 46)[0]
    if shentsize != 40:
        raise ValueError('unsupported ARM ELF32 section stride')
    for section in parsed['sections']:
        raw = struct.unpack_from('<10I', data, shoff + section['index'] * shentsize)
        section['link'], section['entry_size'] = raw[6], raw[9]
    return parsed


def symbols(data: bytes) -> dict[str, dict]:
    """Read ARM/i386 ELF32 symtab fields; return name->value/info/index/file offset.

    Input is bounded to 32MiB and structurally validated by the existing parser.
    Duplicate global names, missing symtab or unsupported layouts raise
    ValueError. No mutation, external process or device side effects occur.
    """
    if len(data) > 32 * 1024 * 1024:
        raise ValueError('ARM object exceeds 32MiB')
    parsed = _parse(data)
    tables = [s for s in parsed['sections'] if s['type'] == 2]
    if len(tables) != 1 or tables[0]['entry_size'] != 16:
        raise ValueError('expected one 16-byte-entry symbol table')
    table = tables[0]
    string_section = parsed['sections'][table['link']]
    strings = data[string_section['offset']:string_section['offset'] + string_section['size']]
    result = {}
    for offset in range(table['offset'], table['offset'] + table['size'], 16):
        name_offset, value, size, info, other, section = struct.unpack_from('<IIIBBH', data, offset)
        name = strings[name_offset:strings.index(b'\0', name_offset)].decode('utf-8')
        if not name or info >> 4 not in (1, 2):
            continue
        if name in result:
            raise ValueError('duplicate global symbol: ' + name)
        result[name] = {'value': value, 'info': info, 'section_index': section,
                        'size': size, 'symbol_file_offset': offset}
    return result


def candidate_bindings() -> list[dict]:
    """Return 31 derived D bindings, explicitly not physical ABI verification.

    Each st_value is an encoded bit address for vendor type8 UND resolution,
    not an absolute RAM pointer. D*16 arithmetic follows all observed samples;
    extending it to these new addresses is a declared experimental inference.
    """
    return [{'name': f'D{d}', 'd_number': d, 'width_bits': 16,
             'direction': 'input' if d in INPUT_D else 'output',
             'st_value': 0x00400000 + 16 * d, 'st_info': 0x18,
             'section_index': 0, 'evidence_scope': 'derived-new-experiment-address',
             'physical_verified': False} for d in (*INPUT_D, *OUTPUT_D)]


def audit_vendor_sources(repo_root: str | Path = ROOT) -> dict:
    """Check pinned TEST/BENCH objects and return a public metadata-only report.

    The four original files are read without mutation. Raises OSError/ValueError
    on drift, structural mismatch, missing operands or changed access bytes.
    This audit does not prove the objects' historical source compilation or
    compatibility with today's target. No new object or binary is generated.
    """
    root = Path(repo_root).resolve()
    sources, observed = [], []
    for relative, digest in PINNED.items():
        path = root / 'target/easy521/autoshop' / relative
        data = path.read_bytes()
        if _sha(data) != digest:
            raise ValueError('pinned vendor D evidence changed: ' + relative)
        machine = _parse(data)['machine_id']
        expected_machine = 3 if relative == 'BESS_E521_TEST/Temp/stuserprog.o' else 40
        if machine != expected_machine:
            raise ValueError('vendor evidence machine changed')
        selected = {name: value for name, value in symbols(data).items()
                    if name.startswith('D') and name[1:].isdigit()}
        bound = '/Temp/' in relative
        expected_count = 43 if relative.startswith('BESS_E521_BENCH') else 42
        if len(selected) != expected_count:
            raise ValueError('observed D symbol count changed')
        for name, value in selected.items():
            expected = 0x00400000 + int(name[1:]) * 16 if bound else 0
            if (value['value'], value['info'], value['section_index']) != (expected, 0x18 if bound else 0x10, 0):
                raise ValueError('vendor D binding differs: ' + name)
        if bound:
            observed.append({'source': relative, 'bindings': [{'name': name, **value} for name, value in selected.items()]})
        sources.append({'path': str(path), 'sha256': digest, 'bytes': len(data),
                        'kind': 'vendor-bound-ordinary-global' if bound else 'vendor-compiled-POU',
                        'd_symbol_count': len(selected), 'machine_id': machine,
                        'target_scope': 'i386-simulator-only' if machine == 3 else 'ARM-object'})
    bench_path = root / 'target/easy521/autoshop/BESS_E521_BENCH/STTemp/MAIN.o'
    bench = bench_path.read_bytes()
    text = next(s for s in _parse(bench)['sections'] if s['name'] == '.text')
    code = bench[text['offset']:text['offset'] + text['size']]
    if code[0x38:0x3c].hex() != 'b6f90010' or code[0x7c:0x7e].hex() != '3180':
        raise ValueError('observed D523 word-access instruction excerpt changed')
    return {
        'schema': SCHEMA, 'ok': True, 'scope': 'offline-symbol-evidence-and-new-binding-candidate',
        'physical_verified': False, 'sources': sources, 'observed_d_bindings': observed,
        'direct_word_access_excerpt': {
            'source': str(bench_path), 'symbol': 'D523',
            'read': {'text_offset': 0x38, 'bytes_hex': 'b6f90010', 'instruction': 'ldrsh.w r1,[r6]'},
            'write': {'text_offset': 0x7c, 'bytes_hex': '3180', 'instruction': 'strh r1,[r6]'},
            'address_relocations': [{'text_offset': 0x28, 'type': 'R_ARM_THM_MOVW_ABS_NC', 'symbol': 'D523'},
                                    {'text_offset': 0x30, 'type': 'R_ARM_THM_MOVT_ABS', 'symbol': 'D523'}]},
        'inference': {
            'encoded_operand_formula': '0x00400000 + 16 * D_number',
            'observed_d_numbers': sorted({int(v['name'][1:]) for item in observed for v in item['bindings']}),
            'reference_loader': 'docs/research/firmware/40-unaligned-external-memory-2026-10-19.md',
            'reference_resolution': 'type8 UND: page=(st_value>>19)&255, byte_offset=(st_value&0x7ffff)>>3',
            'candidate_page': 8, 'encoded_operand_is_pointer': False,
            'general_D_range_verified': False, 'physical_page_base': None,
            'physical_modbus_D_aliasing_verified': False},
        'adapter': {'path': str(ADAPTER_PATH), 'sha256': _sha(ADAPTER_PATH.read_bytes()),
                    'api': ['int bess_mailbox_read(uint16_t out[19])', 'int bess_mailbox_write(const uint16_t in[12])'],
                    'input': {'d_start': 100, 'word_count': 19}, 'output': {'d_start': 200, 'word_count': 12},
                    'multiword_order': 'high-word-first', 'native_D_word_storage': 'little-endian ARM numeric uint16',
                    'required_compiler_flags': ['-mno-unaligned-access', '-ffixed-r9'],
                    'access_alignment_bytes': 1, 'interrupt_hook': 'owned by caller MAIN'},
        'symbol_bindings': candidate_bindings(),
        'limitations': ['New D100/D200 mailbox is not established on any current PLC by this audit.',
                        'Direct volatile D stores cannot report vendor bus, force or persistence errors.',
                        'Atomic snapshots and concurrent Ethernet-server write order require actual target evidence.',
                        'No helper ABI is generalized from report34 bit operands.'],
    }


def main(argv=None) -> int:
    """Write/print offline audit JSON; return0, or raise on evidence drift."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo-root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    report = audit_vendor_sources(args.repo_root)
    text = json.dumps(report, indent=2, ensure_ascii=False) + '\n'
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding='utf-8')
    print(text, end='')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
