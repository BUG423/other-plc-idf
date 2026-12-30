"""Offline D-word evidence, real host execution, and ARM adapter shape checks.

These tests never access a PLC. Vendor objects remain read-only and private;
new D100/D200 binding inference is deliberately separate from physical proof.
"""
import importlib.util
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('bess_native_mailbox_tool', ROOT / 'tools/bess_native_mailbox.py')
MAILBOX = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MAILBOX)


def test_pinned_vendor_d_evidence_is_direct_word_access_and_candidate_stays_unverified():
    report = MAILBOX.audit_vendor_sources()
    assert report['ok'] and not report['physical_verified']
    assert len(report['symbol_bindings']) == 31
    assert [(x['d_symbol_count'], x['machine_id']) for x in report['sources']] == [
        (42, 40), (42, 3), (43, 40), (43, 40)]
    assert report['direct_word_access_excerpt']['read']['instruction'].startswith('ldrsh')
    assert report['direct_word_access_excerpt']['write']['instruction'].startswith('strh')
    assert report['inference']['physical_page_base'] is None
    assert not report['inference']['physical_modbus_D_aliasing_verified']
    by_name = {b['name']: b for b in report['symbol_bindings']}
    assert by_name['D100']['st_value'] == 0x00400640
    assert by_name['D118']['st_value'] == 0x00400760
    assert by_name['D200']['st_value'] == 0x00400c80
    assert by_name['D211']['st_value'] == 0x00400d30
    for binding in by_name.values():
        assert binding['st_info'] == 0x18 and binding['section_index'] == 0
        assert not binding['physical_verified']
        assert (binding['st_value'] >> 19) & 255 == 8
        assert ((binding['st_value'] & 0x7ffff) >> 3) == 2 * binding['d_number']


def test_source_drift_is_rejected_before_a_binding_report(tmp_path):
    base = tmp_path / 'target/easy521/autoshop'
    relative = next(iter(MAILBOX.PINNED))
    target = base / relative
    target.parent.mkdir(parents=True)
    target.write_bytes(b'not the pinned object')
    with pytest.raises(ValueError, match='changed'):
        MAILBOX.audit_vendor_sources(tmp_path)


def test_real_host_adapter_handles_unaligned_words_byte_order_guards_and_invalid_outputs(tmp_path):
    compiler = shutil.which('gcc')
    if not compiler:
        pytest.skip('host GCC required for actual C adapter execution')
    source = MAILBOX.ADAPTER_PATH.read_text()
    # Each extern is attached to an intentionally odd byte address. UBSan must
    # see no false natural uint16/float alignment promises on these PLC words.
    aliases = '\n'.join(
        f'__asm__(".globl D{d}\\n.set D{d}, storage+{2 * i + 1}");'
        for i, d in enumerate((*MAILBOX.INPUT_D, *MAILBOX.OUTPUT_D)))
    harness = source + '''
#include <assert.h>
#include <string.h>
unsigned char storage[64] __attribute__((aligned(16)));
''' + aliases + '''
static void put(unsigned i, uint16_t value) {
    storage[2*i+1]=(unsigned char)value;
    storage[2*i+2]=(unsigned char)(value>>8);
}
static uint16_t get(unsigned i) {
    return (uint16_t)(storage[2*i+1] | ((uint16_t)storage[2*i+2]<<8));
}
int main(void) {
    memset(storage,0xcc,sizeof(storage));
    const uint16_t input[19]={0,7,5,0x3f80,0,0xbf99,0x999a,
        0x3e4c,0xcccd,0x3f8c,0xcccd,0x3f19,0x999a,0,0,0,0,0,7};
    for (unsigned i=0;i<19;++i) put(i,input[i]);
    uint16_t observed[19]={0};
    assert(bess_mailbox_read(observed)==1);
    assert(memcmp(observed,input,sizeof(input))==0);
    assert(bess_mailbox_u32(observed+5)==0xbf99999aU);
    assert(bess_mailbox_real32(observed+5)<-1.199f);
    assert(bess_mailbox_real32(observed+5)>-1.201f);
    put(18,8);
    assert(bess_mailbox_read(observed)==0);
    assert(observed[0]==0 && observed[1]==0 && observed[17]==0 && observed[18]==0);
    put(18,7);put(2,8);
    assert(bess_mailbox_read(observed)==0);
    const uint16_t output[12]={0,10,0,7,3,0xbe4c,0xcccd,0,0,3,0,10};
    assert(bess_mailbox_write(output)==1);
    for (unsigned i=0;i<12;++i) assert(get(19+i)==output[i]);
    unsigned char old[64];memcpy(old,storage,sizeof(old));
    uint16_t invalid[12];memcpy(invalid,output,sizeof(invalid));
    invalid[11]=11;
    assert(bess_mailbox_write(invalid)==0 && memcmp(old,storage,sizeof(old))==0);
    memcpy(invalid,output,sizeof(invalid));invalid[5]=0x7fc0;invalid[6]=0;
    assert(bess_mailbox_write(invalid)==0 && memcmp(old,storage,sizeof(old))==0);
    memcpy(invalid,output,sizeof(invalid));invalid[5]=0x3f80;invalid[6]=0;
    assert(bess_mailbox_write(invalid)==0 && memcmp(old,storage,sizeof(old))==0);
    assert(storage[0]==0xcc && storage[63]==0xcc);
    return 0;
}
'''
    path = tmp_path / 'adapter-test.c'
    path.write_text(harness)
    subprocess.run([compiler, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                    '-fsanitize=undefined', '-fno-sanitize-recover=all',
                    str(path), '-o', str(tmp_path / 'adapter-test')],
                   check=True, capture_output=True, timeout=20)
    subprocess.run([str(tmp_path / 'adapter-test')], check=True,
                   capture_output=True, timeout=5)


