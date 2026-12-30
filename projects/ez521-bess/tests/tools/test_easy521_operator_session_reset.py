"""Fixed operator reset with fake USB; no hardware or network operation."""
import json
import struct
import pytest
from tools import easy521_operator_session_reset as tool
from tests.tools.test_easy521_set_simulator_network import base


class ResetUsb(base.ScopedDriverUsb):
    def __init__(self, *, running=False, bad_write=False, header_wrong=False, zero_diag=False, **kwargs):
        super().__init__(**kwargs)
        self.running,self.bad_write,self.header_wrong=running,bad_write,header_wrong
        self.magic=0x42434c50
        self.reset_count=0
        self.zero_diag=zero_diag

    def _bulk_transfer(self,handle,endpoint,data,length,transferred,timeout):
        assert 0<timeout<=1000
        if endpoint==2:
            self.sent.append(bytes(data[:length]));base.set_pointer(transferred,base.C.c_int,length);return 0
        request=self.sent[-1];sequence=int.from_bytes(request[4:6],'little')
        if request[3]==1:
            response=struct.pack('<HBBHHBB',11,1,1,sequence,0,5,0)+bytes([int(self.running)])
        elif request[8]==2:
            assert request==tool.build_request('reset-magic',sequence)
            self.reset_count+=1
            if self.bad_write:
                base.set_pointer(transferred,base.C.c_int,0);return -7
            self.magic=0
            response=struct.pack('<HBBHHB',9,1,3,sequence,0,6)
        else:
            address=int.from_bytes(request[14:18],'little')
            if address==0x00407D00:
                payload=struct.pack('<II',self.magic,3 if self.header_wrong else 4)
            else:
                assert address==0x00400dc0
                words=[0]*32;words[1]=words[31]=55;words[2]=1;words[3]=15
                words[14]=2;words[15]=4;payload=struct.pack('<32H',*words)
                if self.zero_diag:payload=bytes(64)
            response=struct.pack('<HBBHHBBIII',22+len(payload),1,3,sequence,0,2,0,1,address,len(payload)*8)+payload
        for i,b in enumerate(response):data[i]=b
        base.set_pointer(transferred,base.C.c_int,len(response));return 0


def run(tmp_path,monkeypatch,fake,**options):
    monkeypatch.setattr(tool,'validate_metadata',lambda p:{'verified_test_binding':True})
    history=tmp_path/'unknown.json'
    history.write_text(json.dumps({'previous_write_outcome_preserved':'UNKNOWN; not relabeled rejected or not applied'}))
    before=history.read_bytes()
    result=tool.reset_session(execute=True,operator_authorized=True,metadata_object='test',unknown_evidence=history,linux_device='001:004',backend_factory=lambda:tool.application.native.Libusb1Transport(library=fake),lease_directory=tmp_path/'leases',detach_kernel_driver=True,**options)
    assert history.read_bytes()==before
    return result


def test_preview_and_authorization_never_access_device():
    assert tool.reset_session()['status']=='preview'
    result=tool.reset_session(execute=True)
    assert result['status']=='failed' and not result['device_access']


def test_exact_one_reset_and_independent_readback(tmp_path,monkeypatch):
    fake=ResetUsb();result=run(tmp_path,monkeypatch,fake)
    assert result['ok'],result
    assert fake.reset_count==1 and len(fake.sent)==7
    assert result['control_writes_started']==result['control_writes_acknowledged']==1
    assert result['historical_unknown_reconciled'] is False
    assert result['cpu_commands']==result['network_operations']==0


@pytest.mark.parametrize('options',[{'running':True},{'header_wrong':True}])
def test_stop_or_header_mismatch_refuses_write(tmp_path,monkeypatch,options):
    fake=ResetUsb(**options);result=run(tmp_path,monkeypatch,fake)
    assert not result['ok'] and not result['plc_change_possible'] and fake.reset_count==0


def test_unknown_write_stops_without_replay_or_readback(tmp_path,monkeypatch):
    fake=ResetUsb(bad_write=True);result=run(tmp_path,monkeypatch,fake)
    assert result['status']=='unknown' and fake.reset_count==1 and len(fake.sent)==5


def test_ack_strict_and_named_allowlist():
    assert tool.build_request('reset-magic',1).hex()=='1a00010301000000020001000000007d40002000000000000000'
    for reply in (bytes(9),struct.pack('<HBBHHB',9,1,3,2,0,6),struct.pack('<HBBHHB',9,1,3,1,0,2)):
        with pytest.raises(ValueError):tool.decode_response(reply,step='reset-magic',sequence=1)
    with pytest.raises(ValueError):tool.build_request('write-arbitrary',1)


def saved_lock(tmp_path, *, device='001:004',state=15):
    words=[0]*32;words[1]=words[31]=55;words[2]=1;words[3]=state;words[14]=2;words[15]=4
    payload=struct.pack('<32H',*words)
    request=tool.memory.build_read_request(profile='bess-client-diagnostics',sequence=88)
    response=struct.pack('<HBBHHBBIII',86,1,3,88,0,2,0,1,0x00400dc0,512)+payload
    record={'schema':'plcidf.usb-memory-observation.v1','ok':True,'read_profile':'bess-client-diagnostics',
        'target':{'linux_device':device,'vidpid':'0471:a531'},'requested_linux_device':device,
        'request_hex':request.hex(),'data_hex':payload.hex(),'transport_record':{'response_hex':response.hex()}}
    p=tmp_path/'locked.json';p.write_text(json.dumps({'report':record}));return p


def test_zero_after_stop_requires_same_location_guarded_saved_lock(tmp_path,monkeypatch):
    fake=ResetUsb(zero_diag=True)
    result=run(tmp_path,monkeypatch,fake,locked_diagnostics_evidence=saved_lock(tmp_path))
    assert result['ok'],result
    assert fake.reset_count==1 and result['current_diagnostics_all_zero_after_stop']
    assert result['pre_stop_locked_diagnostics_evidence']['sha256']


@pytest.mark.parametrize('options',[{'device':'001:006'},{'state':11}])
def test_zero_fallback_foreign_bus_or_nonlock_is_rejected(tmp_path,monkeypatch,options):
    fake=ResetUsb(zero_diag=True)
    result=run(tmp_path,monkeypatch,fake,locked_diagnostics_evidence=saved_lock(tmp_path,**options))
    assert not result['ok'] and not result['plc_change_possible'] and fake.reset_count==0
