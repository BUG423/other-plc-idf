#!/usr/bin/env python3
"""Replay saved BESS measurements through original .m, Python and compiled ST.

This is an offline differential experiment. GNU Octave executes the unchanged
MATLAB-function text extracted from the SLX; it is not MathWorks MATLAB or an
execution of the electrical Simulink model. The actual deployed ST source is
compiled by the existing MatIEC and host C compiler, then its control FB is
called directly with the same seven values. No PLC, USB, network, CPU state,
application download, installation or production source mutation occurs here.

Recorded snapshots do not contain every historical scan or the twenty retained
controller states. Fresh and held-history cases are explicit reconstructions;
counterfactual feedback cases are labelled and never passed off as hardware.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'python'))
from tools.test_bess_simulator_live import load_controller

SCHEMA = 'plcidf.bess.recorded-strategy-replay.v1'
NAMES = ('Vpu', 'Pline', 'Qline', 'loading', 'SOC', 'Pess', 'Qess')
OUTPUTS = ('Pcmd', 'Qcmd', 'mode', 'sVP', 'sVQ', 'kP', 'kQ', 'confidence')
STATE_FIELDS = ('XLOW', 'IRECOVERCOUNT', 'IDIRECTION', 'IUVCOUNT', 'XQLATCHED',
                'RANCHORV', 'RANCHORPLINE', 'RANCHORQLINE', 'RANCHORPESS', 'RANCHORQESS',
                'IESTIMATORCOUNT', 'RSVP', 'RSVQ', 'RKP', 'RKQ', 'RCVP', 'RCVQ',
                'RCKP', 'RCKQ', 'XINITIALIZED')
FB_OUTPUTS = ('RPCMD', 'RQCMD', 'IMODE', 'RSENSVP', 'RSENSVQ',
              'RINFLUENCEP', 'RINFLUENCEQ', 'RCONFIDENCE')
DEFAULT_RUN = ROOT / '.plcidf/bess_supervisor/20261202T082915Z-net2-resume'
DEFAULT_MODEL = ROOT / 'models/ieee33_bess_adaptiveys_R2022b.slx'
ST_SOURCE = ROOT / 'application/main.st'
SOC_VALUES = (0., .1, .12, .1201, .3, .6, .8, .9, 1.)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def artifact(path):
    path = Path(path).absolute()
    raw = path.read_bytes()
    return dict(path=str(path), size=len(raw), sha256=sha(raw))


def literal_vector(text, count):
    """Parse only finite numeric MATLAB row-vector literals, never eval code."""
    if not isinstance(text, str) or not re.fullmatch(r'\s*\[[\s0-9eE+.,;-]+\]\s*', text):
        raise ValueError('expected numeric vector literal')
    values = [float(v) for v in re.split(r'[\s,;]+', text.strip()[1:-1].strip())]
    if len(values) != count or not all(math.isfinite(v) for v in values):
        raise ValueError('vector size or finite values differ')
    return values


def model_sources(path):
    """Extract just the two original function texts and explicit model literals."""
    with ZipFile(path) as z:
        out = {}
        for chart, name in ((23, 'control'), (58, 'bess')):
            member = f'simulink/stateflow/chart_{chart}.xml'
            raw = z.read(member)
            node = ET.fromstring(raw)
            scripts = [p.text for p in node.iter('P') if p.get('Name') == 'script']
            if len(scripts) != 1 or not scripts[0].startswith('function '):
                raise ValueError('one original MATLAB function required')
            out[name] = dict(text=scripts[0], member=member, member_sha256=sha(raw),
                             script_sha256=sha(scripts[0].encode()))
        for member, sid, field, key, count in (
            ('simulink/systems/system_518.xml', '597', 'Value', 'parameters', 35),
            ('simulink/systems/system_518.xml', '528', 'InitialCondition', 'initial_state', 20),
            ('simulink/systems/system_534.xml', '603', 'Value', 'bess_parameters', 12),
            ('simulink/systems/system_534.xml', '539', 'InitialCondition', 'bess_initial_state', 3),
        ):
            node = ET.fromstring(z.read(member))
            values = [p.text for block in node.iter('Block') if block.get('SID') == sid
                      for p in block.findall('P') if p.get('Name') == field]
            if len(values) != 1:
                raise ValueError('explicit original parameter/state block missing')
            out[key] = literal_vector(values[0], count)
    return out


def recorded_samples(run):
    """Read exact saved frames; never substitute a user display value for bytes."""
    run = Path(run)
    first = json.loads((run / 'disturbance-latest-four-inputs.json').read_text())
    body = bytes.fromhex(first['latest_valid_frame']['raw_response_body_hex'])
    if len(body) != 58 or body[:2] != b'\x03\x38':
        raise ValueError('complete original seven-value FC03 body missing')
    low = list(struct.unpack('>7d', body[2:]))
    second_path = run / 'second-disturbance-wire-and-measurements.json'
    second = json.loads(second_path.read_text())['measurements']
    recover = [second[k] for k in ('Vpu', 'Pline', 'Qline', 'loading')] + list(second['other_slots'])
    latest_path = run / 'latest-user-disturbance-confirmation.json'
    latest = json.loads(latest_path.read_text())
    measured = latest['measurements']
    later = [measured[k] for k in ('Vpu', 'Pline', 'Qline', 'loading')] + list(measured['other_wire_slots'])
    fault_path = run / 'disturbance-first-io.json'
    io = bytes.fromhex(json.loads(fault_path.read_text())['data_hex'])
    body = io[280:338]
    if body[:2] != b'\x03\x38':
        raise ValueError('saved rejected FC03 body missing')
    fault = list(struct.unpack('>7d', body[2:]))
    return dict(low=low, recovered_voltage=recover, later=later, rejected_transient=fault), [
        artifact(run / 'disturbance-latest-four-inputs.json'), artifact(second_path),
        artifact(latest_path), artifact(fault_path)]


def scenarios(samples):
    low = samples['low']
    changed = lambda soc, q: [*low[:4], soc, 0., q]
    return [
        dict(name='recorded_low_zero_feedback', kind='recorded-snapshot-held', frames=[low] * 80),
        dict(name='recorded_recovery_fresh_state', kind='history-sensitivity',
             frames=[samples['recovered_voltage']] * 40),
        dict(name='recorded_low_then_recovery', kind='reconstructed-held-history',
             frames=[low] * 40 + [samples['recovered_voltage']] * 40 + [samples['later']] * 40),
        dict(name='restore_SOC_only', kind='counterfactual-not-hardware', frames=[changed(.6, 0.)] * 80),
        dict(name='restore_Q_feedback_only', kind='counterfactual-not-hardware', frames=[changed(0., .4)] * 80),
        dict(name='restore_SOC_and_Q_feedback', kind='counterfactual-not-hardware', frames=[changed(.6, .4)] * 80),
        dict(name='rejected_transient_raw_core', kind='raw-core-outside-PLC-input-guard',
             frames=[samples['rejected_transient']] * 1),
    ]


def python_rows(control, parameters, initial_state, frames):
    state, rows = initial_state.copy(), []
    for values in frames:
        result = control(*values, state.copy(), parameters.copy())
        p, q, mode, state, svp, svq, kp, kq, confidence = result
        rows.append([p, q, mode, svp, svq, kp, kq, confidence, *state])
    return rows


def _csv_rows(path):
    rows = [[float(v) for v in line.split(',')] for line in Path(path).read_text().splitlines() if line.strip()]
    if any(len(row) != 28 or not all(math.isfinite(x) for x in row) for row in rows):
        raise ValueError('runtime output must have28 finite output/state fields')
    return rows


def _matrix(rows):
    return '[' + ';'.join(' '.join(format(v, '.17g') for v in row) for row in rows) + ']'


def _quote(path):
    return "'" + str(path).replace("'", "''") + "'"


def plc_observation_comparisons(run_dir, results_dir):
    """Compare measured TX values with replay at explicitly assumed history.

    Input and output snapshots were not atomically captured, and the complete
    historical state is unavailable. These checks establish consistency with
    saved nearby observations, not exact reconstruction of every PLC scan.
    """
    run_dir, results_dir = Path(run_dir), Path(results_dir)
    low = json.loads((run_dir / 'disturbance-q-command-wire.json').read_text())['q_write']
    middle = json.loads((run_dir / 'second-disturbance-wire-and-measurements.json').read_text())['q_write']
    late = json.loads((run_dir / 'latest-user-disturbance-confirmation.json').read_text())
    history_m = _csv_rows(results_dir / 'recorded_low_then_recovery-octave.csv')
    history_st = _csv_rows(results_dir / 'recorded_low_then_recovery-st.csv')
    checks = []
    for name, scan, observed in (('low-voltage-Q04', 40, low['value_binary64']),
                                 ('held-low-mode-Q022', 80, middle['qcmd']),
                                 ('later-Q025', 120, late['q_write']['Qcmd'])):
        want, actual = history_m[scan - 1][1], history_st[scan - 1][1]
        checks.append(dict(name=name, replay_scan=scan, recorded_PLC_TX_Qcmd=observed,
                           original_m_Qcmd=want, compiled_ST_Qcmd=actual,
                           absolute_ST_vs_observed_error=abs(actual - observed),
                           consistent_with_recorded_value=math.isclose(actual, observed, rel_tol=1e-5, abs_tol=1e-5),
                           scope='low-mode prefix and held-snapshot reconstruction; nearby saved input/TX snapshots, not synchronized full trajectory'))
    return checks


def collect_saved_frames(archive_root, *, day='20261202'):
    """Collect complete saved FC03 bodies/frames and fixed D300 images.

    Only immediate JSON records in that day's run directories are inspected;
    compiler fixtures, generated reports and SDK research subdirectories are
    excluded. Identical56-byte payloads are deduplicated with all origins kept.
    Partial RX-buffer tails are never decoded as a complete measurement frame.
    A complete memory image may still be zero/uninitialized or out of range;
    those are retained and labelled, not promoted to valid live measurements.
    """
    if not re.fullmatch(r'\d{8}', day):
        raise ValueError('day must be an explicit YYYYMMDD string')
    files = sorted(p for directory in Path(archive_root).glob(day + '*') if directory.is_dir()
                   for p in directory.glob('*.json'))
    found, parsed, failed = {}, 0, []
    bounds = ((.5, 1.5), (-2.5, 2.5), (-2.5, 2.5), (0, 2), (0, 1), (-1, 1), (-1, 1))

    def add(payload, path, location, kind):
        values = list(struct.unpack('>7d', payload))
        if not all(math.isfinite(x) for x in values):
            return
        key = payload.hex()
        if key not in found:
            found[key] = dict(id='frame_' + sha(payload)[:16], values=values,
                              payload_hex=key, inside_current_PLC_guard=all(
                                  lo <= v <= hi for v, (lo, hi) in zip(values, bounds)),
                              all_zero_image=all(v == 0 for v in values), origins=[])
        found[key]['origins'].append(dict(path=str(path), json_location=location, kind=kind))

    def visit(value, path, location='$', depth=0):
        if depth > 64:
            raise ValueError('saved JSON nesting exceeds bounded inspection')
        if isinstance(value, dict):
            if value.get('ok') and value.get('read_profile') == 'bess-client-io':
                raw = bytes.fromhex(value.get('data_hex', ''))
                if len(raw) == 344 and raw[280:282] == b'\x03\x38':
                    add(raw[282:338], path, location, 'USB-complete-FC03-body')
            if value.get('ok') and value.get('read_profile') == 'simulator-read-image':
                raw = bytes.fromhex(value.get('data_hex', ''))
                if len(raw) == 56:
                    add(struct.pack('>28H', *struct.unpack('<28H', raw)), path, location,
                        'USB-D300-image-not-proof-of-source-freshness')
            for key, item in value.items():
                if key in ('response_hex', 'hex', 'raw_response_body_hex') and isinstance(item, str):
                    try:
                        raw = bytes.fromhex(item)
                    except ValueError:
                        raw = b''
                    if len(raw) == 65 and raw[2:4] == b'\0\0' and raw[4:9] == b'\0\x3b\x01\x03\x38':
                        add(raw[9:], path, location + '.' + key, 'complete-Modbus-TCP-FC03-response')
                    if key == 'raw_response_body_hex' and len(raw) == 58 and raw[:2] == b'\x03\x38':
                        add(raw[2:], path, location + '.' + key, 'saved-complete-FC03-body')
                visit(item, path, location + '.' + key, depth + 1)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, path, f'{location}[{index}]', depth + 1)
        elif isinstance(value, str) and len(value) <= 2 * 1024 * 1024 and value.lstrip().startswith(('{', '[')):
            # Some real Windows probe JSON is nested in a stdout string.
            try:
                nested = json.loads(value)
            except ValueError:
                return
            visit(nested, path, location + '.decoded_JSON_string', depth + 1)

    for path in files:
        try:
            if path.stat().st_size > 32 * 1024 * 1024:
                raise ValueError('saved JSON larger than32MiB inspection bound')
            value = json.loads(path.read_text(encoding='utf-8-sig'))
            visit(value, path); parsed += 1
        except (OSError, UnicodeError, ValueError) as exc:
            failed.append(dict(path=str(path), reason=str(exc)))
    used = sorted({origin['path'] for frame in found.values() for origin in frame['origins']})
    return dict(day=day, scanned_json_files=len(files), parsed_json_files=parsed,
                failed_json=failed, unique_complete_payloads=len(found),
                complete_occurrences=sum(len(f['origins']) for f in found.values()),
                frames=list(found.values()), source_artifacts=[artifact(p) for p in used],
                scope='all complete supported encodings in immediate dated run JSON; not a complete chronological per-scan trace')


def run(*, output_dir, model=DEFAULT_MODEL, recorded_run=DEFAULT_RUN,
        matiec_root=Path.home() / '.cache/plcidf/matiec', octave=None):
    """Create a fresh bounded local replay and return source-bound evidence.

    All processes have finite deadlines. Missing Octave/compiler fails rather
    than replacing original .m execution with another Python implementation.
    Sources are snapshotted before work and rechecked after execution. Output
    directory must not exist; no historical/device artifact is overwritten.
    """
    output = Path(output_dir).absolute()
    if output.exists() or not output.parent.is_dir():
        raise ValueError('output_dir must be a new directory under an existing parent')
    octave = octave or shutil.which('octave-cli')
    cc = shutil.which('cc')
    iec = Path(matiec_root) / 'bin/iec2c'
    if not octave or not cc or not iec.is_file():
        raise ValueError('existing GNU Octave CLI, host C compiler and pinned MatIEC required')
    src = model_sources(model)
    control, parameters, initial, py_evidence = load_controller()
    if src['parameters'] != parameters or src['initial_state'] != initial:
        raise ValueError('original SLX and Python parameter/initial-state values differ')
    samples, inputs = recorded_samples(recorded_run)
    cases = scenarios(samples)
    output.mkdir()
    original_st = ST_SOURCE.read_bytes()
    sources = output / 'sources'; sources.mkdir()
    generated = output / 'generated'; generated.mkdir()
    for name in ('control', 'bess'):
        (sources / (name + '.m')).write_text(src[name]['text'])
    (sources / 'main.st').write_bytes(original_st)
    report = dict(schema=SCHEMA, ok=False, created_at_utc=datetime.now(timezone.utc).isoformat(),
                  source=dict(slx=artifact(model), python=py_evidence, st=artifact(ST_SOURCE),
                              control_script_sha256=src['control']['script_sha256'],
                              bess_script_sha256=src['bess']['script_sha256'],
                              parameters=parameters, initial_state=initial,
                              bess_initial_state=src['bess_initial_state']),
                  recorded_inputs=inputs, commands=[], cases=[], device_access=False,
                  network_access=False, matlab_installed_or_executed=False,
                  execution=['unchanged-original-MATLAB-functions-on-GNU-Octave',
                             'original-Python-control-function', 'actual-MatIEC-generated-ST-on-host-C'],
                  full_electrical_model_executed=False, arm_replayed=False,
                  tool_sha256=sha(Path(__file__).read_bytes()),
                  limitations=['No complete historical per-scan input/state trace was recorded.',
                  'Fresh/held cases reconstruct explicitly labelled histories; counterfactual feedback is not hardware.',
                  'Octave function compatibility is not MathWorks MATLAB/Simulink execution certification.',
                  'Seven-slot transport has only four confirmed external measurements; zero tail is not measured SOC/ESS feedback.'])

    def invoke(argv, *, stdin=None):
        p = subprocess.run(list(map(str, argv)), input=stdin, capture_output=True,
                           text=True, timeout=30, cwd=output)
        report['commands'].append(dict(argv=list(map(str, argv)), returncode=p.returncode,
                                       stdout=p.stdout[-6000:], stderr=p.stderr[-6000:]))
        if p.returncode:
            raise RuntimeError('offline runtime failed: ' + str(argv[0]) + '\n' + p.stderr[-2000:])
        return p.stdout

    try:
        # Exactly the original deployed ST, including the unchanged control FB.
        invoke([iec, '-I', Path(matiec_root) / 'lib', '-T', generated, sources / 'main.st'])
        expressions = [f'(double)fb.{field}.value' for field in (*FB_OUTPUTS, *STATE_FIELDS)]
        assignments = '\n'.join(f'fb.R{name.upper()}.value=(REAL)v[{i}];'
                                for i, name in enumerate(NAMES))
        harness = '''#include <stdio.h>\n#include <math.h>\n#include "iec_std_lib.h"\n#include "accessor.h"\n#include "POUS.h"\n#include "POUS.c"\nTIME __CURRENT_TIME;\ndouble iec_lib_sqrt(double v){return sqrt(v);}\nint main(void){\n/* Match native bess_control_init: zero values AND MatIEC force/retain flags. */\nFB_BESS_ADAPTIVESUPERVISOR_EASY521_data__ fb={0};\nFB_BESS_ADAPTIVESUPERVISOR_EASY521_init__(&fb,0);\ndouble v[7];\nwhile(scanf("%lf,%lf,%lf,%lf,%lf,%lf,%lf",&v[0],&v[1],&v[2],&v[3],&v[4],&v[5],&v[6])==7){\nfb.EN.value=1;fb.XENABLE.value=1;fb.XRESET.value=0;fb.XINPUTVALID.value=1;\n'''
        harness += assignments + '\nFB_BESS_ADAPTIVESUPERVISOR_EASY521_body__(&fb);\n'
        harness += 'printf("' + ','.join(['%.17g'] * 28) + '\\n",' + ','.join(expressions) + ');\n}return 0;}\n'
        (output / 'runner.c').write_text(harness)
        binary = output / 'st-control-runner'
        invoke([cc, '-O2', '-std=c11', '-fno-math-errno', '-fsanitize=undefined',
                '-fno-sanitize-recover=all', '-I', generated, '-I', Path(matiec_root) / 'lib/C',
                output / 'runner.c', '-lm', '-o', binary])
        driver = ['addpath(' + _quote(sources) + ');', 'p=' + _matrix([parameters]) + ';']
        for case in cases:
            path = output / (case['name'] + '-inputs.csv')
            path.write_text('\n'.join(','.join(format(x, '.17g') for x in row) for row in case['frames']) + '\n')
            driver += [f"x=dlmread({_quote(path)},',');", 'state=zeros(1,20); y=zeros(rows(x),28);',
                       'for k=1:rows(x)',
                       '[a,b,c,state,d,e,f,g,h]=control(x(k,1),x(k,2),x(k,3),x(k,4),x(k,5),x(k,6),x(k,7),state,p);',
                       'y(k,:)=[a b c d e f g h state];', 'end',
                       f"dlmwrite({_quote(output / (case['name'] + '-octave.csv'))},y,',','precision','%.17g');"]
        # Restore the original plant-state loop as a clearly labelled local
        # counterfactual, while keeping the electrical four-value vector held.
        plant_case = dict(name='original_bess_feedback_counterfactual', kind='original-bess-dynamics-with-held-recorded-grid-not-electrical-model')
        driver += ['bp=' + _matrix([src['bess_parameters']]) + ';',
                   'plant=' + _matrix([src['bess_initial_state']]) + '; state=zeros(1,20);',
                   'grid=' + _matrix([samples['low'][:4]]) + '; x=zeros(160,7); y=zeros(160,28);',
                   'for k=1:160', 'x(k,:)=[grid plant(3) plant(1) plant(2)];',
                   '[a,b,c,state,d,e,f,g,h]=control(x(k,1),x(k,2),x(k,3),x(k,4),x(k,5),x(k,6),x(k,7),state,p);',
                   'y(k,:)=[a b c d e f g h state];', '[plant,plim,qlim]=bess(a,b,plant,bp);', 'end',
                   f"dlmwrite({_quote(output / (plant_case['name'] + '-inputs.csv'))},x,',','precision','%.17g');",
                   f"dlmwrite({_quote(output / (plant_case['name'] + '-octave.csv'))},y,',','precision','%.17g');"]
        driver_path = output / 'run-original-functions.m'; driver_path.write_text('\n'.join(driver) + '\n')
        invoke([octave, '--quiet', '--no-init-file', '--no-history', '--no-gui', driver_path])
        plant_case['frames'] = [[float(v) for v in line.split(',')] for line in
                                (output / (plant_case['name'] + '-inputs.csv')).read_text().splitlines()]
        cases.append(plant_case)
        for case in cases:
            name = case['name']; frames = case['frames']
            matlab = _csv_rows(output / (name + '-octave.csv'))
            python = python_rows(control, parameters, initial, frames)
            st_text = invoke([binary], stdin='\n'.join(','.join(format(x, '.17g') for x in row) for row in frames) + '\n')
            st_path = output / (name + '-st.csv'); st_path.write_text(st_text)
            st = _csv_rows(st_path)
            if len(matlab) != len(frames) or len(st) != len(frames):
                raise ValueError('runtime returned incomplete scenario')
            differences = []; maximum_py = maximum_st = 0.
            for scan, (m, py, actual) in enumerate(zip(matlab, python, st), 1):
                for index, (want, pvalue, svalue) in enumerate(zip(m, py, actual)):
                    maximum_py = max(maximum_py, abs(want - pvalue))
                    maximum_st = max(maximum_st, abs(want - svalue))
                    if not math.isclose(want, pvalue, rel_tol=1e-10, abs_tol=1e-10):
                        differences.append(dict(scan=scan, field=index, engine='python', expected=want, actual=pvalue))
                    if not math.isclose(want, svalue, rel_tol=1e-5, abs_tol=1e-5):
                        differences.append(dict(scan=scan, field=index, engine='compiled-ST', expected=want, actual=svalue))
            report['cases'].append(dict(name=name, kind=case['kind'], scan_count=len(frames),
                numerical_match=not differences, max_python_absolute_error=maximum_py,
                max_real32_st_absolute_error=maximum_st, differences=differences[:20],
                first_nonzero_P_scan=next((i for i, row in enumerate(matlab, 1) if abs(row[0]) > 1e-8), None),
                octave_last=dict(zip(OUTPUTS, matlab[-1][:8])), python_last=dict(zip(OUTPUTS, python[-1][:8])),
                compiled_st_last=dict(zip(OUTPUTS, st[-1][:8])),
                last_controller_state=matlab[-1][8:], input_evidence=artifact(output / (name + '-inputs.csv')),
                octave_output=artifact(output / (name + '-octave.csv')), st_output=artifact(st_path)))
        if ST_SOURCE.read_bytes() != original_st or sha(Path(model).read_bytes()) != report['source']['slx']['sha256']:
            raise ValueError('original source changed during replay')
        if load_controller()[3]['sha256'] != py_evidence['sha256']:
            raise ValueError('original Python source changed during replay')
        report.update(ok=all(c['numerical_match'] for c in report['cases']),
                      status='executed-differential-replay',
                      runtime_artifacts=dict(st_binary=artifact(binary), generated_c=artifact(generated / 'POUS.c'),
                                             octave=artifact(Path(octave).resolve()), matiec=artifact(iec)))
        report['recorded_PLC_Q_comparisons'] = plc_observation_comparisons(recorded_run, output)
        report['ok'] = report['ok'] and all(c['consistent_with_recorded_value']
                                          for c in report['recorded_PLC_Q_comparisons'])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        report.update(status='failed', error=str(exc))
    report['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
    (output / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    return report


def run_soc_sweep(*, output_dir, model=DEFAULT_MODEL, recorded_run=DEFAULT_RUN,
                  matiec_root=Path.home() / '.cache/plcidf/matiec', octave=None,
                  archive_root=ROOT / '.plcidf/bess_supervisor', soc_values=SOC_VALUES):
    """Execute a bounded SOC/feedback sweep without changing original reports.

    Each base sequence starts with fresh controller state. The zero-feedback
    mode holds the requested SOC fixed and sets Pess=Qess=0. The dynamic mode
    sets initial BESS state[0,0,SOC], then executes the ORIGINAL chart58 at
    Ts=.005 after each chart23 call; its n+1 state is used only next scan.
    SOC0/1 are deliberate boundary experiments, not original initial states.
    No electrical-model trajectory or unknown historical scan is fabricated.
    """
    values = tuple(soc_values)
    if (not values or len(values) > 32
            or any(type(x) not in (int, float) or not math.isfinite(x) or not 0 <= x <= 1 for x in values)
            or len(set(values)) != len(values)):
        raise ValueError('soc_values must be distinct finite real values in 0..1')
    output = Path(output_dir).absolute()
    if output.exists() or not output.parent.is_dir():
        raise ValueError('SOC output directory must be fresh')
    output.mkdir()
    baseline = run(output_dir=output / 'baseline', model=model, recorded_run=recorded_run,
                   matiec_root=matiec_root, octave=octave)
    if not baseline['ok']:
        raise ValueError('baseline replay did not pass; see preserved baseline report')
    octave = octave or shutil.which('octave-cli')
    src = model_sources(model)
    control, params, initial, _ = load_controller()
    collected = collect_saved_frames(archive_root)
    samples, _ = recorded_samples(recorded_run)
    base_cases = [dict(name=x['id'], kind='saved-complete-payload-held',
                       source_frame_id=x['id'], inside_current_PLC_guard=x['inside_current_PLC_guard'],
                       grid=[x['values'][:4]] * 80)
                  for x in collected['frames']]
    for case in scenarios(samples):
        base_cases.append(dict(name=case['name'], kind='previous-eight-scenario-grid-sequence',
                               source_frame_id=None,
                               inside_current_PLC_guard=case['kind'] != 'raw-core-outside-PLC-input-guard',
                               grid=[row[:4] for row in case['frames']]))
    base_cases.append(dict(name='original_bess_feedback_counterfactual',
                           kind='previous-eight-scenario-grid-sequence', source_frame_id=None,
                           inside_current_PLC_guard=True, grid=[samples['low'][:4]] * 160))
    report = dict(schema='plcidf.bess.soc-feedback-sweep.v1', ok=False,
                  created_at_utc=datetime.now(timezone.utc).isoformat(),
                  baseline_report=artifact(output / 'baseline/summary.json'),
                  source=baseline['source'], tool_sha256=sha(Path(__file__).read_bytes()),
                  soc_values=list(values), collection=collected,
                  base_sequences=[{k: v for k, v in x.items() if k != 'grid'} | {'scan_count': len(x['grid'])}
                                  for x in base_cases],
                  modes=['fixed-SOC-zero-Pess-Qess', 'original-BESS-dynamics-initial-SOC'],
                  cases=[], commands=[], execution_ok=False, device_access=False, network_access=False,
                  matlab_installed_or_executed=False,
                  full_electrical_model_executed=False,
                  limits=['Each scenario is a reconstruction with fresh controller state, not an unknown historical20-state trajectory.',
                          'Dynamic BESS mode integrates/clamps SOC; sweep number is initial SOC only.',
                          'Recorded outliers and zero/uninitialized images are mathematical raw-core tests and would be rejected by current PLC input guards.',
                          'Octave executes original .m functions, not a MathWorks/Simulink electrical simulation.',
                          'Same seven-value inputs compare controller cores; no claim of equivalent network/actuator timing.'])

    def invoke(argv, stdin=None):
        p = subprocess.run(list(map(str, argv)), input=stdin, text=True, capture_output=True,
                           timeout=30, cwd=output)
        report['commands'].append(dict(argv=list(map(str, argv)), returncode=p.returncode,
                                       stdout=p.stdout[-2000:], stderr=p.stderr[-2000:]))
        if p.returncode:
            raise RuntimeError('SOC replay subprocess failed: ' + str(argv[0]) + '\n' + p.stderr[-1500:])
        return p.stdout

    try:
        for soc in values:
            soc_name = format(soc, '.9g').replace('.', 'p')
            batch = output / ('soc_' + soc_name); batch.mkdir()
            driver = ['addpath(' + _quote(output / 'baseline/sources') + ');',
                      'p=' + _matrix([params]) + ';',
                      'bp=' + _matrix([src['bess_parameters']]) + ';']
            jobs = []
            for base in base_cases:
                for dynamic in (False, True):
                    name = base['name'] + ('_dynamic' if dynamic else '_zero_feedback')
                    grid_path = batch / (name + '-grid.csv')
                    grid_path.write_text('\n'.join(','.join(format(x, '.17g') for x in row)
                                                   for row in base['grid']) + '\n')
                    input_path = batch / (name + '-inputs.csv')
                    m_path = batch / (name + '-octave.csv')
                    plant_path = batch / (name + '-plant-steps.csv')
                    driver += [f"g=dlmread({_quote(grid_path)},','); n=rows(g); x=zeros(n,7); y=zeros(n,28);", 'state=zeros(1,20);']
                    if dynamic:
                        driver += [f'plant=[0 0 {format(soc, ".17g")}]; z=zeros(n,10);']
                    driver += ['for k=1:n']
                    if dynamic:
                        driver += ['old=plant; x(k,:)=[g(k,:) old(3) old(1) old(2)];']
                    else:
                        driver += [f'x(k,:)=[g(k,:) {format(soc, ".17g")} 0 0];']
                    driver += ['[a,b,c,state,d,e,f,h,conf]=control(x(k,1),x(k,2),x(k,3),x(k,4),x(k,5),x(k,6),x(k,7),state,p);',
                               'y(k,:)=[a b c d e f h conf state];']
                    if dynamic:
                        driver += ['[plant,plim,qlim]=bess(a,b,old,bp); z(k,:)=[a b old plant plim qlim];']
                    driver += ['end', f"dlmwrite({_quote(input_path)},x,',','precision','%.17g');",
                               f"dlmwrite({_quote(m_path)},y,',','precision','%.17g');"]
                    if dynamic:
                        driver += [f"dlmwrite({_quote(plant_path)},z,',','precision','%.17g');"]
                    jobs.append((base, dynamic, name, input_path, m_path, plant_path))
            script = batch / 'execute-original-functions.m'
            script.write_text('\n'.join(driver) + '\n')
            invoke([octave, '--quiet', '--no-init-file', '--no-history', '--no-gui', script])
            for base, dynamic, name, input_path, m_path, plant_path in jobs:
                frames = [[float(x) for x in line.split(',')] for line in input_path.read_text().splitlines()]
                m = _csv_rows(m_path)
                py = python_rows(control, params, initial, frames)
                st_path = batch / (name + '-st.csv')
                st_path.write_text(invoke([output / 'baseline/st-control-runner'], input_path.read_text()))
                st = _csv_rows(st_path)
                if not len(m) == len(py) == len(st) == len(frames):
                    raise ValueError('incomplete sweep output')
                max_py = max_st = 0.; differences = []; diff_count = 0
                for scan, (mr, pr, sr) in enumerate(zip(m, py, st), 1):
                    for field, (want, pv, sv) in enumerate(zip(mr, pr, sr)):
                        max_py = max(max_py, abs(want - pv)); max_st = max(max_st, abs(want - sv))
                        for engine, actual, tolerance in (('Python', pv, 1e-10), ('REAL32-ST', sv, 1e-5)):
                            if not math.isclose(want, actual, rel_tol=tolerance, abs_tol=tolerance):
                                diff_count += 1
                                if len(differences) < 12:
                                    differences.append(dict(scan=scan, field=field, engine=engine,
                                                            original_m=want, actual=actual))
                case = dict(base_name=base['name'], base_kind=base['kind'],
                            original_payload_inside_PLC_guard=base['inside_current_PLC_guard'],
                            declared_SOC=soc, mode='original-BESS-dynamics-initial-SOC' if dynamic else 'fixed-SOC-zero-Pess-Qess',
                            scan_count=len(frames), numerical_match=diff_count == 0,
                            mismatch_count=diff_count, differences=differences,
                            max_python_absolute_error=max_py, max_REAL32_ST_absolute_error=max_st,
                            original_m_last=dict(zip(OUTPUTS, m[-1][:8])),
                            compiled_ST_last=dict(zip(OUTPUTS, st[-1][:8])),
                            first_nonzero_P_scan=next((i for i, row in enumerate(m, 1) if abs(row[0]) > 1e-8), None),
                            nonzero_P_calls=sum(abs(row[0]) > 1e-8 for row in m),
                            Pcmd_range=[min(row[0] for row in m), max(row[0] for row in m)],
                            feedback_SOC_first=frames[0][4], feedback_SOC_last=frames[-1][4],
                            inputs=artifact(input_path), original_m_outputs=artifact(m_path),
                            ST_outputs=artifact(st_path))
                if dynamic:
                    last_plant = [float(x) for x in plant_path.read_text().splitlines()[-1].split(',')]
                    case['plant_step_vectors'] = artifact(plant_path)
                    case['plant_step_columns'] = ['Pcmd', 'Qcmd', 'Pold', 'Qold', 'SOCold',
                                                  'Pnext', 'Qnext', 'SOCnext', 'Plim', 'Qlim']
                    case['next_SOC_after_last_call'] = last_plant[7]
                report['cases'].append(case)
        if artifact(ST_SOURCE)['sha256'] != baseline['source']['st']['sha256']:
            raise ValueError('ST source changed during SOC sweep')
        if artifact(model)['sha256'] != baseline['source']['slx']['sha256']:
            raise ValueError('SLX source changed during SOC sweep')
        report.update(execution_ok=True, ok=all(c['numerical_match'] for c in report['cases']),
                      case_count=len(report['cases']), replay_call_count=sum(c['scan_count'] for c in report['cases']),
                      scalar_comparisons_per_pair=28 * sum(c['scan_count'] for c in report['cases']),
                      matching_case_count=sum(c['numerical_match'] for c in report['cases']),
                      status='SOC-feedback-sweep-complete')
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        report.update(status='failed', error=str(exc))
    report['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
    (output / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work-dir', required=True, type=Path)
    parser.add_argument('--model', type=Path, default=DEFAULT_MODEL)
    parser.add_argument('--recorded-run', type=Path, default=DEFAULT_RUN)
    parser.add_argument('--matiec-root', type=Path, default=Path.home() / '.cache/plcidf/matiec')
    parser.add_argument('--octave')
    parser.add_argument('--soc-sweep', action='store_true',
                        help='extend the original eight cases over nine SOC values/two feedback modes')
    parser.add_argument('--archive-root', type=Path, default=ROOT / '.plcidf/bess_supervisor')
    args = vars(parser.parse_args(argv)); args['output_dir'] = args.pop('work_dir')
    try:
        sweep = args.pop('soc_sweep')
        if not sweep:
            args.pop('archive_root')
        report = run_soc_sweep(**args) if sweep else run(**args)
        fields = ('schema', 'ok', 'status', 'error', 'case_count', 'matching_case_count', 'replay_call_count') if sweep else ('schema', 'ok', 'status', 'error', 'cases')
        print(json.dumps({k: report.get(k) for k in fields}, ensure_ascii=False, indent=2))
        return 0 if report['ok'] else 1
    except (OSError, ValueError) as exc:
        print(json.dumps(dict(schema=SCHEMA, ok=False, error=str(exc))))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
