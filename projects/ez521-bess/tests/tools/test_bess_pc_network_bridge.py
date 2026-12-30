"""Host bridge boundary tests; no PowerShell/elevation/network mutation."""
from pathlib import Path
import base64
import json
import subprocess

import pytest
from tools import bess_pc_network_bridge as bridge


def receipt(**changes):
    r=dict(schema=bridge.SCHEMA,action='prepare',ok=True,status='configured',request={'connect_address':'172.18.107.122','timeout_s':45},
           result={'ok':True,'status':'configured','token':'a'*32,
                   'created':{'address':True,'proxy':True,'firewall':True}})
    r.update(changes)
    return r


@pytest.mark.parametrize('ip',['127.0.0.1','0.0.0.0','192.168.5.13','192.168.5.88','224.0.0.1','8.8.8.8','169.254.1.1','::1','bad'])
def test_only_private_unicast_target(ip):
    with pytest.raises(ValueError):bridge.plan('prepare',ip)


@pytest.mark.parametrize('timeout',[True,0,-1,91,float('inf'),float('nan'),'45'])
def test_timeout_is_explicit_finite(timeout):
    with pytest.raises(ValueError):bridge.plan('prepare','172.18.107.122',timeout)


def test_preview_is_pure_and_fixed_scope(monkeypatch,tmp_path,capsys):
    monkeypatch.setattr(bridge.subprocess,'run',lambda *a,**k:pytest.fail('preview started process'))
    out=tmp_path/'new'
    assert bridge.main(['prepare','--connect-address','172.18.107.122','--output-dir',str(out)])==0
    r=json.loads(capsys.readouterr().out)
    assert r['status']=='preview' and not r['host_change_possible'] and not out.exists()
    assert r['request']['listen_address']=='192.168.5.13' and r['request']['connect_port']==1502
    assert r['plc_operations']==0


def test_release_rejects_unknown_and_matching_target_drift():
    for status in ('unknown','failed','not-started'):
        r=receipt();r['result']['status']=status
        with pytest.raises(ValueError):bridge.plan('release','172.18.107.122',receipt=r)
    with pytest.raises(ValueError):bridge.plan('release','172.18.107.123',receipt=receipt())
    r=receipt();r['result']['created']['address']=1
    with pytest.raises(ValueError):bridge.plan('release','172.18.107.122',receipt=r)


def test_prepare_rejects_nonlocal_target_before_output_and_elevation(tmp_path):
    calls=[]
    def runner(argv,**kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv,0,stdout='[{"addr_info":[{"local":"172.18.1.2"}]}]',stderr='')
    with pytest.raises(ValueError,match='not assigned'):
        bridge.execute(bridge.plan('prepare','172.18.107.122'),tmp_path/'evidence',runner=runner)
    assert len(calls)==1 and not (tmp_path/'evidence').exists()


def test_one_elevation_and_correlated_success_receipt(tmp_path):
    calls=[]
    def runner(argv,**kw):
        calls.append(argv)
        if argv[0]=='ip':return subprocess.CompletedProcess(argv,0,stdout='[{"addr_info":[{"local":"172.18.107.122"}]}]',stderr='')
        request=json.loads((tmp_path/'evidence/request.json').read_text())
        child=dict(schema=bridge.SCHEMA,action='prepare',ok=True,status='configured',host_change_possible=True,created={'address':True,'proxy':True,'firewall':True},token=request['token'])
        line='RESULT:'+base64.b64encode(json.dumps(child).encode()).decode()
        return subprocess.CompletedProcess(argv,0,stdout=line,stderr='')
    r=bridge.execute(bridge.plan('prepare','172.18.107.122'),tmp_path/'evidence',runner=runner)
    assert r['ok'] and r['status']=='configured' and len(calls)==2
    assert calls[-1][-2]=='-EncodedCommand'
    assert (tmp_path/'evidence/receipt.json').is_file()


