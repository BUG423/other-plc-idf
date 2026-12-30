"""Actual loopback TCP/server and independent wire/plant tests; no PLC I/O."""
import contextlib
import json
import math
from pathlib import Path
import socket
import struct
import threading
import time

import pytest

from tools import bess_pc_simulator as tool

NORMAL = [1., .5, .2, .5, .6, 0., 0.]
LOW = [.8870623427, 1.9578836876, .2789434264, 1.6398096406, 0., 0., 0.]


def packet(tid, pdu, unit=1):
    return struct.pack('>HHHB', tid, 0, len(pdu)+1, unit)+pdu


def read_pdu(address=0, count=28):
    return struct.pack('>BHH', 3, address, count)


def write_pdu(address, value):
    return struct.pack('>BHHB', 16, address, 4, 8)+struct.pack('>d', value)


def receive(conn):
    def exact(n):
        out=b''
        while len(out)<n:
            part=conn.recv(n-len(out))
            if not part:
                return None
            out+=part
        return out
    header=exact(7)
    if header is None:return None
    tid,protocol,length,unit=struct.unpack('>HHHB',header)
    body=exact(length-1)
    return tid,protocol,unit,body


@contextlib.contextmanager
def running(tmp_path, config=None, *, control=False):
    conf=config or {'mode':'fixture','values':NORMAL,'control_id':'normal'}
    path=tmp_path/'control.json'
    if control:tool.atomic_json(path,conf)
    server=tool.BenchServer(host='127.0.0.1',port=0,duration_s=4,
        output_dir=tmp_path/'server',control_file=path if control else None,
        initial_config=conf)
    result=[]
    thread=threading.Thread(target=lambda:result.append(server.run()),daemon=True)
    thread.start()
    deadline=time.monotonic()+2
    while time.monotonic()<deadline and server.status=='starting':time.sleep(.005)
    assert server.status=='listening'
    try:yield server,path
    finally:
        server.stopping=True
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert result and result[0]['ok'],result


def connect(server):
    conn=socket.create_connection(server.address,timeout=1)
    conn.settimeout(1)
    return conn


def test_actual_fragmented_fc03_keeps_tid_and_seven_big_endian_doubles(tmp_path):
    with running(tmp_path) as (server,_):
        with connect(server) as conn:
            req=packet(0x1234,read_pdu())
            conn.sendall(req[:3]);conn.sendall(req[3:8]);conn.sendall(req[8:])
            tid,proto,unit,pdu=receive(conn)
            assert (tid,proto,unit)==(0x1234,0,1)
            assert pdu[:2]==b'\x03\x38'
            assert list(struct.unpack('>7d',pdu[2:]))==NORMAL
    events=[json.loads(x) for x in (tmp_path/'server/events.jsonl').read_text().splitlines()]
    event=next(x for x in events if x['kind']=='modbus_request')
    assert event['request_hex']==req.hex() and event['reply_outcome']=='sent'
    assert event['plc_received_reply_verified'] is False


def test_each_fc16_is_applied_then_acknowledged_and_read_back_exactly(tmp_path):
    with running(tmp_path) as (server,_):
        with connect(server) as conn:
            for tid,address,value in [(1,28,.16),(2,32,.08)]:
                conn.sendall(packet(tid,write_pdu(address,value)))
                assert receive(conn)==(tid,0,1,struct.pack('>BHH',16,address,4))
            for tid,address,count,expected in [(3,28,8,[.16,.08]),(4,28,4,[.16]),(5,32,4,[.08])]:
                conn.sendall(packet(tid,read_pdu(address,count)))
                _,_,_,pdu=receive(conn)
                assert pdu[:2]==bytes([3,count*2])
                assert list(struct.unpack('>'+'d'*len(expected),pdu[2:]))==expected
            assert server.sim.commands==[.16,.08]
            assert server.pairs==1
    result=json.loads((tmp_path/'server/summary.json').read_text())
    assert result['p_writes']==result['q_writes']==1
    assert not result['pc_strategy_execution'] and not result['device_usb_access']


@pytest.mark.parametrize('pdu,code',[
    (read_pdu(1,28),2),(read_pdu(0,27),2),(b'\x03\x00',3),
    (write_pdu(29,.1),2),(write_pdu(28,float('nan')),3),
    (write_pdu(28,.9),3),(write_pdu(32,-.1),3),(b'\x06\x00\x01\x00\x00',1),
])
def test_bad_requests_return_exception_without_changing_setpoints(tmp_path,pdu,code):
    with running(tmp_path) as (server,_):
        with connect(server) as conn:
            conn.sendall(packet(7,pdu))
            assert receive(conn)==(7,0,1,bytes([pdu[0]|0x80,code]))
        assert server.sim.commands==[0,0]


