"""Fake child/clock/USB state calls only; supervisor tests touch no devices."""
import hashlib
import json
from pathlib import Path

import pytest
from tools import bess_simulator_supervisor as tool


class Clock:
    value=0.
    def now(self):return self.value
    def sleep(self,n):self.value+=n


def fixture(tmp_path, *, fault='UNKNOWN_LOCKED', reader_fail=False, unknown_stop=False, exit_timeout=False, child_error=False):
    manifest=tmp_path/'manifest.json';manifest.write_text('{"demo":"fresh-session-main"}')
    clock=Clock();children=[];writes=[];reads=[];state=[1]
    class Child:
        def __init__(self,args,**unused):
            self.pid=100+len(children);children.append(self)
            self.stop=Path(args[args.index('--stop-file')+1])
            directory=Path(args[args.index('--output-dir')+1]);directory.mkdir()
            locked=fault if len(children)==1 else 'RX_READ'
            live={'schema':tool.monitor.SCHEMA,'status':'error' if child_error else 'running',
                'requested_linux_device':'001:006','manifest_sha256':hashlib.sha256(manifest.read_bytes()).hexdigest(),
                'monitor_run_id':f'run-{self.pid}','raw_reads':4,'completed_samples':1,
                'latest':{'cpu':{'raw_value':1},'diagnostics':{'engine':{'state':{'name':locked}}}}}
            if fault=='CPU_STOP' and len(children)==1:live['latest']['cpu']['raw_value']=0
            (directory/'live.json').write_text(json.dumps(live))
        def poll(self):return None if exit_timeout or not self.stop.exists() else 0
    def writer(**options):
        assert all(child.poll() is not None for child in children)
        assert options['execute'] and options['linux_device']=='001:006'
        writes.append(options['state']);state[0]=options['state']
        return {'ok':not (unknown_stop and options['state']==0),'release_rc':0,'request_outcome':'unknown' if unknown_stop else 'correlated'}
    def reader(**options):
        reads.append(state[0])
        return {'ok':not reader_fail,'raw_value':state[0],
            'target':{'linux_device':'001:006','vidpid':'0471:a531'}}
    options=dict(execute=True,linux_device='001:006',manifest=manifest,csv_path=tmp_path/'data.csv',
        output_dir=tmp_path/'supervisor',duration_s=4,process_factory=Child,state_writer=writer,
        state_reader=reader,monotonic=clock.now,sleep=clock.sleep)
    return options,children,writes,reads


def test_preview_no_files_or_dependencies(tmp_path):
    r=tool.supervise(output_dir=tmp_path/'never',process_factory=lambda *a,**k:pytest.fail('spawn'))
    assert r['status']=='preview' and r['cpu_write_attempts']==0 and not (tmp_path/'never').exists()


@pytest.mark.parametrize('fault',['FAULT_LOCKED','UNKNOWN_LOCKED','PARTIAL_LOCKED','CPU_STOP'])
def test_confirm_child_exit_before_one_stop_run_then_new_monitor_csv(tmp_path,fault):
    options,children,writes,reads=fixture(tmp_path,fault=fault)
    r=tool.supervise(**options)
    assert r['ok'],r
    assert writes==[0,1] and reads==[0,1] and len(children)==2
    assert r['restart_cycles']==1 and r['cpu_write_attempts']==2
    assert r['monitor_sessions'][0]['monitor_run_id']!=r['monitor_sessions'][1]['monitor_run_id']
    assert not r['historical_unknown_reconciled'] and not r['old_control_frame_replayed']
    assert (options['csv_path']).read_text().startswith('timestamp_shanghai,')
    events=[json.loads(line) for line in (options['output_dir']/'events.jsonl').read_text().splitlines()]
    names=[row['event'] for row in events]
    assert names.index('monitor-exited')<names.index('cpu-write-intent')
    assert all(row['timestamp_utc'] for row in events)


def test_unknown_cpu_write_is_read_reconciled_never_repeated(tmp_path):
    options,children,writes,reads=fixture(tmp_path,unknown_stop=True)
    r=tool.supervise(**options)
    assert r['ok'] and writes==[0,1] and reads==[0,1]
    events=[json.loads(line) for line in (options['output_dir']/'events.jsonl').read_text().splitlines()]
    ack=[e for e in events if e['event']=='cpu-transition-confirmed']
    assert ack[0]['write_acknowledged'] is False


@pytest.mark.parametrize('failure',['reader_fail','exit_timeout','child_error'])
def test_usb_or_child_failure_ends_without_blind_restart(tmp_path,failure):
    options,children,writes,reads=fixture(tmp_path,**{failure:True})
    r=tool.supervise(**options)
    assert not r['ok'] and r['status']=='error'
    assert writes==([0] if failure=='reader_fail' else [])
    assert r['restart_cycles']==0


@pytest.mark.parametrize('duration',[True,0,3601,float('nan')])
def test_duration_is_bounded(duration):
    with pytest.raises(ValueError):tool.supervise(duration_s=duration)