def test_timeout_is_unknown_no_retry_and_retains_late_child_location(tmp_path):
    calls=[]
    job='C:\\Users\\u\\AppData\\Local\\Temp\\plcidf-bess-net-abc'
    partial='JOB:'+base64.b64encode(job.encode()).decode()+'\nPID:42\n'
    def runner(argv,**kw):
        calls.append(argv)
        if argv[0]=='ip':return subprocess.CompletedProcess(argv,0,stdout='[{"addr_info":[{"local":"172.18.107.122"}]}]',stderr='')
        raise subprocess.TimeoutExpired(argv,kw['timeout'],output=partial.encode())
    r=bridge.execute(bridge.plan('prepare','172.18.107.122'),tmp_path/'unknown',runner=runner)
    assert not r['ok'] and r['status']=='unknown' and len(calls)==2
    assert r['windows_job_directory']==job and r['child_pid']==42
    with pytest.raises(ValueError):bridge.plan('release','172.18.107.122',receipt=r)


def test_release_allows_owned_old_wsl_address_after_wsl_changes(tmp_path):
    calls=[]
    def runner(argv,**kw):
        calls.append(argv)
        assert argv[0]!= 'ip'
        request=json.loads((tmp_path/'release/request.json').read_text())
        x={'schema':bridge.SCHEMA,'action':'release','token':request['token'],'ok':True,'status':'released','host_change_possible':True}
        return subprocess.CompletedProcess(argv,0,stdout='RESULT:'+base64.b64encode(json.dumps(x).encode()).decode(),stderr='')
    r=bridge.execute(bridge.plan('release','172.18.107.122',receipt=receipt()),tmp_path/'release',runner=runner)
    assert r['ok'] and len(calls)==1


def test_script_scope_and_ownership_are_exact():
    s=bridge.CHILD
    assert 'ActiveStore' in s and '00-E0-4C-1C-47-A0' in s
    assert "-RemoteAddress '192.168.5.88'" in s and '-LocalPort 502' in s
    assert 'Exact-Proxy' in s and 'prior.created' in s
    assert '-DefaultGateway' not in s and 'Set-Dns' not in s and 'usbipd' not in s
    assert 'no inferred release' in s


def test_bootstrap_uses_correct_unc_and_bounded_encoded_command(tmp_path):
    captured=[]
    def runner(argv,**kw):
        if argv[0]=='ip':return subprocess.CompletedProcess(argv,0,stdout='[{"addr_info":[{"local":"172.18.107.122"}]}]',stderr='')
        captured.append(base64.b64decode(argv[-1]).decode('utf-16le'))
        assert len(argv[-1])<32000
        return subprocess.CompletedProcess(argv,1,stdout='',stderr='MOCK')
    bridge.execute(bridge.plan('prepare','172.18.107.122'),tmp_path/'path',runner=runner)
    assert chr(92)*2+'wsl.localhost'+chr(92)+'Ubuntu'+chr(92)+'tmp' in captured[0]
    assert chr(92)*4+'wsl.localhost' not in captured[0]


def test_foreign_child_receipt_remains_unknown(tmp_path):
    def runner(argv,**kw):
        if argv[0]=='ip':return subprocess.CompletedProcess(argv,0,stdout='[{"addr_info":[{"local":"172.18.107.122"}]}]',stderr='')
        x={'schema':bridge.SCHEMA,'action':'prepare','token':'f'*32,'ok':True,'status':'configured'}
        return subprocess.CompletedProcess(argv,0,stdout='RESULT:'+base64.b64encode(json.dumps(x).encode()).decode(),stderr='')
    r=bridge.execute(bridge.plan('prepare','172.18.107.122'),tmp_path/'foreign',runner=runner)
    assert not r['ok'] and r['status']=='unknown' and 'correlation' in r['error']