def test_real_arm_object_has_only_expected_D_undefined_and_byte_external_accesses(tmp_path):
    clang = shutil.which('clang-20') or shutil.which('clang')
    if not clang:
        pytest.skip('native Clang ARM backend required')
    flags = [clang, '--target=armv7-none-eabi', '-mcpu=cortex-a8', '-mthumb',
             '-mfloat-abi=softfp', '-mfpu=vfpv3', '-ffixed-r9', '-mno-movt',
             '-mno-unaligned-access', '-ffreestanding', '-fno-common', '-O2']
    assembly, obj = tmp_path / 'mailbox.s', tmp_path / 'mailbox.o'
    subprocess.run([*flags, '-S', str(MAILBOX.ADAPTER_PATH), '-o', str(assembly)],
                   check=True, capture_output=True, timeout=20)
    subprocess.run([*flags, '-c', str(MAILBOX.ADAPTER_PATH), '-o', str(obj)],
                   check=True, capture_output=True, timeout=20)
    symbols = MAILBOX.symbols(obj.read_bytes())
    actual_undefined = {name for name, symbol in symbols.items() if symbol['section_index'] == 0}
    expected = {f'D{d}' for d in (*MAILBOX.INPUT_D, *MAILBOX.OUTPUT_D)}
    assert actual_undefined == expected
    assert {name for name, symbol in symbols.items() if symbol['section_index'] != 0} == {
        'bess_mailbox_read', 'bess_mailbox_write'}
    parsed = MAILBOX._parse(obj.read_bytes())
    assert all(s['size']==0 for s in parsed['sections'] if s['name'] in ('.bss','.data','.rodata'))
    assert set(parsed['relocations']['types']) == {'R_ARM_ABS32','R_ARM_PREL31'}
    asm = assembly.read_text()
    read, write = asm.split('bess_mailbox_write:', 1)
    assert len(re.findall(r'\bldrb(?:\.w)?\b', read)) == 46
    assert len(re.findall(r'\bstrb(?:\.w)?\b', write)) == 24
    # Wide accesses in read are only destination words or spills, not externs.
    for match in re.finditer(r'^\s*(ldrh|strh|vldr|vstr|ldr|str)(?:\.w)?\s+[^\n]+\[([^\]]+)\]', read, re.M):
        assert match[2].split(',')[0].strip() in {'r0','sp','pc'}, match[0]
    # All external output stores are STRB; wider stores are stack spills only.
    for match in re.finditer(r'^\s*(strh|vstr|str)(?:\.w)?\s+[^\n]+\[([^\]]+)\]', write, re.M):
        assert match[2].split(',')[0].strip() == 'sp', match[0]
    assert re.search(r'\.eabi_attribute\s+14,\s*3', asm)
