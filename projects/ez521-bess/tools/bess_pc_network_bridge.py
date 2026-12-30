#!/usr/bin/env python3
"""Narrow Windows RTL8153 -> WSL Modbus bench bridge, no PLC operations.

prepare preview is pure data. Explicit execution requests normal Windows UAC,
adds only 192.168.5.13/24 to the pinned linked adapter in ActiveStore, one
v4tov4 portproxy to this WSL's IPv4:1502 and one PLC-source inbound rule.
No default route, DNS, other NIC, USB, PLC state/application or firmware is
changed. release requires a successful prepare receipt and removes only
resources it created, after exact readback. Timeouts/partial outcomes remain
unknown; neither operation retries nor attempts implicit rollback.
"""
from __future__ import annotations
import argparse
import base64
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import math
import os
import re
from pathlib import Path
import subprocess
import sys
import uuid

POWERSHELL = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
SCHEMA = 'plcidf.pc-net2-bridge.v1'
MAC = '00-E0-4C-1C-47-A0'
DESCRIPTION = 'Realtek USB GbE Family Controller #2'
LISTEN = '192.168.5.13'
PLC = '192.168.5.88'
RULE = 'PLCIDF-BESS-NET2-SIM-502'

# Fixed commands only. Request values are validated both here and in Python;
# no shell command is supplied in the receipt. Netsh numeric-table readback is
# used instead of depending on localized headings or undocumented registry ABI.
CHILD = r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$utf8=[Text.UTF8Encoding]::new($false)
$dir=Split-Path -Parent $PSCommandPath
$req=Get-Content -LiteralPath (Join-Path $dir 'request.json') -Raw | ConvertFrom-Json
$out=Join-Path $dir 'result.json'
$r=[ordered]@{schema='plcidf.pc-net2-bridge.v1';action=$req.action;ok=$false;status='not-started';host_change_possible=$false;created=[ordered]@{address=$false;proxy=$false;firewall=$false};mutations=@();plc_operations=0;token=$req.token;started_utc=[DateTime]::UtcNow.ToString('o')}
function Save { $tmp=$out+'.tmp';[IO.File]::WriteAllText($tmp,($r|ConvertTo-Json -Depth 12),$utf8);Move-Item -LiteralPath $tmp -Destination $out -Force }
function Deadline { if([DateTime]::UtcNow -ge [DateTime]::Parse($req.deadline_utc).ToUniversalTime()){throw 'Operation deadline elapsed; no next operation.'} }
function Begin-Change($name) { Deadline;$r.host_change_possible=$true;$r.status='unknown';$r.mutations+=,[ordered]@{name=$name;outcome='unknown'};Save }
function End-Change { $r.mutations[-1].outcome='command-returned-and-readback-checked';Save }
function Proxies {
 $rows=@();$lines=@(& netsh interface portproxy show v4tov4)
 if($LASTEXITCODE -ne 0){throw 'Cannot read v4tov4 portproxy.'}
 foreach($line in $lines){if($line -match '^\s*(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s*$'){
  $rows+=,[pscustomobject]@{listen=$Matches[1];port=[int]$Matches[2];target=$Matches[3];target_port=[int]$Matches[4]}
 }}
 return $rows
}
function Exact-Proxy($row) { return $row.listen -eq '192.168.5.13' -and $row.port -eq 502 -and $row.target -eq $req.connect_address -and $row.target_port -eq 1502 }
function Check-Rule($rule) {
 $pf=$rule|Get-NetFirewallPortFilter;$af=$rule|Get-NetFirewallAddressFilter;$nf=$rule|Get-NetFirewallInterfaceFilter
 if($rule.Direction -ne 'Inbound' -or $rule.Action -ne 'Allow' -or $rule.Enabled -ne 'True' -or [string]$pf.Protocol -ne 'TCP' -or [string]$pf.LocalPort -ne '502' -or [string]$af.LocalAddress -ne '192.168.5.13' -or [string]$af.RemoteAddress -ne '192.168.5.88' -or [string]$nf.InterfaceAlias -ne [string]$a.Name){throw 'Named firewall rule differs from fixed bench scope.'}
}
try {
 Deadline
 $principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
 if(-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Administrator token required.'}
 if($req.schema -ne 'plcidf.pc-net2-bridge.v1' -or $req.action -notin @('prepare','release') -or $req.token -notmatch '^[a-f0-9]{32}$' -or $req.connect_address -notmatch '^\d+\.\d+\.\d+\.\d+$'){throw 'Invalid request.'}
 $all=@(Get-NetAdapter | Where-Object {$_.MacAddress -eq '00-E0-4C-1C-47-A0' -and $_.InterfaceDescription -eq 'Realtek USB GbE Family Controller #2'})
 if($all.Count -ne 1){throw 'Exact adapter identity not uniquely present.'};$a=$all[0]
 $r.adapter=$a|Select-Object Name,ifIndex,InterfaceDescription,MacAddress,Status,LinkSpeed
 $r.before_ips=@(Get-NetIPAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4 | Select-Object IPAddress,PrefixLength,AddressState,PrefixOrigin)
 $r.before_dhcp=@(Get-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4 | Select-Object Dhcp)
 $r.before_proxy=@(Proxies);Save
 $ip=@(Get-NetIPAddress -AddressFamily IPv4 | Where-Object IPAddress -eq '192.168.5.13')
 $proxy=@(Proxies | Where-Object {$_.listen -eq '192.168.5.13' -and $_.port -eq 502})
 $rule=Get-NetFirewallRule -Name 'PLCIDF-BESS-NET2-SIM-502' -ErrorAction SilentlyContinue
 if($ip.Count -gt 0 -and ($ip.Count -ne 1 -or $ip[0].InterfaceIndex -ne $a.ifIndex -or $ip[0].PrefixLength -ne 24)){throw 'Target IPv4 belongs to a conflicting interface/prefix.'}
 if($proxy.Count -gt 0 -and ($proxy.Count -ne 1 -or -not (Exact-Proxy $proxy[0]))){throw 'Target portproxy already has a different target.'}
 if($rule){Check-Rule $rule}
 if($req.action -eq 'prepare'){
  if($a.Status -ne 'Up'){throw 'Pinned adapter link is not Up.'}
  if([int](Get-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4).Dhcp -ne 0){throw 'Pinned bench adapter must already have DHCP disabled; no implicit DHCP change.'}
  if($ip.Count -eq 1 -and [int]$ip[0].AddressState -ne 4){throw 'Existing IPv4 is not Preferred; no reuse.'}
  if((Get-Service iphlpsvc).Status -ne 'Running'){throw 'IP Helper must already be running.'}
  $listeners=@(Get-NetTCPConnection -State Listen -LocalPort 502 -ErrorAction SilentlyContinue | Where-Object {$_.LocalAddress -in @('0.0.0.0','192.168.5.13')})
  if($listeners.Count -gt 0 -and $proxy.Count -eq 0){throw 'TCP502 is already owned by a conflicting listener.'}
  if($ip.Count -eq 0){
   Begin-Change 'add-active-ipv4'
   New-NetIPAddress -InterfaceIndex $a.ifIndex -IPAddress '192.168.5.13' -PrefixLength 24 -PolicyStore ActiveStore | Out-Null
   $watch=[Diagnostics.Stopwatch]::StartNew()
   do{Deadline;$now=Get-NetIPAddress -InterfaceIndex $a.ifIndex -IPAddress '192.168.5.13';if([int]$now.AddressState -eq 2){throw 'Duplicate IPv4 detected.'};if([int]$now.AddressState -eq 4){break};Start-Sleep -Milliseconds 100}while($watch.ElapsedMilliseconds -lt 7000)
   if([int]$now.AddressState -ne 4){throw 'IPv4 did not reach Preferred within bound.'}
   $r.created.address=$true;End-Change
  }
  if(-not $rule){
   Begin-Change 'add-narrow-firewall'
   New-NetFirewallRule -Name 'PLCIDF-BESS-NET2-SIM-502' -DisplayName 'PLC-IDF NET2 simulator 502' -Group ('PLCIDF-BESS-'+$req.token) -Direction Inbound -Action Allow -Enabled True -Profile Any -Protocol TCP -LocalAddress '192.168.5.13' -LocalPort 502 -RemoteAddress '192.168.5.88' -InterfaceAlias $a.Name | Out-Null
   Check-Rule (Get-NetFirewallRule -Name 'PLCIDF-BESS-NET2-SIM-502');$r.created.firewall=$true;End-Change
  }
  if($proxy.Count -eq 0){
   Begin-Change 'add-exact-portproxy'
   & netsh interface portproxy add v4tov4 listenaddress=192.168.5.13 listenport=502 connectaddress=$($req.connect_address) connectport=1502 protocol=tcp | Out-Null
   if($LASTEXITCODE -ne 0){throw 'netsh add returned failure.'}
   $p=@(Proxies|Where-Object {$_.listen -eq '192.168.5.13' -and $_.port -eq 502});if($p.Count -ne 1 -or -not (Exact-Proxy $p[0])){throw 'Portproxy readback differs.'}
   $r.created.proxy=$true;End-Change
  }
  $r.status='configured';$r.ok=$true
 }else{
  if($req.prior.ok -ne $true -or $req.prior.status -ne 'configured' -or $req.prior.token -notmatch '^[a-f0-9]{32}$'){throw 'Release requires successful prior receipt.'}
  if($req.prior.created.proxy){
   if($proxy.Count -ne 1 -or -not (Exact-Proxy $proxy[0])){throw 'Owned proxy no longer matches; no removal.'}
   Begin-Change 'remove-owned-portproxy'
   & netsh interface portproxy delete v4tov4 listenaddress=192.168.5.13 listenport=502 protocol=tcp | Out-Null
   if($LASTEXITCODE -ne 0 -or @(Proxies|Where-Object {$_.listen -eq '192.168.5.13' -and $_.port -eq 502}).Count -ne 0){throw 'Portproxy removal unconfirmed.'};End-Change
  }
  if($req.prior.created.firewall){
   if(-not $rule -or $rule.Group -ne ('PLCIDF-BESS-'+$req.prior.token)){throw 'Firewall ownership no longer matches.'}
   Begin-Change 'remove-owned-firewall';Remove-NetFirewallRule -Name 'PLCIDF-BESS-NET2-SIM-502'
   if(Get-NetFirewallRule -Name 'PLCIDF-BESS-NET2-SIM-502' -ErrorAction SilentlyContinue){throw 'Firewall removal unconfirmed.'};End-Change
  }
  if($req.prior.created.address){
   if($ip.Count -ne 1){throw 'Owned address no longer exists; no inferred release.'}
   Begin-Change 'remove-owned-active-ipv4';Remove-NetIPAddress -InterfaceIndex $a.ifIndex -IPAddress '192.168.5.13' -Confirm:$false
   if(Get-NetIPAddress -InterfaceIndex $a.ifIndex -IPAddress '192.168.5.13' -ErrorAction SilentlyContinue){throw 'Address removal unconfirmed.'};End-Change
  }
  $r.status='released';$r.ok=$true
 }
 $r.after_ips=@(Get-NetIPAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4 | Select-Object IPAddress,PrefixLength,AddressState,PrefixOrigin)
 $r.after_proxy=@(Proxies)
}catch{
 $r.error=$_.Exception.Message
 if(-not $r.host_change_possible){$r.status='not-changed'}else{$r.status='unknown'}
}finally{$r.finished_utc=[DateTime]::UtcNow.ToString('o');Save}
'''


def plan(action: str, connect_address: str, timeout_s: float = 45,
         receipt: dict | None = None) -> dict:
    """Validate a narrow host-only plan. No filesystem/process/network effects.

    connect_address must be a private unicast IPv4; execute independently checks
    it is assigned to this WSL. timeout_s bounds elevation and all phases.
    Release accepts only a known-success matching prepare receipt, never an
    unknown attempt. Raises ValueError before any mutation on invalid inputs.
    """
    if action not in ('prepare', 'release'):
        raise ValueError('action must be prepare or release')
    ip = ipaddress.IPv4Address(connect_address)
    if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or str(ip) in (LISTEN, PLC):
        raise ValueError('connect address must be private WSL unicast IPv4')
    if type(timeout_s) not in (int, float) or not math.isfinite(timeout_s) or not 1 <= timeout_s <= 90:
        raise ValueError('timeout must be finite 1..90 seconds')
    if action == 'release':
        if not isinstance(receipt, dict) or receipt.get('schema') != SCHEMA or receipt.get('action') != 'prepare' or not isinstance(receipt.get('request'),dict) or receipt['request'].get('connect_address') != str(ip):
            raise ValueError('release requires matching prepare receipt')
        prior = receipt.get('result')
        if receipt.get('ok') is not True or receipt.get('status') != 'configured' or not isinstance(prior,dict) or prior.get('ok') is not True or prior.get('status') != 'configured':
            raise ValueError('unknown/failed prepare cannot be released automatically')
        if not isinstance(prior.get('token'),str) or not re.fullmatch(r'[a-f0-9]{32}',prior['token']):
            raise ValueError('release requires original ownership token')
        if not isinstance(prior.get('created'), dict) or any(type(prior['created'].get(k)) is not bool for k in ('address', 'proxy', 'firewall')):
            raise ValueError('release receipt ownership flags must be explicit booleans')
    return dict(schema=SCHEMA, action=action, connect_address=str(ip), connect_port=1502,
                listen_address=LISTEN, listen_port=502, plc_address=PLC,
                adapter_mac=MAC, adapter_description=DESCRIPTION, timeout_s=float(timeout_s),
                prior=receipt['result'] if action == 'release' else None)


def _encoded(text: str) -> str:
    return base64.b64encode(text.encode('utf-16le')).decode('ascii')


def execute(request: dict, output_dir: str | Path, *, runner=subprocess.run) -> dict:
    """Perform exactly one host configuration attempt through normal UAC.

    Creates a fresh evidence directory, copies the fixed script into Windows
    local TEMP, elevates once, and retains both Windows/Python receipts. Never
    replays a failed/unknown step or silently releases partial changes. No PLC
    connection/request or USB operation is performed. Raises for bad local
    paths before elevation; operational failure is returned with unknown scope.
    """
    # Revalidate trusted construction, not an arbitrary receipt-supplied plan.
    validated = plan(request['action'], request['connect_address'], request['timeout_s'],
                     dict(schema=SCHEMA, action='prepare', ok=True, status='configured', request={'connect_address':request['connect_address']}, result=request['prior']) if request['action']=='release' else None)
    if validated['action'] == 'prepare':
        local = runner(['ip', '-j', '-4', 'address'], capture_output=True, text=True, timeout=5)
        if local.returncode:
            raise ValueError('cannot independently inspect WSL IPv4')
        addresses = {a['local'] for i in json.loads(local.stdout) for a in i.get('addr_info', [])}
        if validated['connect_address'] not in addresses:
            raise ValueError('connect address is not assigned to this WSL')
    out = Path(output_dir).absolute()
    if out.exists() or not out.parent.is_dir() or any(p.is_symlink() for p in (out.parent,*out.parent.parents)):
        raise ValueError('output directory must be fresh under an ordinary existing parent')
    out.mkdir(mode=0o700)
    token = uuid.uuid4().hex
    validated.update(token=token, deadline_utc=(datetime.now(timezone.utc)+timedelta(seconds=validated['timeout_s'])).isoformat())
    (out/'request.json').write_text(json.dumps(validated,indent=2)+'\n')
    (out/'helper.ps1').write_text(CHILD)
    distro=os.environ.get('WSL_DISTRO_NAME','Ubuntu')
    if not re.fullmatch(r'[A-Za-z0-9_. -]{1,80}',distro):
        raise ValueError('unsupported WSL distribution name')
    def ps_quote(value): return "'"+value.replace("'","''")+"'"
    separator=chr(92)
    prefix=separator*2+'wsl.localhost'+separator+distro
    script_source=ps_quote(prefix+str(out/'helper.ps1').replace('/',separator))
    request_source=ps_quote(prefix+str(out/'request.json').replace('/',separator))
    bootstrap = r'''
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$ErrorActionPreference='Stop';$utf8=[Text.UTF8Encoding]::new($false)
$dir=Join-Path $env:TEMP 'plcidf-bess-net-TOKEN'
New-Item -ItemType Directory -Path $dir -ErrorAction Stop | Out-Null
Copy-Item -LiteralPath REQUEST -Destination (Join-Path $dir 'request.json')
Copy-Item -LiteralPath SCRIPT -Destination (Join-Path $dir 'helper.ps1')
[Console]::WriteLine('JOB:'+([Convert]::ToBase64String($utf8.GetBytes($dir))));[Console]::Out.Flush()
$p=Start-Process -FilePath "$PSHOME\powershell.exe" -Verb RunAs -ArgumentList @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('"'+(Join-Path $dir 'helper.ps1')+'"')) -PassThru
[Console]::WriteLine('PID:'+ $p.Id);[Console]::Out.Flush()
$p.WaitForExit()
$result=Join-Path $dir 'result.json'
if(Test-Path -LiteralPath $result){[Console]::WriteLine('RESULT:'+([Convert]::ToBase64String([IO.File]::ReadAllBytes($result))))}else{throw 'Elevated child ended without a receipt.'}
'''.replace('TOKEN',token).replace('REQUEST',request_source).replace('SCRIPT',script_source)
    report=dict(schema=SCHEMA, action=validated['action'], ok=False, status='unknown',
                request=validated, execute=True, automatic_retries=0, host_change_possible=True,
                plc_operations=0, token=token, result=None)
    try:
        proc=runner([POWERSHELL,'-NoProfile','-NonInteractive','-EncodedCommand',_encoded(bootstrap)],
                    capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=validated['timeout_s']+2)
        report.update(bootstrap_returncode=proc.returncode,bootstrap_stdout=proc.stdout,bootstrap_stderr=proc.stderr)
        for line in proc.stdout.splitlines():
            if line.startswith('JOB:'):report['windows_job_directory']=base64.b64decode(line[4:]).decode()
            elif line.startswith('PID:'):report['child_pid']=int(line[4:])
            elif line.startswith('RESULT:'):report['result']=json.loads(base64.b64decode(line[7:]))
        if isinstance(report['result'],dict):
            result=report['result']
            if result.get('schema') != SCHEMA or result.get('action') != validated['action'] or result.get('token') != token:
                raise ValueError('elevated receipt correlation differs from this operation')
            report.update(ok=result.get('ok') is True,status=result.get('status','unknown'),host_change_possible=result.get('host_change_possible',True))
    except (subprocess.TimeoutExpired,OSError,ValueError,json.JSONDecodeError) as error:
        report['error']=str(error)
        if isinstance(error, subprocess.TimeoutExpired):
            partial=error.stdout or ''
            if isinstance(partial,bytes):partial=partial.decode('utf-8','replace')
            report['bootstrap_partial_stdout']=partial
            for line in partial.splitlines():
                if line.startswith('JOB:'):
                    try:report['windows_job_directory']=base64.b64decode(line[4:]).decode()
                    except (ValueError,UnicodeError):pass
                elif line.startswith('PID:') and line[4:].isdigit():report['child_pid']=int(line[4:])
    (out/'receipt.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    return report



def inspect_bridge(receipt_path: str | Path, output_dir: str | Path, *, runner=subprocess.run) -> dict:
    """Independently inspect an earlier operation, never retry/elevate/undo it.

    Reads the fixed token's local Windows TEMP job and exact NIC/IP/bridge
    resources. Writes a NEW local reconciliation record, preserving the prior
    unknown receipt. consent.exe presence is only a hint, never correlation
    proof. An expired unanswered UAC remains unresolved until its child receipt
    or an external cancellation is observed; no absence is upgraded to success.
    """
    import hashlib
    path=Path(receipt_path).absolute()
    raw=path.read_bytes();prior=json.loads(raw)
    token=prior.get('token')
    request=prior.get('request')
    if prior.get('schema')!=SCHEMA or prior.get('action')!='prepare' or not isinstance(token,str) or not re.fullmatch(r'[a-f0-9]{32}',token) or not isinstance(request,dict):
        raise ValueError('inspect requires an original bridge prepare receipt')
    validated=plan('prepare',request.get('connect_address'),request.get('timeout_s'))
    out=Path(output_dir).absolute()
    if out.exists() or not out.parent.is_dir() or any(p.is_symlink() for p in (out.parent,*out.parent.parents)):
        raise ValueError('inspection output must be a fresh ordinary directory')
    script=r"""
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$ErrorActionPreference='Stop'
$dir=Join-Path $env:TEMP 'plcidf-bess-net-TOKEN'
$resultPath=Join-Path $dir 'result.json'
$child=$null
if(Test-Path -LiteralPath $resultPath){if((Get-Item -LiteralPath $resultPath).Length -gt 262144){throw 'Oversized child receipt.'};$child=Get-Content -LiteralPath $resultPath -Raw|ConvertFrom-Json}
$a=@(Get-NetAdapter|Where-Object {$_.MacAddress -eq '00-E0-4C-1C-47-A0' -and $_.InterfaceDescription -eq 'Realtek USB GbE Family Controller #2'})
$ips=@();if($a.Count -eq 1){$ips=@(Get-NetIPAddress -InterfaceIndex $a[0].ifIndex -AddressFamily IPv4|Select-Object IPAddress,PrefixLength,AddressState)}
$proxy=@();foreach($line in @(& netsh interface portproxy show v4tov4)){if($line -match '^\s*(192\.168\.5\.13)\s+(502)\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s*$'){$proxy+=,[pscustomobject]@{listen=$Matches[1];port=[int]$Matches[2];target=$Matches[3];target_port=[int]$Matches[4]}}}
$rule=Get-NetFirewallRule -Name 'PLCIDF-BESS-NET2-SIM-502' -ErrorAction SilentlyContinue
$firewall=$null
if($rule){$pf=$rule|Get-NetFirewallPortFilter;$af=$rule|Get-NetFirewallAddressFilter;$nf=$rule|Get-NetFirewallInterfaceFilter;$firewall=[ordered]@{name=$rule.Name;group=$rule.Group;enabled=[string]$rule.Enabled;direction=[string]$rule.Direction;action=[string]$rule.Action;protocol=[string]$pf.Protocol;local_port=[string]$pf.LocalPort;local_address=[string]$af.LocalAddress;remote_address=[string]$af.RemoteAddress;interface_alias=[string]$nf.InterfaceAlias}}
$processes=@(Get-CimInstance Win32_Process|Where-Object {$_.Name -eq 'consent.exe' -or ($_.Name -eq 'powershell.exe' -and $_.ProcessId -ne $PID -and ($_.CommandLine -like '*plcidf-bess-net-TOKEN*' -or -not $_.CommandLine))}|Select-Object Name,ProcessId,ParentProcessId,CommandLine)
$files=@(Get-ChildItem -LiteralPath $dir -ErrorAction SilentlyContinue|Select-Object Name,Length,LastWriteTimeUtc)
$hashes=[ordered]@{};foreach($name in @('helper.ps1','request.json')){$fp=Join-Path $dir $name;if(Test-Path -LiteralPath $fp){$hashes[$name]=(Get-FileHash -LiteralPath $fp -Algorithm SHA256).Hash.ToLowerInvariant()}}
[ordered]@{observed_utc=[DateTime]::UtcNow.ToString('o');job_directory=$dir;job_files=$files;job_hashes=$hashes;child_result=$child;adapter=@($a|Select-Object Name,ifIndex,InterfaceDescription,MacAddress,Status,LinkSpeed);ips=$ips;proxy=$proxy;firewall=$firewall;processes=$processes;consent_process_is_authenticated_to_this_job=$false}|ConvertTo-Json -Depth 14 -Compress
""".replace('TOKEN',token)
    proc=runner([POWERSHELL,'-NoProfile','-NonInteractive','-EncodedCommand',_encoded(script)],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=15)
    if proc.returncode:
        raise ValueError('read-only Windows inspection failed: '+proc.stderr[-2000:])
    observed=json.loads(proc.stdout)
    child=observed.get('child_result')
    child_correlated=isinstance(child,dict) and child.get('schema')==SCHEMA and child.get('action')=='prepare' and child.get('token')==token
    ip_match=any(i.get('IPAddress')==LISTEN and i.get('PrefixLength')==24 and i.get('AddressState')==4 for i in observed.get('ips',[]))
    proxy_match=any(i.get('listen')==LISTEN and i.get('port')==502 and i.get('target')==validated['connect_address'] and i.get('target_port')==1502 for i in observed.get('proxy',[]))
    fw=observed.get('firewall') or {}
    names=[i.get('Name') for i in observed.get('adapter',[])]
    fw_match=(fw.get('enabled')=='True' and fw.get('direction')=='Inbound' and fw.get('action')=='Allow' and fw.get('protocol')=='TCP' and fw.get('local_port')=='502' and fw.get('local_address')==LISTEN and fw.get('remote_address')==PLC and fw.get('interface_alias') in names)
    originals={}
    for name in ('helper.ps1','request.json'):
        original=path.parent/name
        if original.is_file():originals[name]=hashlib.sha256(original.read_bytes()).hexdigest()
    hash_match=len(originals)==2 and all(observed.get('job_hashes',{}).get(k)==v for k,v in originals.items())
    status='unresolved-elevation-or-child'
    if hash_match and child_correlated and child.get('ok') is True and child.get('status')=='configured' and ip_match and proxy_match and fw_match:
        status='confirmed-configured'
    elif hash_match and child_correlated and child.get('status')=='not-changed' and not child.get('host_change_possible') and child.get('finished_utc'):
        status='confirmed-not-changed-by-child'
    report=dict(schema=SCHEMA,action='inspect',ok=True,status=status,read_only=True,elevation_requested=False,host_change_possible=False,plc_operations=0,
                original_receipt=dict(path=str(path),sha256=hashlib.sha256(raw).hexdigest(),status=prior.get('status')),
                token=token,child_receipt_correlated=child_correlated,job_input_hashes_match_originals=hash_match,
                current_resources=dict(address_matches=ip_match,proxy_matches=proxy_match,firewall_matches=fw_match),observation=observed,
                no_automatic_retry_or_release=True)
    out.mkdir(mode=0o700)
    (out/'reconciliation.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    return report

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','release','inspect'))
    parser.add_argument('--connect-address')
    parser.add_argument('--connect-port',type=int,choices=(1502,),default=1502)
    parser.add_argument('--output-dir',required=True)
    parser.add_argument('--receipt',help='successful prepare receipt for release')
    parser.add_argument('--timeout-s',type=float,default=45)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args(argv)
    try:
        if args.action=='inspect':
            if not args.receipt or args.execute:
                raise ValueError('inspect requires --receipt and never --execute/elevation')
            report=inspect_bridge(args.receipt,args.output_dir)
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return 0
        if not args.connect_address:
            raise ValueError('--connect-address required for prepare/release')
        prior=json.loads(Path(args.receipt).read_text()) if args.receipt else None
        request=plan(args.action,args.connect_address,args.timeout_s,prior)
        report=execute(request,args.output_dir) if args.execute else dict(schema=SCHEMA,action=args.action,ok=True,status='preview',execute=False,host_change_possible=False,plc_operations=0,request=request)
        print(json.dumps(report,ensure_ascii=False,indent=2))
        return 0 if report['ok'] else 1
    except (ValueError,OSError) as error:
        print(json.dumps(dict(schema=SCHEMA,ok=False,status='not-started',error=str(error),plc_operations=0)))
        return 1


if __name__=='__main__':
    raise SystemExit(main())
