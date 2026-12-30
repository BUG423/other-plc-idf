#!/usr/bin/env python3
"""Finite, explicitly enabled simulator-demo monitor and CPU restart supervisor.

The existing child monitor stays read-only and appends its unchanged1Hz CSV.
Only this parent may issue one STOP and one RUN per observed fault episode,
after the child exits. This user-authorized DEMO policy requires the deployed
MAIN's fresh-session first-scan behavior; it is not a field-battery policy.
No Modbus socket, strategy calculation, old-command replay, download, magic
write, USB attach/reconnect, or claim of physical PLC power reset is provided.
Old UNKNOWN/PARTIAL remains in each archived monitor/event record.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'python'))
from tools import bess_usb_live_monitor as monitor
from tools import easy521_application_usb as application

SCHEMA = 'plcidf.bess-simulator-supervisor.v1'
LOCKS = {'FAULT_LOCKED', 'UNKNOWN_LOCKED', 'PARTIAL_LOCKED'}


def timestamp():
    """Host UTC wall time for evidence; never a PLC physical clock claim."""
    return datetime.now(timezone.utc).isoformat()


def restart_reason(live):
    """Select explicit fault/STOP; other child errors fail without CPU writes."""
    if live.get('status') == 'error':
        if live.get('partial_sample', {}).get('cpu', {}).get('raw_value') == 0:
            return 'CPU_STOP'
        raise ValueError('read-only monitor failed; no CPU restart on an unverified USB failure')
    sample = live.get('latest', {})
    if sample.get('cpu', {}).get('raw_value') == 0:
        return 'CPU_STOP'
    state = sample.get('diagnostics', {}).get('engine', {}).get('state', {}).get('name')
    return state if state in LOCKS else None


def supervise(*, execute=False, linux_device=None, manifest=None, csv_path=None,
              output_dir=None, duration_s=300, process_factory=None,
              state_writer=None, state_reader=None, monotonic=None, sleep=None):
    """Observe for .1..3600 host seconds; explicit execution enables demo CPU cycles.

    A fresh output directory stores timestamped events and child directories;
    CSV is appended after exact-header validation, or created once if missing.
    Child stop waits8s; no CPU action occurs unless exit is confirmed. State
    writes each happen once, followed by at most5s read-only state polling;
    unknown write evidence is retained even if state is independently observed.
    Read/USB failure ends this run. After RUN confirmation wait2s before a new
    child/run_id. All device calls use an explicit BUS:ADDRESS and1000ms USB
    timeout; no host preparation is attempted. Dependencies enable fake tests.
    """
    if type(execute) is not bool or type(duration_s) not in (int,float) or not math.isfinite(duration_s) or not .1 <= duration_s <= 3600:
        raise ValueError('execute must be boolean; duration-s finite in.1..3600')
    report = {'schema':SCHEMA,'ok':True,'status':'preview','supervisor_run_id':uuid.uuid4().hex,
        'started_utc':timestamp(),'duration_s':duration_s,'linux_device':linux_device,
        'operator_authorized_demo_restart':execute,'physical_power_reset':False,
        'business_writes':0,'downloads':0,'network_access':False,'usb_host_prepare':False,
        'cpu_write_attempts':0,'restart_cycles':0,'monitor_sessions':[],
        'historical_unknown_reconciled':False,'old_control_frame_replayed':False}
    if not execute:
        return report
    if not isinstance(linux_device,str) or re.fullmatch(r'\d{1,3}:\d{1,3}',linux_device) is None:
        raise ValueError('explicit Linux BUS:ADDRESS required')
    application.native._location(linux_device)
    if manifest is None or csv_path is None or output_dir is None:
        raise ValueError('execute requires manifest, csv-path and new output-dir')
    path, source, csv = Path(output_dir), Path(manifest), Path(csv_path)
    if path.exists() or path.is_symlink() or not path.parent.is_dir():
        raise ValueError('output-dir must be fresh under an existing parent')
    raw = source.read_bytes()
    if not 0<len(raw)<=4*1024*1024 or type(json.loads(raw)) is not dict:
        raise ValueError('manifest must be a nonempty bounded JSON object')
    if csv.exists(): monitor.validate_csv_append(csv)
    elif csv.is_symlink() or not csv.parent.is_dir(): raise ValueError('CSV parent must exist and destination must be ordinary')
    clock, pause = monotonic or time.monotonic, sleep or time.sleep
    writer = state_writer or application.set_gcm_native
    reader = state_reader or (lambda **options: application.native.read_fixed(kind='runtime',profile='gcm-state',**options))
    spawn = process_factory or subprocess.Popen
    path.mkdir()
    if not csv.exists(): monitor.initialize_csv(csv)
    report.update(status='running',manifest_path=str(source.resolve()),
        manifest_sha256=hashlib.sha256(raw).hexdigest(),csv_path=str(csv.resolve()),output_dir=str(path.resolve()),
        restart_scope='CPU STOP/RUN only; deployed MAIN starts a fresh session and fresh FC03; no old-Q replay',
        manifest_scope='caller-selected provenance; target application not authenticated')
    started=clock();deadline=started+float(duration_s)
    child=None; child_stop=None; child_log=None
    events=(path/'events.jsonl').open('x',encoding='utf-8')

    def event(kind, **values):
        row={'timestamp_utc':timestamp(),'elapsed_s':max(0,clock()-started),'event':kind,**values}
        events.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+'\n');events.flush()
        monitor.atomic_json(path/'live.json',report)

    def stop_child():
        nonlocal child,child_log
        if child is None:return
        child_stop.touch(exist_ok=True)
        event('monitor-stop-requested',pid=child.pid)
        end=clock()+8
        while child.poll() is None and clock()<end:pause(min(.1,max(0,end-clock())))
        code=child.poll()
        if code is None:
            report['child_exit_unconfirmed_pid']=child.pid
            raise ValueError('monitor exit timed out; no CPU write permitted')
        event('monitor-exited',pid=child.pid,returncode=code)
        child=None
        if child_log is not None:child_log.close();child_log=None

    def cpu_state(state):
        # A separate fixed read resolves state observations, never reissues the
        # preceding write. USB disappearing or unreadable status ends the run.
        result=reader(execute=True,device=linux_device,timeout_ms=1000,detach_kernel_driver=True)
        event('cpu-state-observed',expected=state,result=result)
        target=result.get('target',{})
        if result.get('ok') is not True or result.get('raw_value') not in (0,1) or target.get('vidpid')!='0471:a531' or target.get('linux_device')!=linux_device:
            raise ValueError('CPU state read failed/USB target differs; no write replay')
        return result['raw_value']==state

    def transition(state):
        if clock()>=deadline:raise ValueError('supervisor duration exhausted before CPU transition')
        report['cpu_write_attempts']+=1
        event('cpu-write-intent',state=state,attempt=1,automatic_write_retry=False)
        result=writer(state=state,execute=True,linux_device=linux_device,timeout_ms=1000,
            session_timeout_s=5,detach_kernel_driver=True)
        event('cpu-write-result',state=state,result=result)
        end=min(deadline,clock()+5)
        while True:
            confirmed=cpu_state(state)
            if confirmed:
                if result.get('cleanup_errors') or result.get('release_rc',0)!=0:
                    raise ValueError('CPU writer USB cleanup failed; stop after state observation')
                event('cpu-transition-confirmed',state=state,write_acknowledged=result.get('ok') is True,
                    write_evidence_preserved=True)
                return
            if clock()>=end:raise ValueError('CPU state not confirmed; preceding write is not repeated')
            pause(min(.2,max(0,end-clock())))

    try:
        event('supervisor-started',scope=report['restart_scope'])
        while clock()<deadline and not (path/'STOP').exists():
            if child is None:
                index=len(report['monitor_sessions'])+1
                child_dir=path/f'monitor-{index:04d}';child_stop=path/f'monitor-{index:04d}.stop'
                child_log=(path/f'monitor-{index:04d}.stdout.log').open('xb')
                command=[sys.executable,str(ROOT/'tools/bess_usb_live_monitor.py'),'--execute',
                    '--linux-device',linux_device,'--manifest',str(source.resolve()),'--csv-path',str(csv.resolve()),
                    '--output-dir',str(child_dir.resolve()),'--stop-file',str(child_stop.resolve()),
                    '--duration-s',str(max(.1,deadline-clock())),'--interval-ms','1000','--timeout-ms','1000']
                child=spawn(command,stdout=child_log,stderr=subprocess.STDOUT)
                report['monitor_sessions'].append({'index':index,'directory':str(child_dir),'pid':child.pid,
                    'started_utc':timestamp(),'monitor_run_id':None})
                event('monitor-started',pid=child.pid,directory=str(child_dir))
                seen=None;last_progress=clock()
            live_path=child_dir/'live.json'
            live=None
            if live_path.exists():
                if live_path.stat().st_size>4*1024*1024:raise ValueError('oversized child observation')
                live=json.loads(live_path.read_text())
                if live.get('schema')!=monitor.SCHEMA or live.get('requested_linux_device')!=linux_device or live.get('manifest_sha256')!=report['manifest_sha256']:
                    raise ValueError('child provenance differs from supervisor request')
                report['monitor_sessions'][-1]['monitor_run_id']=live.get('monitor_run_id')
                report['latest_monitor']=live
                progress=(live.get('raw_reads'),live.get('completed_samples'),live.get('status'))
                if progress!=seen:last_progress=clock();seen=progress
                reason=restart_reason(live)
                if reason:
                    event('demo-restart-trigger',reason=reason,prior_monitor=live,
                        prior_unknown_reconciled=False,old_control_frame_replayed=False)
                    stop_child()
                    transition(0);transition(1)
                    report['restart_cycles']+=1
                    event('demo-cpu-cycle-complete',restart_cycles=report['restart_cycles'])
                    pause(min(2,max(0,deadline-clock())))
                    continue
            if child.poll() is not None:
                if live and live.get('status')=='completed' and clock()>=deadline:break
                raise ValueError('read-only monitor exited unexpectedly; no automatic USB recovery')
            if clock()-last_progress>10:raise ValueError('read-only monitor stalled; stop without CPU write')
            monitor.atomic_json(path/'live.json',report)
            pause(min(.2,max(0,deadline-clock())))
        stop_child()
        report['status']='stopped' if (path/'STOP').exists() else 'completed'
    except (Exception,KeyboardInterrupt) as error:
        report.update(ok=False,status='error',error=str(error))
        event('supervisor-error',error=str(error))
        try:stop_child()
        except Exception as cleanup:report['monitor_stop_error']=str(cleanup)
    finally:
        report.update(finished_utc=timestamp(),elapsed_s=max(0,clock()-started))
        event('supervisor-ended',status=report['status'])
        events.close()
        if child_log is not None:child_log.close()
        monitor.atomic_json(path/'live.json',report)
        monitor.new_json(path/'summary.json',report)
    return report


def main(argv=None):
    """Preview by default; explicit execution is simulator-demo authorization."""
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--execute',action='store_true');p.add_argument('--linux-device')
    p.add_argument('--manifest',type=Path);p.add_argument('--csv-path',type=Path)
    p.add_argument('--output-dir',type=Path);p.add_argument('--duration-s',type=float,default=300)
    a=p.parse_args(argv)
    try:r=supervise(**vars(a))
    except (OSError,ValueError) as error:r={'schema':SCHEMA,'ok':False,'status':'failed-arguments','error':str(error)}
    print(json.dumps(r,ensure_ascii=False,allow_nan=False,indent=2));return 0 if r.get('ok') else 1


if __name__=='__main__':raise SystemExit(main())
