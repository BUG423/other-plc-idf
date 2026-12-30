"""Fixed Windows .NET TCP session for the PC-side BESS simulator acceptance.

WSL sends bounded JSON lines through a single PowerShell child's stdin/stdout;
Windows binds source192.168.5.10 and opens exactly one TCP connection to
192.168.5.13:502. There is no listener, route/proxy/firewall change, Windows
Python, installation, retry, reconnect or PLC/USB access. Creation/preview does
not start a process. Explicit execute=True enables connect/request side effects.

The original modbus._Session read/write validation is inherited. Requests and
complete MBAP replies remain visible in its packet record. A child/network error
after send-attempt remains potentially changed/unknown for the upper workflow;
this transport never replays it. A source bind requests a local IP and does not
by itself prove physical routing or bypass every possible TUN interception.
"""
from __future__ import annotations
# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()


import base64
import json
import math
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python'))
from ez521_bess.modbus import _Session  # noqa: E402


POWERSHELL = '/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe'
SOURCE_IP = '192.168.5.10'
PEER = ('192.168.5.13', 502)
MAX_LINE_BYTES = 4096

# Only .NET/PowerShell built-ins. All TCP reads/writes share the command's
# Stopwatch deadline; a 30s child lifetime also bounds idle stdin waits. This
# literal script contains no interpolated host command, arbitrary IP or port.
POWERSHELL_SCRIPT = r'''
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$life=[System.Diagnostics.Stopwatch]::StartNew()
$client=$null; $stream=$null; $sequence=0; $connected=$false
function Reply($value) { [Console]::Out.WriteLine(($value | ConvertTo-Json -Depth 5 -Compress)); [Console]::Out.Flush() }
function Remaining($watch,[int]$budget) {
  $ms=$budget-[int]$watch.ElapsedMilliseconds
  if($ms -le 0) {throw [System.TimeoutException]::new('Windows TCP command deadline exceeded')}
  return $ms
}
function Read-Exact([int]$count,$watch,[int]$budget) {
  $out=[byte[]]::new($count); $position=0
  while($position -lt $count) {
    $stream.ReadTimeout=Remaining $watch $budget
    $n=$stream.Read($out,$position,$count-$position)
    if($n -eq 0) {throw [System.IO.EndOfStreamException]::new('EOF inside Modbus reply')}
    $position+=$n
  }
  return ,$out
}
try {
  while($true) {
    $idle=30000-[int]$life.ElapsedMilliseconds
    if($idle -le 0) {break}
    $lineTask=[Console]::In.ReadLineAsync()
    if(-not $lineTask.Wait($idle)) {break}
    $line=$lineTask.GetAwaiter().GetResult()
    if($null -eq $line) {break}
    $sent=$false; $id=0
    try {
      if($line.Length -gt 4095) {throw 'IPC line too long'}
      $m=$line | ConvertFrom-Json
      $id=[int]$m.id
      if($id -ne ($sequence+1)) {throw 'IPC sequence mismatch'}
      $sequence=$id
      $budget=[int]$m.timeout_ms
      if($budget -lt 1 -or $budget -gt 30000) {throw 'IPC timeout outside1..30000ms'}
      $watch=[System.Diagnostics.Stopwatch]::StartNew()
      if($m.op -eq 'connect') {
        if($connected -or $null -ne $client) {throw 'Second TCP connection forbidden'}
        $client=[System.Net.Sockets.TcpClient]::new([System.Net.Sockets.AddressFamily]::InterNetwork)
        $client.Client.Bind([System.Net.IPEndPoint]::new([System.Net.IPAddress]::Parse('192.168.5.10'),0))
        $task=$client.ConnectAsync([System.Net.IPAddress]::Parse('192.168.5.13'),502)
        if(-not $task.Wait((Remaining $watch $budget))) {throw [System.TimeoutException]::new('TCP connect deadline exceeded')}
        $null=$task.GetAwaiter().GetResult(); $client.NoDelay=$true
        $stream=$client.GetStream(); $connected=$true
        Reply @{id=$id;ok=$true;local_endpoint=$client.Client.LocalEndPoint.ToString();remote_endpoint=$client.Client.RemoteEndPoint.ToString()}
      } elseif($m.op -eq 'exchange') {
        if(-not $connected) {throw 'No established TCP connection'}
        $hex=[string]$m.hex
        if($hex.Length -lt 16 -or $hex.Length -gt 520 -or ($hex.Length%2) -or $hex -notmatch '^[0-9a-f]+$') {throw 'Invalid request hex'}
        $packet=[byte[]]::new($hex.Length/2)
        for($j=0;$j -lt $packet.Length;$j++) {$packet[$j]=[Convert]::ToByte($hex.Substring(2*$j,2),16)}
        $length=256*[int]$packet[4]+[int]$packet[5]
        if($packet[2] -ne 0 -or $packet[3] -ne 0 -or $packet[6] -ne 1 -or $length -ne $packet.Length-6) {throw 'Invalid request MBAP'}
        $stream.WriteTimeout=Remaining $watch $budget
        $sent=$true; $stream.Write($packet,0,$packet.Length)
        [byte[]]$head=Read-Exact 7 $watch $budget
        $length=256*[int]$head[4]+[int]$head[5]
        if($length -lt 2 -or $length -gt 254) {throw 'Invalid response MBAP length'}
        [byte[]]$body=Read-Exact ($length-1) $watch $budget
        $response=([System.BitConverter]::ToString([byte[]]($head+$body))).Replace('-','').ToLowerInvariant()
        Reply @{id=$id;ok=$true;response_hex=$response;send_started=$sent}
      } elseif($m.op -eq 'close') {
        Reply @{id=$id;ok=$true}; break
      } else {throw 'Unknown fixed IPC operation'}
    } catch {
      $failure=$_.Exception.GetBaseException()
      $r=@{id=$id;ok=$false;error=$failure.Message;error_type=$failure.GetType().FullName;send_started=$sent}
      if($failure -is [System.Net.Sockets.SocketException]) {$r.native_error_code=$failure.NativeErrorCode;$r.socket_error_code=$failure.SocketErrorCode.ToString()}
      Reply $r; break
    }
  }
} finally {if($null -ne $stream) {$stream.Dispose()}; if($null -ne $client) {$client.Dispose()}}
'''