def test_proxy_plant_responds_after_command_without_executing_controller():
    sim=tool.Simulator({'mode':'proxy','scenario':'healthy','feedback':'bess'},now=0)
    before=sim.snapshot(0)
    sim.response(1,write_pdu(28,.8),0)
    sim.response(1,write_pdu(32,.4),0)
    after=sim.snapshot(.2)
    assert after[0]>before[0] and after[1]<before[1] and after[2]<before[2]
    assert .1<after[4]<.6 and 0<after[5]<.8 and 0<after[6]<.4
    assert after[3]<before[3]


def test_chart58_first_step_exponential_and_soc_energy_sign():
    p=tool.Plant()
    p.step(.8,.4)
    assert p.p==pytest.approx(.8*(1-math.exp(-.005/.1)))
    assert p.q==pytest.approx(.4*(1-math.exp(-.005/.05)))
    assert p.soc<.6
    p=tool.Plant();p.step(-.8,0)
    assert p.soc>.6


def test_fixture_allows_recorded_outlier_for_plc_rejection_not_silent_clamping():
    values=[8604.6856,-.236,-27.394,119.20,0,0,0]
    sim=tool.Simulator({'mode':'fixture','values':values},now=0)
    body,audit=sim.response(1,read_pdu(),0)
    assert list(struct.unpack('>7d',body[2:]))==values
    assert audit['values']==values


def test_zero_feedback_mode_and_explicit_reset_only_change_on_config_apply():
    sim=tool.Simulator({'mode':'proxy','feedback':'zeros'},now=0)
    sim.response(1,write_pdu(28,.4),0)
    assert sim.snapshot(.2)[4:]==[0,0,0]
    assert sim.commands[0]==.4
    sim.set_config({'mode':'proxy','feedback':'bess','reset_state':True,
        'reset_commands':True,'initial_soc':.1201},.2)
    assert sim.commands==[0,0] and sim.plant.soc==.1201
    sim.response(1,write_pdu(28,.1),.2)
    sim.snapshot(.4)
    assert sim.commands[0]==.1 and sim.plant.p>0


def test_live_atomic_control_update_is_visible_and_repeated_file_does_not_reset(tmp_path):
    config={'mode':'proxy','feedback':'bess','reset_commands':True,'reset_state':True,'control_id':'a'}
    with running(tmp_path,config,control=True) as (server,path):
        with connect(server) as conn:
            conn.sendall(packet(1,write_pdu(28,.1)));receive(conn)
            conn.sendall(packet(2,read_pdu(28,4)))
            assert struct.unpack('>d',receive(conn)[3][2:])==(.1,)
            # Same file is reread many times: one-shot resets must not repeat.
            conn.sendall(packet(3,read_pdu(28,4)))
            assert struct.unpack('>d',receive(conn)[3][2:])==(.1,)
            tool.atomic_json(path,{'mode':'fixture','values':LOW,'control_id':'b'})
            conn.sendall(packet(4,read_pdu()))
            assert list(struct.unpack('>7d',receive(conn)[3][2:]))==LOW


def test_pause_happens_only_on_next_read_after_full_reply_pair_and_new_id_resumes(tmp_path):
    config={'mode':'fixture','values':NORMAL,'control_id':'case-a','pause_after_pairs':1}
    with running(tmp_path,config,control=True) as (server,path):
        with connect(server) as conn:
            for tid,addr,value in [(1,28,.16),(2,32,.08)]:
                conn.sendall(packet(tid,write_pdu(addr,value)))
                assert receive(conn)[3]==struct.pack('>BHH',16,addr,4)
            conn.sendall(packet(3,read_pdu()))
            conn.settimeout(.1)
            with pytest.raises(socket.timeout):receive(conn)
            assert server.paused and server.pairs==1
            ready=json.loads((tmp_path/'server/ready.json').read_text())
            assert ready['read_paused'] and ready['completed_reply_pairs']==1
            tool.atomic_json(path,{'mode':'fixture','values':LOW,'control_id':'case-b'})
            conn.settimeout(1)
            assert list(struct.unpack('>7d',receive(conn)[3][2:]))==LOW
            assert server.pairs==0 and not server.paused


def test_deliberately_lost_write_reply_preserves_applied_value_and_unknown_evidence(tmp_path):
    config={'mode':'fixture','values':NORMAL,'drop_write_reply':'P'}
    with running(tmp_path,config) as (server,_):
        with connect(server) as conn:
            conn.sendall(packet(91,write_pdu(28,.16)))
            assert receive(conn) is None
        assert server.sim.commands==[.16,0] and server.command_responses_unknown==1
    events=[json.loads(x) for x in (tmp_path/'server/events.jsonl').read_text().splitlines()]
    write=next(x for x in events if x.get('kind')=='modbus_request')
    assert write['applied_to_proxy_setpoint'] and write['reply_outcome']=='deliberately_withheld'


