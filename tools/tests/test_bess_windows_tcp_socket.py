"""Host subprocess mocks only: no Windows child, TCP, simulator or USB I/O."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('bess_windows_tcp_socket',
    ROOT / 'tools/bess_windows_tcp_socket.py')
transport = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(transport)
from plc_idf.bess.modbus import Endpoint, encode_values  # noqa: E402


CHILD = r'''
import json,sys,struct,time
scenario=sys.argv[1]
for line in sys.stdin:
 m=json.loads(line);i=m['id']
 if m['op']=='connect':
  if scenario=='connect-error':
   print(json.dumps({'id':i,'ok':False,'error':'Connection refused','native_error_code':10061,'send_started':False}),flush=True);break
  r={'id':i,'ok':True,'local_endpoint':'192.168.5.10:50000','remote_endpoint':'192.168.5.13:502'}
  if scenario=='wrong-local':r['local_endpoint']='198.18.0.1:50000'
  print(json.dumps(r),flush=True);continue
 p=bytes.fromhex(m['hex']);tid,proto,n,unit=struct.unpack('>HHHB',p[:7]);fc=p[7]
 if scenario=='timeout':time.sleep(2);break
 if scenario=='eof':break
 if scenario=='line-overflow':print('x'*5000,flush=True);break
 if scenario=='write-error':
  print(json.dumps({'id':i,'ok':False,'error':'ACK missing','send_started':True}),flush=True);break
 if fc==3:
  address,count=struct.unpack('>HH',p[8:12])
  values=struct.pack('>7d',.94,.5,.2,.5,0,0,0) if address==0 else bytes(count*2)
  body=bytes([3,len(values)])+values
 else:body=p[7:12]
 if scenario=='exception':body=bytes([fc|128,4])
 if scenario=='wrong-function':body=bytes([4])+body[1:]
 if scenario=='bad-ack' and fc==16:body=bytes([16,0,31,0,4])
 frame=struct.pack('>HHHB',tid+(scenario=='wrong-tid'),int(scenario=='wrong-protocol'),len(body)+1,unit+(scenario=='wrong-unit'))+body
 if scenario=='truncated':frame=frame[:-1]
 r={'id':i+int(scenario=='wrong-ipc-id'),'ok':True,'response_hex':frame.hex(),'send_started':True}
 if scenario=='bad-status':r['ok']=1
 if scenario=='bad-hex':r['response_hex']='z'*16
 print(json.dumps(r),flush=True)
'''


class Launcher:
    def __init__(self, scenario='normal'):
        self.scenario = scenario
        self.calls = []
        self.children = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        p = subprocess.Popen([sys.executable, '-u', '-c', CHILD, self.scenario], **kwargs)
        self.children.append(p)
        return p


def session(scenario='normal', *, execute=True, timeout=2., max_requests=64):
    launcher = Launcher(scenario)
    record = {'connection': {'attempts': 0, 'established': False}, 'packets': []}
    s = transport.make_session_factory(execute=execute, max_requests=max_requests,
        _popen=launcher)(Endpoint('192.168.5.13', timeout_s=timeout), record)
    return s, launcher, record


def test_preview_never_spawns_or_connects():
    s, launcher, record = session(execute=False)
    assert transport.preview()['network_access'] is False
    with pytest.raises(ValueError, match='preview'):
        s.connect()
    with pytest.raises(ValueError, match='preview'):
        s.read(0, 28)
    s.close(); s.close()
    assert launcher.calls == [] and record['connection']['attempts'] == 0


def test_read_and_sequential_original_write_api_one_child():
    s, launcher, record = session()
    try:
        s.connect()
        assert len(s.read(0, 28)) == 28
        s.write(28, encode_values([.1], 'simulator_binary64'))
        s.write(32, encode_values([.2], 'simulator_binary64'))
        assert len(s.read(28, 8)) == 8
        assert s.transaction == 4 and len(record['packets']) == 8
        assert record['connection'] == {'attempts': 1, 'established': True}
        assert record['windows_tcp']['local_endpoint'] == '192.168.5.10:50000'
        assert len(launcher.calls) == 1
        argv, kwargs = launcher.calls[0]
        assert argv[0] == transport.POWERSHELL
        assert kwargs['stderr'] == subprocess.DEVNULL
        with pytest.raises(ConnectionError, match='one TCP'):
            s.connect()
    finally:
        s.close(); s.close()
    assert launcher.children[0].poll() is not None


def test_combined_p_q_original_session_ack():
    s, _, _ = session()
    try:
        s.connect(); s.write(28, encode_values([-.2,.4], 'simulator_binary64'))
    finally:
        s.close()


@pytest.mark.parametrize('scenario', ['wrong-tid','wrong-unit','wrong-protocol',
    'wrong-function','truncated','exception','wrong-ipc-id','bad-status','bad-hex',
    'line-overflow','eof'])
def test_bad_reply_is_terminal_no_reconnect_or_replay(scenario):
    s, launcher, record = session(scenario)
    s.connect()
    with pytest.raises((ValueError, OSError)):
        s.read(0, 28)
    before = len(launcher.calls)
    with pytest.raises((ValueError, OSError)):
        s.read(0, 28)
    with pytest.raises(ConnectionError):
        s.connect()
    s.close()
    assert len(launcher.calls) == before == 1
    assert record['connection']['attempts'] == 1
    assert launcher.children[0].poll() is not None


def test_ack_validation_is_the_actual_original_session():
    s, launcher, _ = session('bad-ack')
    try:
        s.connect()
        with pytest.raises(ValueError, match='acknowledgment'):
            s.write(28, encode_values([.1], 'simulator_binary64'))
        assert launcher.children[0].poll() is not None
        with pytest.raises(ConnectionError):
            s.write(32, encode_values([.2], 'simulator_binary64'))
    finally:
        s.close()
    assert len(launcher.calls) == 1


def test_child_error_after_send_remains_evidence_not_retry():
    s, launcher, record = session('write-error')
    s.connect()
    with pytest.raises(OSError, match='ACK missing'):
        s.write(28, encode_values([.1], 'simulator_binary64'))
    assert record['windows_tcp']['last_error']['send_started'] is True
    assert record['packets'][0]['direction'] == 'send-attempt'
    assert len(record['packets']) == 1 and len(launcher.calls) == 1
    assert launcher.children[0].poll() is not None


def test_parent_total_deadline_bounds_child_and_cleanup():
    s, launcher, record = session('timeout')
    s.connect()
    s.deadline = time.monotonic() + .08  # Same injection used by live workflow.
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        s.write(28, encode_values([.1], 'simulator_binary64'))
    assert time.monotonic()-started < 1.
    assert len(launcher.calls) == 1 and len(record['packets']) == 1
    assert launcher.children[0].poll() is not None


def test_connection_error_retains_native_code():
    s, launcher, record = session('connect-error')
    with pytest.raises(OSError, match='refused'):
        s.connect()
    assert record['windows_tcp']['last_error']['native_error_code'] == 10061
    assert not record['connection']['established'] and len(launcher.calls) == 1


def test_source_bind_readback_cannot_be_tun_address():
    s, launcher, _ = session('wrong-local')
    with pytest.raises(ValueError, match='endpoint readback'):
        s.connect()
    assert launcher.children[0].poll() is not None


@pytest.mark.parametrize('endpoint', [Endpoint('192.168.5.135'),
    Endpoint('192.168.5.13',port=1502), Endpoint('192.168.5.13',unit_id=2),
    Endpoint('192.168.5.13',protocol='easy521_real32_candidate')])
def test_foreign_endpoint_rejected_before_process(endpoint):
    launcher = Launcher()
    with pytest.raises(ValueError, match='fixed'):
        transport.make_session_factory(execute=True, _popen=launcher)(endpoint, {})
    assert launcher.calls == []


def test_request_allowlist_and_explicit_count_limit():
    s, launcher, record = session(max_requests=1)
    try:
        s.connect()
        with pytest.raises(ValueError, match='outside'):
            s.read(100, 1)
        assert record['packets'] == []
        s.read(0, 28)
        with pytest.raises(ValueError, match='budget'):
            s.read(0, 28)
        assert len(launcher.calls) == 1 and s.transaction == 1
    finally:
        s.close()


@pytest.mark.parametrize('kwargs', [{'execute':1},{'max_requests':True},
    {'max_requests':0},{'max_requests':1025}])
def test_factory_invalid_flags_have_no_side_effects(kwargs):
    with pytest.raises(ValueError):
        transport.make_session_factory(**kwargs)


def test_fixed_powershell_has_no_listener_or_global_changes():
    script = transport.POWERSHELL_SCRIPT
    assert "Bind([System.Net.IPEndPoint]::new([System.Net.IPAddress]::Parse('192.168.5.10'),0))" in script
    assert "ConnectAsync([System.Net.IPAddress]::Parse('192.168.5.13'),502)" in script
    assert 'Read-Exact 7' in script and 'Read-Exact ($length-1)' in script
    assert not any(x in script for x in ('TcpListener','netsh','New-NetRoute','Set-Net','Start-Process'))