def preview() -> dict:
    """Return the fixed transport contract without a process or network I/O."""
    return {'transport': 'windows-dotnet-stdio', 'source_ip': SOURCE_IP,
            'peer': {'host': PEER[0], 'port': PEER[1], 'unit_id': 1},
            'process_started': False, 'network_access': False, 'listeners': 0,
            'tcp_connection_limit': 1, 'automatic_reconnect': False,
            'automatic_retries': 0, 'child_lifetime_limit_s': 30,
            'windows_python_required': False, 'global_network_changes': False}


class WindowsSession(_Session):
    """Original BESS session API backed by one fixed Windows TCP connection.

    endpoint must be simulator_binary64/192.168.5.13:502/unit1. deadline is the
    inherited absolute monotonic seconds and may be shortened by the workflow.
    connect/request require execute=True; read/write are inherited unchanged.
    close is idempotent and only disposes the child/socket, never a PLC command.
    Errors raise OSError/TimeoutError/ValueError; record.windows_tcp preserves
    child diagnostics. Any send-attempt error is not safe to replay. _popen and
    _clock are dependency injection seams for host-only tests, not CLI options.
    """
    def __init__(self, endpoint, record: dict, *, execute: bool = False,
                 max_requests: int = 64, _popen=None, _clock=None):
        if type(execute) is not bool:
            raise ValueError('execute must be an explicit boolean')
        if (endpoint.host, endpoint.port) != PEER or endpoint.unit_id != 1 or endpoint.protocol != 'simulator_binary64':
            raise ValueError('Windows transport only supports the fixed simulator endpoint/profile')
        if type(max_requests) is not int or not 1 <= max_requests <= 1024:
            raise ValueError('max_requests must be an integer in1..1024')
        super().__init__(endpoint, record)
        self.execute, self.max_requests = execute, max_requests
        self._popen, self._clock = _popen or subprocess.Popen, _clock or time.monotonic
        self._process = None
        self._input = bytearray()
        self._ipc_id = 0
        self._closed = False
        self._failed = False
        self.record['windows_tcp'] = preview()

    def _remaining(self):
        remaining = self.deadline - self._clock()
        if not math.isfinite(remaining) or remaining <= 0:
            raise TimeoutError('Windows BESS session exceeded its whole-operation deadline')
        return min(remaining, 30.)

    def _exchange_line(self, op: str, **fields):
        if not self._process or self._closed or self._failed:
            raise ConnectionError('Windows TCP session is unavailable; reconnect/replay forbidden')
        self._ipc_id += 1
        message = {'id': self._ipc_id, 'op': op,
                   'timeout_ms': max(1, math.floor(self._remaining() * 1000)), **fields}
        encoded = (json.dumps(message, separators=(',', ':')) + '\n').encode('ascii')
        if len(encoded) >= MAX_LINE_BYTES:
            raise ValueError('IPC command exceeds fixed line bound')
        try:
            # Nonblocking pipes bound both the command write and complete reply
            # read to the inherited total deadline, including child startup.
            sent = 0
            while sent < len(encoded):
                ready = select.select([], [self._process.stdin], [], self._remaining())[1]
                if not ready:
                    raise TimeoutError('Windows child command write timed out')
                try:
                    count = os.write(self._process.stdin.fileno(), encoded[sent:])
                except BlockingIOError:
                    continue
                if not count:
                    raise ConnectionError('Windows child stdin closed')
                sent += count
            while b'\n' not in self._input:
                ready = select.select([self._process.stdout], [], [], self._remaining())[0]
                if not ready:
                    raise TimeoutError('Windows TCP/IPC response timed out')
                try:
                    part = os.read(self._process.stdout.fileno(), MAX_LINE_BYTES-len(self._input))
                except BlockingIOError:
                    continue
                if not part:
                    raise ConnectionError('Windows child ended before complete reply')
                self._input.extend(part)
                if len(self._input) >= MAX_LINE_BYTES:
                    raise ValueError('Windows child reply exceeds fixed line bound')
            line, _, tail = self._input.partition(b'\n')
            self._input = bytearray(tail)
            reply = json.loads(line.decode('utf-8'))
            if type(reply) is not dict or type(reply.get('id')) is not int or reply['id'] != self._ipc_id or type(reply.get('ok')) is not bool:
                raise ValueError('Windows child reply has invalid correlation/status')
            if not reply['ok']:
                self.record['windows_tcp']['last_error'] = reply
                raise OSError('Windows TCP operation failed: ' + str(reply.get('error', 'unknown')))
            return reply
        except (OSError, ValueError, TimeoutError):
            self._failed = True
            self.close()
            raise

    def connect(self):
        """Start one PowerShell child and one source-bound TCP attempt, or fail."""
        if not self.execute:
            raise ValueError('preview does not execute Windows/network processes')
        if self._process or self._closed:
            raise ConnectionError('Only one TCP connection attempt is permitted')
        self._remaining()
        self.record['connection']['attempts'] += 1
        argv = [POWERSHELL, '-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand',
                base64.b64encode(POWERSHELL_SCRIPT.encode('utf-16le')).decode('ascii')]
        try:
            self._process = self._popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, bufsize=0)
            os.set_blocking(self._process.stdin.fileno(), False)
            os.set_blocking(self._process.stdout.fileno(), False)
            self.record['windows_tcp']['process_started'] = True
            self.record['windows_tcp']['network_access'] = True
            reply = self._exchange_line('connect')
            if (not isinstance(reply.get('local_endpoint'), str)
                    or not reply['local_endpoint'].startswith(SOURCE_IP + ':')
                    or reply.get('remote_endpoint') != PEER[0] + ':502'):
                raise ValueError('Windows TCP endpoint readback differs from fixed bind/peer')
            self.record['windows_tcp'].update(local_endpoint=reply['local_endpoint'],
                                              remote_endpoint=reply['remote_endpoint'])
            self.record['connection']['established'] = True
        except Exception:
            self._failed = True
            self.close()
            raise

    @staticmethod
    def _validate_pdu(pdu: bytes):
        if type(pdu) is not bytes or len(pdu) < 5:
            raise ValueError('A complete fixed BESS Modbus PDU is required')
        fc, address, count = struct.unpack('>BHH', pdu[:5])
        if fc == 3 and len(pdu) == 5 and (address, count) in ((0,28),(28,4),(32,4),(28,8)):
            return
        if (fc == 16 and (address,count) in ((28,4),(32,4),(28,8))
                and len(pdu) == 6 + 2*count and pdu[5] == 2*count):
            return
        raise ValueError('PDU is outside the fixed BESS measurement/command register contract')

    def request(self, pdu: bytes) -> bytes:
        """Send one complete BESS request; validate full MBAP and return PDU.

        No retry or second connection follows any error. Correlated FC16 ACK
        means Modbus acceptance only. The upper workflow owns unknown-write
        classification, command constraints and measurement range checks.
        """
        if not self.execute:
            raise ValueError('preview does not execute Windows/network requests')
        self._validate_pdu(pdu)
        if self.transaction >= self.max_requests:
            raise ValueError('Explicit Windows session request budget exhausted')
        self.transaction += 1
        packet = struct.pack('>HHHB', self.transaction, 0, len(pdu)+1, 1) + pdu
        self.record['packets'].append({'direction':'send-attempt','hex':packet.hex()})
        try:
            reply = self._exchange_line('exchange', hex=packet.hex())
            encoded = reply.get('response_hex')
            if not isinstance(encoded,str) or not 16 <= len(encoded) <= 520 or len(encoded)%2:
                raise ValueError('Windows child did not return a bounded complete MBAP frame')
            frame = bytes.fromhex(encoded)
            self.record['packets'].append({'direction':'received','hex':frame.hex()})
            transaction, protocol, length, unit = struct.unpack('>HHHB', frame[:7])
            if protocol != 0 or not 2 <= length <= 254 or len(frame) != 6+length:
                raise ValueError('Invalid complete Modbus TCP response framing')
            if transaction != self.transaction or unit != 1:
                raise ValueError('Modbus transaction/unit differs from request')
            pdu_reply = frame[7:]
            if pdu_reply[0] == (pdu[0] | 0x80):
                raise ValueError('Modbus exception response: ' + pdu_reply.hex())
            if pdu_reply[0] != pdu[0]:
                raise ValueError('Modbus response function differs from request')
            return pdu_reply
        except Exception:
            self._failed = True
            self.close()
            raise

    def read(self, address: int, count: int):
        """Use original FC03 validation; a post-request failure closes TCP."""
        before = self.transaction
        try:
            return super().read(address, count)
        except Exception:
            if self.transaction > before:
                self._failed = True
                self.close()
            raise

    def write(self, address: int, words: list[int]):
        """Use original FC16 ACK validation; any failed ACK closes TCP."""
        before = self.transaction
        try:
            return super().write(address, words)
        except Exception:
            if self.transaction > before:
                self._failed = True
                self.close()
            raise

    def close(self):
        """Idempotently dispose child/socket, without any business request."""
        if self._closed:
            return
        self._closed = True
        process = self._process
        if process is None:
            return
        # Closing stdin ends the script loop and its finally disposes TCP.
        # Cleanup is bounded independently even after the operation deadline.
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=.2)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=.2)
            except (OSError, subprocess.TimeoutExpired):
                self.record['windows_tcp']['process_cleanup'] = 'unknown'
        except OSError:
            self.record['windows_tcp']['process_cleanup'] = 'unknown'
        finally:
            try:
                process.stdout.close()
            except OSError:
                self.record['windows_tcp']['process_cleanup'] = 'unknown'


def make_session_factory(*, execute: bool = False, max_requests: int = 64,
                         _popen=None, _clock=None):
    """Return factory(endpoint,record) for explicit injection; no process I/O.

    The returned session exposes connect/read/write/request/close and deadline,
    matching modbus._Session. execute=False is preview-only. Tests may inject
    a host child launcher; production always uses the fixed Windows executable.
    """
    if type(execute) is not bool:
        raise ValueError('execute must be an explicit boolean')
    if type(max_requests) is not int or not 1 <= max_requests <= 1024:
        raise ValueError('max_requests must be an integer in1..1024')
    return lambda endpoint, record: WindowsSession(endpoint, record, execute=execute,
        max_requests=max_requests, _popen=_popen, _clock=_clock)