def inspection_fixture(tmp_path, child=None):
    import hashlib
    folder=tmp_path/'old';folder.mkdir()
    p=folder/'receipt.json'
    r=receipt();r.update(ok=False,status='unknown',token='a'*32)
    p.write_text(json.dumps(r))
    (folder/'helper.ps1').write_text('FIXED MOCK SCRIPT')
    (folder/'request.json').write_text('{}')
    hashes={n:hashlib.sha256((folder/n).read_bytes()).hexdigest() for n in ('helper.ps1','request.json')}
    obs=dict(child_result=child,job_hashes=hashes,ips=[],proxy=[],firewall=None,processes=[],adapter=[{'Name':'Ethernet'}])
    return p,r,obs


def inspect_runner(observed,calls):
    def runner(argv,**kwargs):
        calls.append(argv)
        assert argv[0]==bridge.POWERSHELL
        script=base64.b64decode(argv[-1]).decode('utf-16le')
        assert '-Verb RunAs' not in script and 'portproxy add' not in script
        assert 'New-Net' not in script and 'Remove-Net' not in script
        return subprocess.CompletedProcess(argv,0,stdout=json.dumps(observed),stderr='')
    return runner


def test_inspect_unknown_is_readonly_and_preserves_history(tmp_path):
    p,r,obs=inspection_fixture(tmp_path)
    before=p.read_bytes();calls=[]
    result=bridge.inspect_bridge(p,tmp_path/'inspect',runner=inspect_runner(obs,calls))
    assert result['ok'] and result['read_only'] and result['status']=='unresolved-elevation-or-child'
    assert result['job_input_hashes_match_originals'] and len(calls)==1
    assert p.read_bytes()==before and not result['elevation_requested']
    json.loads((tmp_path/'inspect/reconciliation.json').read_text())


def test_inspect_correlated_success_requires_all_live_resources(tmp_path):
    child=dict(schema=bridge.SCHEMA,action='prepare',token='a'*32,ok=True,status='configured')
    p,r,obs=inspection_fixture(tmp_path,child)
    obs.update(ips=[{'IPAddress':bridge.LISTEN,'PrefixLength':24,'AddressState':4}],
               proxy=[{'listen':bridge.LISTEN,'port':502,'target':'172.18.107.122','target_port':1502}],
               firewall={'enabled':'True','direction':'Inbound','action':'Allow','protocol':'TCP','local_port':'502','local_address':bridge.LISTEN,'remote_address':bridge.PLC,'interface_alias':'Ethernet'})
    result=bridge.inspect_bridge(p,tmp_path/'success',runner=inspect_runner(obs,[]))
    assert result['status']=='confirmed-configured'
    obs['proxy']=[]
    result=bridge.inspect_bridge(p,tmp_path/'missing',runner=inspect_runner(obs,[]))
    assert result['status']=='unresolved-elevation-or-child'


def test_inspect_expired_child_not_changed_is_distinct_from_unknown(tmp_path):
    child=dict(schema=bridge.SCHEMA,action='prepare',token='a'*32,ok=False,status='not-changed',host_change_possible=False,finished_utc='2026-12-04T01:15:00Z')
    p,r,obs=inspection_fixture(tmp_path,child)
    result=bridge.inspect_bridge(p,tmp_path/'late',runner=inspect_runner(obs,[]))
    assert result['status']=='confirmed-not-changed-by-child'
    assert json.loads(p.read_text())['status']=='unknown'


def test_inspect_drifted_script_or_foreign_receipt_not_promoted(tmp_path):
    child=dict(schema=bridge.SCHEMA,action='prepare',token='a'*32,ok=False,status='not-changed',host_change_possible=False,finished_utc='2026-12-04T01:15:00Z')
    p,r,obs=inspection_fixture(tmp_path,child)
    obs['job_hashes']['helper.ps1']='f'*64
    result=bridge.inspect_bridge(p,tmp_path/'drift',runner=inspect_runner(obs,[]))
    assert result['status']=='unresolved-elevation-or-child' and not result['job_input_hashes_match_originals']
    child['token']='b'*32
    result=bridge.inspect_bridge(p,tmp_path/'foreign',runner=inspect_runner(obs,[]))
    assert not result['child_receipt_correlated']