def test_history_payload_must_match_manifest_and_complete_wire_values(tmp_path):
    path=tmp_path/'history.json'
    tool.atomic_json(path,{'frames':[{'id':'frame-a','values':LOW,'payload_hex':tool.values64(LOW).hex(),'origins':[]}]})
    sim=tool.Simulator({'mode':'history','history_manifest':str(path),'frame_id':'frame-a'},now=0)
    assert sim.snapshot(0)==LOW
    data=json.loads(path.read_text());data['frames'][0]['values'][0]=1
    tool.atomic_json(path,data)
    with pytest.raises(ValueError,match='recorded complete wire payload'):
        tool.Simulator.validate({'mode':'history','history_manifest':str(path),'frame_id':'frame-a'})


def test_preview_does_not_construct_listener_or_output(tmp_path,monkeypatch,capsys):
    monkeypatch.setattr(socket,'socket',lambda *a,**k:pytest.fail('preview opened socket'))
    out=tmp_path/'server'
    assert tool.main(['--output-dir',str(out),'--duration-s','300'])==0
    assert json.loads(capsys.readouterr().out)['socket_opened'] is False
    assert not out.exists()


def test_bounded_service_exits_and_preserves_ready_summary(tmp_path):
    server=tool.BenchServer(host='127.0.0.1',port=0,duration_s=.1,output_dir=tmp_path/'short')
    result=server.run()
    assert result['ok'] and result['status']=='completed'
    assert json.loads((tmp_path/'short/summary.json').read_text())['run_id']==result['run_id']


def test_last_request_limit_still_acknowledges_last_write(tmp_path):
    server=tool.BenchServer(host='127.0.0.1',port=0,duration_s=3,
        max_requests=1,output_dir=tmp_path/'one')
    reports=[]
    thread=threading.Thread(target=lambda:reports.append(server.run()),daemon=True)
    thread.start()
    deadline=time.monotonic()+1
    while time.monotonic()<deadline and server.status=='starting':time.sleep(.005)
    with connect(server) as conn:
        conn.sendall(packet(123,write_pdu(28,.12)))
        assert receive(conn)==(123,0,1,struct.pack('>BHH',16,28,4))
    thread.join(timeout=1)
    assert not thread.is_alive() and reports[0]['ok']
    assert reports[0]['p_writes']==1 and reports[0]['command_reply_unknown']==0


def test_one_read_disconnect_is_consumed_then_next_connection_reads_normally(tmp_path):
    config={'mode':'fixture','values':NORMAL,'drop_read_responses':1}
    with running(tmp_path,config) as (server,_):
        with connect(server) as conn:
            conn.sendall(packet(1,read_pdu()))
            assert receive(conn) is None
        with connect(server) as conn:
            conn.sendall(packet(2,read_pdu()))
            assert list(struct.unpack('>7d',receive(conn)[3][2:]))==NORMAL
        assert server.sim.commands==[0,0] and server.command_responses_unknown==0


def test_read_delay_is_explicit_bounded_and_not_applied_to_writes(tmp_path):
    config={'mode':'fixture','values':NORMAL,'response_delay_s':.08}
    with running(tmp_path,config) as (server,_):
        with connect(server) as conn:
            started=time.monotonic();conn.sendall(packet(1,read_pdu()));receive(conn)
            assert time.monotonic()-started>=.07
            conn.sendall(packet(2,write_pdu(28,.1)))
            assert receive(conn)[3]==struct.pack('>BHH',16,28,4)


def test_invalid_control_returns_explicit_failure_then_valid_control_recovers(tmp_path):
    with running(tmp_path,control=True) as (server,path):
        with connect(server) as conn:
            tool.atomic_json(path,{'mode':'fixture','values':[1]})
            conn.sendall(packet(1,read_pdu()))
            assert receive(conn)[3]==b'\x83\x04'
            assert server.control_error and server.sim.commands==[0,0]
            tool.atomic_json(path,{'mode':'fixture','values':LOW,'control_id':'valid'})
            conn.sendall(packet(2,read_pdu()))
            assert list(struct.unpack('>7d',receive(conn)[3][2:]))==LOW
            assert server.control_error is None


def test_nonobject_control_is_explicitly_rejected_without_server_crash(tmp_path):
    with running(tmp_path,control=True) as (server,path):
        with connect(server) as conn:
            tool.atomic_json(path,[])
            conn.sendall(packet(1,read_pdu()))
            assert receive(conn)[3]==b'\x83\x04'
            assert 'object' in server.control_error


def test_stop_before_listener_returns_complete_success_report(tmp_path,monkeypatch):
    path=tmp_path/'control.json';tool.atomic_json(path,{'stop':True})
    server=tool.BenchServer(host='127.0.0.1',port=0,duration_s=1,
        control_file=path,output_dir=tmp_path/'stopped')
    monkeypatch.setattr(socket,'socket',lambda *a,**k:pytest.fail('stop opened listener'))
    report=server.run()
    assert report['ok'] and report['status']=='stopped'
    assert json.loads((tmp_path/'stopped/summary.json').read_text())['ok']
