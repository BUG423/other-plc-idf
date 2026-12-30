"""Explicit operator-authorized reset of legacy session magic while CPU STOP.

Only D2000 magic32=0 is writable. No RUN/network/retry/replay; historical
UNKNOWN remains unresolved. Readbacks check STOP, old header and locked
software state before one write, then independent header0 readback. Existing
fixed network transaction transport is copied locally with a NEW allowlist;
no existing module codec/global is changed. This is not a physical-power reset.
"""
from __future__ import annotations
import argparse,ctypes as C,hashlib,importlib.util,json,math,secrets,struct,subprocess,time
from pathlib import Path

def adjacent(name):
    spec=importlib.util.spec_from_file_location('_operator_'+name,Path(__file__).with_name(name+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module
application=adjacent('easy521_application_usb')
memory=adjacent('easy521_memory_protocol')
runtime=adjacent('easy521_protocol')
observer=adjacent('observe_bess_native_client_usb')
TRANSFER_TIMEOUT_MS=1000
_WRITES={'reset-magic':(0x00407D00,32,bytes(4))}

def build_request(step,sequence):
    """Build one fixed read or only magic32=0; u16 sequence; no side effects."""
    if type(sequence) is not int or not 0<=sequence<=65535:raise ValueError('sequence must be u16')
    if step=='read-cpu':return runtime.build_read_request(profile=runtime.VENDOR_GCM_STATE,sequence=sequence)
    if step in ('read-header','read-diagnostics'):
        return memory.build_read_request(profile='bess-client-store-header' if step=='read-header' else 'bess-client-diagnostics',sequence=sequence)
    if step!='reset-magic':raise ValueError('only fixed operator session actions allowed')
    return struct.pack('<HBBHHBBIII',26,1,3,sequence,0,2,0,1,0x00407D00,32)+bytes(4)

def decode_response(frame,*,step,sequence):
    """Check exact correlated fixed reply; ACK has no address/value echo."""
    request=build_request(step,sequence)
    if step=='read-cpu':
        d=runtime.parse_read_response(frame,request=request,profile=runtime.VENDOR_GCM_STATE)
    elif step in ('read-header','read-diagnostics'):
        d=memory.parse_read_response(frame,request=request,profile='bess-client-store-header' if step=='read-header' else 'bess-client-diagnostics')
    else:
        if type(frame) is not bytes or len(frame) not in (9,14):raise ValueError('reset ACK must be exactly9B or14B error')
        size,version,selector,seq,reserved,op=struct.unpack_from('<HBBHHB',frame)
        if (size,version,selector,seq,reserved)!=(len(frame),1,3,sequence,0):raise ValueError('reset ACK correlation mismatch')
        if len(frame)==9 and op==6:return {'ok':True,'status':'magic-write-acknowledged-no-value-echo'}
        if len(frame)==14 and op==15 and frame[9]==0:return {'ok':False,'status':'device-error','error_code':int.from_bytes(frame[10:],'little')}
        raise ValueError('wrong reset ACK operation/flags')
    if d.get('reserved_u16') or d.get('flags_u8'):raise ValueError('nonzero read flags/reserved')
    return d

def validate_metadata(path):
    """Require independently read ELF UND/type8 STORE symbol at fixed address."""
    p=Path(path)
    proc=subprocess.run(['readelf','-sW',str(p)],capture_output=True,text=True,check=True,timeout=5)
    rows=[line.split() for line in proc.stdout.splitlines() if line.split() and line.split()[-1]=='PLCIDF_CLIENT_STORE']
    if len(rows)!=1 or rows[0][1]!='00407d00' or rows[0][2]!='0' or rows[0][3]!='RELC' or rows[0][-2]!='UND':raise ValueError('actual metadata STORE fixed type8 binding differs')
    main=Path(__file__).with_name('bess_native_client_main.c').read_text()
    if 'uint32_t magic, version;' not in main or '0x42434c50' not in main or '#define PLCIDF_CLIENT_STATE_VERSION 4u' not in main:raise ValueError('legacy MAIN header ABI differs')
    return {'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'store_address_hex':'0x00407d00','main_sha256':hashlib.sha256(main.encode()).hexdigest()}

class _OperatorSession(application._Session):
    """Reuse USB acquisition/cleanup, with a separate operator-only allowlist.

    Named steps permit only CPU/header/diagnostic reads and one magic reset;
    no arbitrary raw frame is accepted. Each exchange sends once, collects at
    most four chunks, and uses its dedicated codec without relaxing old ones.
    """
    def exchange(self, step, *, sequence):
        request = build_request(step, sequence)
        writing = step in _WRITES
        if writing and not self.writing:
            raise ValueError('read-only fixed session refuses a write')
        record = {'step': step, 'sequence': sequence, 'request_hex': request.hex(),
                  'request_outcome': 'not_sent', 'write_calls': 0, 'read_calls': []}
        self.report['requests'].append(record)
        request_buffer = (C.c_ubyte * len(request)).from_buffer_copy(request)
        transferred = C.c_int()
        self.report['stage'] = step
        timeout = self._remaining()
        record.update(write_calls=1, request_outcome='unknown')
        self.report['request_outcome'] = 'unknown'
        if writing:
            self.report['plc_change_possible'] = True
            self.report['control_writes_started'] += 1
        rc = self.lib.libusb_bulk_transfer(self.handle, 0x02, request_buffer,
                                          len(request), C.byref(transferred), timeout)
        record.update(out_rc=rc, out_transferred=transferred.value)
        self._check(rc, 'send fixed memory request')
        if transferred.value != len(request):
            raise ValueError('partial fixed memory request; unknown, no replay')
        received = bytearray()
        receive_deadline = min(self.deadline, time.monotonic() + TRANSFER_TIMEOUT_MS / 1000)
        for _ in range(4):
            remaining = min(TRANSFER_TIMEOUT_MS,
                            math.ceil((receive_deadline - time.monotonic()) * 1000))
            if remaining <= 0:
                raise ValueError('fixed memory reply deadline expired')
            chunk, transferred = (C.c_ubyte * 512)(), C.c_int()
            rc = self.lib.libusb_bulk_transfer(self.handle, 0x81, chunk, 512,
                                              C.byref(transferred), remaining)
            record['read_calls'].append({'rc': rc, 'transferred': transferred.value})
            if not 0 <= transferred.value <= 512:
                raise ValueError('invalid USB reply byte count')
            received.extend(bytes(chunk[:transferred.value]))
            record['response_hex'] = received.hex()
            self._check(rc, 'receive fixed memory reply')
            if not transferred.value or len(received) > (14 if writing else (11 if step == 'read-cpu' else 86)):
                raise ValueError('empty or oversized fixed memory reply')
            if len(received) >= 2:
                expected = int.from_bytes(received[:2], 'little')
                if expected not in ((9, 14) if writing else ((11, 14) if step == 'read-cpu' else (14, 30, 86))):
                    raise ValueError('unsupported declared fixed memory reply size')
                if len(received) >= expected:
                    if len(received) != expected:
                        raise ValueError('trailing bytes in fixed memory reply')
                    decoded = decode_response(bytes(received), step=step, sequence=sequence)
                    record['decoded'] = decoded
                    if not decoded['ok']:
                        record['request_outcome'] = 'device_error_response'
                        self.report['request_outcome'] = 'device_error_response'
                        raise ValueError('fixed memory device error; no following write or rollback')
                    record['request_outcome'] = 'correlated_response'
                    self.report['request_outcome'] = 'correlated_response'
                    if writing:
                        self.report['control_writes_acknowledged'] += 1
                    return decoded
        raise ValueError('fixed memory reply incomplete after four chunks')

def locked_evidence(path,target):
    """Validate saved pre-STOP raw diagnostic reply for this same USB location.

    Only successful fixed reader evidence with correlated raw wire response,
    matching BUS/VIDPID and guarded UNKNOWN/PARTIAL diagnostics is accepted.
    Location matching is not permanent CPU identity or outcome reconciliation.
    """
    p=Path(path);raw=p.read_bytes();envelope=json.loads(raw);r=envelope.get('report')
    if not isinstance(r,dict) or r.get('schema')!='plcidf.usb-memory-observation.v1' or r.get('ok') is not True or r.get('read_profile')!='bess-client-diagnostics':raise ValueError('fallback requires successful fixed raw diagnostic reader evidence')
    old=r.get('target',{})
    if target.get('vidpid')!='0471:a531' or old.get('vidpid')!=target.get('vidpid') or old.get('linux_device')!=target.get('linux_device') or r.get('requested_linux_device')!=target.get('linux_device'):raise ValueError('fallback USB BUS/VIDPID differs from current session')
    decoded=memory.parse_read_response(bytes.fromhex(r['transport_record']['response_hex']),request=bytes.fromhex(r['request_hex']),profile='bess-client-diagnostics')
    if not decoded['ok'] or decoded.get('reserved_u16') or decoded.get('flags_u8') or decoded['data_hex']!=r.get('data_hex'):raise ValueError('fallback raw diagnostic correlation/data mismatch')
    state=observer.decode_diagnostics(list(struct.unpack('<32H',bytes.fromhex(decoded['data_hex']))))
    if state['engine']['state']['code'] not in (14,15) or not any(state['engine'][k]['code']==4 for k in ('p_outcome','q_outcome')):raise ValueError('fallback is not guarded UNKNOWN/PARTIAL')
    return state,{'path':str(p),'sha256':hashlib.sha256(raw).hexdigest(),'target':old,'scope':'pre-STOP saved lock; same USB location only; historical UNKNOWN unresolved'}

def reset_session(*,execute=False,operator_authorized=False,metadata_object=None,unknown_evidence=None,locked_diagnostics_evidence=None,linux_device=None,backend_factory=None,lease_directory=None,detach_kernel_driver=False):
    """Reset only legacy magic once after STOP/header/UNKNOWN-lock guards.

    Requires explicit operator authorization plus immutable historical UNKNOWN
    evidence. One device lease/session; 15s total and1s/transfer. A failed write
    or readback staysunknown without retry. No RUN/CPU write/network/oldQ replay.
    """
    report={'schema':'plcidf.operator-session-reset.v1','ok':False,'status':'preview','stage':'preflight','operator_authorized':operator_authorized,'historical_unknown_reconciled':False,'automatic_retries':0,'reconnects':0,'cpu_commands':0,'network_operations':0,'device_access':False,'plc_change_possible':False,'requests':[],'request_outcome':'not_sent','control_writes_started':0,'control_writes_acknowledged':0}
    try:
        if type(execute) is not bool or type(operator_authorized) is not bool:raise ValueError('explicit boolean flags required')
        report['write_preview']=build_request('reset-magic',0).hex()
        if not execute:return dict(report,ok=True)
        if not operator_authorized:raise ValueError('explicit operator authorization required')
        report['metadata']=validate_metadata(metadata_object)
        p=Path(unknown_evidence);raw=p.read_bytes();history=json.loads(raw)
        if history.get('previous_write_outcome_preserved')!='UNKNOWN; not relabeled rejected or not applied':raise ValueError('historical UNKNOWN evidence marker differs')
        report['historical_unknown_evidence']={'path':str(p),'sha256':hashlib.sha256(raw).hexdigest()}
        bus,address=application.native._location(linux_device)
        sequence=secrets.randbits(16)
        def ex(s,step):
            nonlocal sequence
            sequence=(sequence+1)&65535
            return s.exchange(step,sequence=sequence)
        with application.native.ResourceLease(f'device:linux-usb:{bus}:{address}',directory=lease_directory,purpose='explicit operator legacy session restart') as lease:
            report['lease_token']=lease.record['token'];report['device_access']=True
            with _OperatorSession(device=linux_device,timeout_ms=1000,deadline=time.monotonic()+15,report=report,writing=True,backend_factory=backend_factory,detach_kernel_driver=detach_kernel_driver) as s:
                cpu=ex(s,'read-cpu');report['cpu_before']=cpu
                if not cpu['ok'] or cpu.get('raw_value')!=0:raise ValueError('CPU must already be STOP')
                before=ex(s,'read-header');header=bytes.fromhex(before['data_hex']);report['header_before']=before
                if header!=struct.pack('<II',0x42434c50,4):raise ValueError('old legacy magic/version mismatch')
                diag=ex(s,'read-diagnostics');diag_bytes=bytes.fromhex(diag['data_hex'])
                if diag_bytes==bytes(64) and locked_diagnostics_evidence is not None:
                    state,proof=locked_evidence(locked_diagnostics_evidence,report['target'])
                    report['pre_stop_locked_diagnostics_evidence']=proof
                    report['current_diagnostics_all_zero_after_stop']=True
                else:
                    state=observer.decode_diagnostics(list(struct.unpack('<32H',diag_bytes)))
                report['locked_before']=state
                if state['engine']['state']['code'] not in (14,15) or not any(state['engine'][name]['code']==4 for name in ('p_outcome','q_outcome')):raise ValueError('expected UNKNOWN/PARTIAL guard lock absent')
                if ex(s,'read-cpu').get('raw_value')!=0:raise ValueError('CPU STOP changed before magic write')
                ex(s,'reset-magic')
                after=ex(s,'read-header');report['header_after']=after
                if bytes.fromhex(after['data_hex'])!=struct.pack('<II',0,4):raise ValueError('independent magic0/version4 readback mismatch')
                if ex(s,'read-cpu').get('raw_value')!=0:raise ValueError('CPU STOP changed after reset')
            if report.get('cleanup_errors') or report.get('release_rc')!=0 or report.get('kernel_driver_reattach_rc',0)!=0:raise ValueError('USB cleanup failed')
        report.update(ok=True,status='operator-magic-reset-readback-verified',stage='complete')
    except (Exception,KeyboardInterrupt) as error:
        report.update(status='unknown' if report['plc_change_possible'] else 'failed',error=str(error))
    return report

def main(argv=None):
    """Local preview by default; caller manages USB attachment and stopped CPU."""
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--execute',action='store_true');p.add_argument('--operator-authorized',action='store_true')
    p.add_argument('--metadata-object');p.add_argument('--unknown-evidence');p.add_argument('--linux-device');p.add_argument('--detach-kernel-driver',action='store_true')
    p.add_argument('--locked-diagnostics-evidence',help='validated pre-STOP snapshot fallback only for exactly64 zero current diagnostic bytes')
    a=p.parse_args(argv);r=reset_session(execute=a.execute,operator_authorized=a.operator_authorized,metadata_object=a.metadata_object,unknown_evidence=a.unknown_evidence,locked_diagnostics_evidence=a.locked_diagnostics_evidence,linux_device=a.linux_device,detach_kernel_driver=a.detach_kernel_driver)
    print(json.dumps(r,ensure_ascii=False,allow_nan=False));return 0 if r['ok'] else 1
if __name__=='__main__':raise SystemExit(main())
