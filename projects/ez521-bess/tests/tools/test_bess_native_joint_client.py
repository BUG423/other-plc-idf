"""Execute joint native MAIN with real generated QP/safety and TCP engine.

Only vendor FB dispatch/physical memory are fake. Complete generated ST,
protocol state, per-channel ACK history, zero bench provision, nominal timing,
and publication are real source; these tests perform no network or device IO.
"""
from pathlib import Path
import importlib.util
import shutil
import subprocess
import pytest

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('_joint_native_test_shell',
    Path(__file__).with_name('test_bess_native_client_main.py'))
legacy=importlib.util.module_from_spec(spec);spec.loader.exec_module(legacy)
PREFIX=legacy.HARNESS.split('int main(',1)[0]
PREFIX=PREFIX.replace('"bess_native_client_main.c"','"bess_native_joint_client_main.c"')
PREFIX=PREFIX.replace('assert(!s.control.mailbox.XRESETPENDING.value);','assert(s.control.monitor.submissions<=s.control.monitor.source_frames);')
# Startup now confirms a zero pair before the first optimizer scan. Control
# scan count excludes that initialization interval; MAIN remains continuous.
PREFIX=PREFIX.replace('assert(s.control.monitor.scans==(PLCIDF_CLIENT_READ_ONLY_PROBE ? 0 : s.scans));',
    'assert(s.control.monitor.scans<=s.scans);')
PREFIX=PREFIX.replace('static unsigned terminal_connect_failures;','static unsigned terminal_connect_failures,drop_q_ack;')
PREFIX=PREFIX.replace('if(drop_p_ack && address==28)wire_length=0;',
    'if((drop_p_ack && address==28) || (drop_q_ack && address==32))wire_length=0;')
HARNESS=PREFIX+r'''
static float context_real(unsigned i) {
    union {uint32_t bits;float value;} real;
    real.bits=pubu32(PLCIDF_CLIENT_IO+120,i);return real.value;
}
static void until_cycles(unsigned target) {
    for(unsigned i=0;i<4000;i++) {
        scan(i%4);struct client_state s=load_state();
        if(s.engine.monitor.completed_cycles>=target)return;
        assert(s.engine.monitor.state!=BESS_MB_UNKNOWN_LOCKED && s.engine.monitor.state!=BESS_MB_PARTIAL_LOCKED && s.engine.monitor.state!=BESS_MB_FAULT_LOCKED);
    }assert(0);
}
int main(int argc,char**argv) {
    assert(argc==2);unsigned scenario=(unsigned)atoi(argv[1]);
    memset((void*)PLCIDF_CLIENT_STORE,0xa5,4000);
    measurements[0]=.8870623427297492;measurements[1]=1.9578836876427383;
    measurements[2]=.2789434263794131;measurements[3]=1.6398096405721376;
    measurements[4]=.6;measurements[5]=0;measurements[6]=0;
    if(PLCIDF_CLIENT_TARGET_DISPATCH_RETURN==1)dispatch_one=1;
    if(scenario==0) {measurements[0]=1;measurements[1]=.5;measurements[2]=.2;measurements[3]=.5;}
    if(scenario==3)drop_p_ack=1;
    if(scenario==4)drop_q_ack=1;
    if(scenario==5)late_server_until=350;
    if(scenario==8)terminal_connect_failures=3;
    if(scenario==9)measurements[4]=0;
    if(scenario==6) {
        struct client_state prior;memset(&prior,0,sizeof(prior));
        prior.magic=UINT32_C(0x424a4c50);prior.version=1;
        prior.engine.monitor.state=BESS_MB_UNKNOWN_LOCKED;
        prior.engine.monitor.p_outcome=BESS_MB_UNKNOWN;save_state(&prior);
    }
    if(scenario==7)measurements[0]=8604.685619;
    scan(0);struct client_state s=load_state();
    assert(s.magic==UINT32_C(0x424a4c50) && s.version==PLCIDF_CLIENT_STATE_VERSION);
    assert(sizeof(struct client_state)<=4000);
#ifdef PLCIDF_SYMBOLS_V4
    assert(s.version==4);
    assert(!memcmp((const void *)(PLCIDF_CLIENT_STORE+1080),joint_symbols,1120));
    /* Directory available before the first successful FC03. No samples yet. */
    assert(!memcmp((const void *)(PLCIDF_CLIENT_STORE+2200),"\0\0\0\0",4));
#endif
    if(scenario==3 || scenario==4) {
        for(unsigned i=0;i<1000;i++) {
            scan(i%3);s=load_state();
            if(s.engine.monitor.state==BESS_MB_UNKNOWN_LOCKED)break;
        }
        assert(s.engine.monitor.state==BESS_MB_UNKNOWN_LOCKED);
        /* New requirement: bounded session reset, then a fresh read and
         * confirmed zero bootstrap before invoking the real optimizer. */
        unsigned oldread=read_requests;
        drop_p_ack=drop_q_ack=0;
        abandoned_p=scenario==3?1:0;
        for(unsigned i=0;i<180;i++) {scan(i%3);assert(read_requests==oldread);}
        for(unsigned i=0;i<2000;i++) {
            scan(i%3);s=load_state();
            if(s.engine.monitor.completed_cycles>=2)break;
        }
        assert(read_requests>oldread && s.startup_zero_acked);
        assert(s.engine.monitor.completed_cycles>=2 && s.control.monitor.submissions>=1);
        assert(command_p>0 && command_q>0);
        return 0;
    }
    if(scenario==7) {
        for(unsigned i=0;i<500;i++)scan(i%3);
        assert(p_requests==0 && q_requests==0);
        measurements[0]=.8870623427297492;
    }
    until_cycles(1);s=load_state();
    assert(command_p==0 && command_q==0 && s.startup_zero_acked);
    assert(s.control.monitor.submissions==0); /* First pair is initialization. */
    until_cycles(2);s=load_state();
    assert(s.control.monitor.submissions==1 && p_requests==2 && q_requests==2);
    assert(s.control.monitor.solver_status==0 && s.control.monitor.safety_status==0);
    assert(s.control.monitor.mode==0); /* JOINT_OPTIMIZED, not legacy normal. */
    volatile uint8_t *context=PLCIDF_CLIENT_IO+120;
    assert(pubu32(context,0)==pubu32(context,38));
    assert(pubu32(context,0)==pubu32(PLCIDF_CLIENT_DIAG,0));
    assert(pubword(context,2)==1 && pubword(context,3)==0 && pubword(context,4)==0);
    assert(pubword(context,5)==(7u|(PLCIDF_CLIENT_SLX_BESS_MODEL?16u:0u)));
    assert(pubu32(context,6)==s.control.monitor.last_generation);
#ifdef PLCIDF_TRACE_V3
    uint32_t trace[416];
    memcpy(trace,(const void *)(PLCIDF_CLIENT_STORE+2200),sizeof(trace));
    assert(trace[0]==s.control.monitor.last_generation && trace[415]==trace[0]);
    float captured;
    memcpy(&captured,&trace[5],4);
    assert(captured==s.control.monitor.used_values[0]);
#ifdef PLCIDF_SYMBOLS_V4
    /* Emit only the synthetic harness's in-memory debug region to the test. */
    assert(fwrite((const void *)(PLCIDF_CLIENT_STORE+1080),1,2784,stdout)==2784);
#endif
#endif
    assert(context_real(8)==.2f && context_real(24)==0 && context_real(26)==0);
    for(unsigned i=0;i<7;i++)assert(context_real(10+2*i)==s.control.monitor.used_values[i]);
    assert(context_real(28)==s.control.monitor.optimizer_p && context_real(30)==s.control.monitor.optimizer_q);
    assert(context_real(32)==command_p && context_real(34)==command_q);
    assert(pubword(context,36)>0 && pubword(context,36)<=726);
    assert(pubword(context,37)==s.control.monitor.read_transaction_id && pubword(context,37)>0);
    if(scenario==0)assert(command_p==0 && command_q==0);
    else {assert(command_p>.159 && command_p<.161);assert(command_q>.079 && command_q<.081);}
    if(scenario==5)assert(starts[0]>=2 && s.engine.monitor.read_recoveries>0);
    if(scenario==8)assert(starts[0]>=4 && s.engine.monitor.read_recoveries>=3);
    if(scenario==9) {
        assert(PLCIDF_CLIENT_SLX_BESS_MODEL && s.control.monitor.feedback_estimated);
        assert(s.bess_model.p_ess>0 && s.bess_model.q_ess>0);
    }
    if(scenario==2) {
        /* Previous P ACK is nonzero. New SOC forbids that direction; a failed
         * normal QP must not strand it. Real safety ST emits explicit P0. */
        measurements[4]=.11;
        until_cycles(3);s=load_state();
        assert(command_p==0 && s.acknowledged_p==0);
        assert(s.control.monitor.mode==1 && s.control.monitor.safety_status==3);
    }
    if(!PLCIDF_CLIENT_MAX_CYCLES && scenario!=2) {
        until_cycles(4);s=load_state();
        assert(s.control.monitor.submissions+1==s.engine.monitor.read_generation);
        assert(s.control.monitor.source_frames==s.control.monitor.submissions);
    }
    return 0;
}
'''

@pytest.fixture(scope='module', params=['original', 'fbd'])
def actual_joint_main(tmp_path_factory, request):
    matiec=Path.home()/'.cache/plcidf/matiec';cc=shutil.which('cc')
    if not cc or not (matiec/'bin/iec2c').is_file():pytest.skip('existing host compiler and MatIEC required')
    path=tmp_path_factory.mktemp('joint-native-main');generated=path/'generated';generated.mkdir()
    source=path/'combined.st';source.write_bytes((ROOT/'application/variants/open_linux/bess_joint_pq/safety.st').read_bytes()+b'\n'+(ROOT/'application/variants/open_linux/bess_joint_pq/main.st').read_bytes())
    if request.param == 'fbd':
        # Feed both reconstructed FBs to the same C adapter and network harness.
        from plc_idf.fbd_flow import from_ld, import_graph
        from plc_idf.plcopen_ld import export_plcopen
        graph = from_ld(export_plcopen(source.read_text())['xml'])
        source.write_text(import_graph(graph)['source'])
    p=subprocess.run([str(matiec/'bin/iec2c'),'-I',str(matiec/'lib'),'-T',str(generated),str(source)],text=True,capture_output=True,timeout=30);assert p.returncode==0,p.stderr
    if request.param == 'original':
        from demo.runtime import directory_header
        csv = "X0\t0x1\t-\t1\nS1.AI0\t0x31\t-\t16".encode("utf16")
        (generated/'joint_symbols.h').write_text(directory_header(csv))
    h=path/'harness.c';h.write_text(HARNESS);bins={}
    for mode in ('single','continuous','target-one','model','trace','directory'):
        if mode=='directory' and request.param!='original':
            continue  # The header digest is specific to the exact original ST input.
        binary=path/mode
        debug = ['-DPLCIDF_TRACE_V3=1'] if mode in ('trace','directory') else []
        if mode=='directory':
            debug.append('-DPLCIDF_SYMBOLS_V4=1')
        args=[cc,*debug,'-std=c11','-O2','-fno-math-errno','-fsanitize=undefined','-fno-sanitize-recover=all',
            '-Werror=implicit-function-declaration','-Werror=incompatible-pointer-types','-DPLCIDF_CLIENT_ENABLE=1',
            f'-DPLCIDF_CLIENT_MAX_CYCLES={2 if mode=="single" else 0}',
            f'-DPLCIDF_CLIENT_TARGET_DISPATCH_RETURN={1 if mode=="target-one" else 0}',
            f'-DPLCIDF_CLIENT_SLX_BESS_MODEL={1 if mode=="model" else 0}',
            '-DPLCIDF_CLIENT_STARTUP_RECONNECT=1','-I',str(ROOT/'tools'),'-I',str(generated),'-I',str(matiec/'lib/C'),
            str(h),*[str(ROOT/'tools'/(stem+'.c')) for stem in ('bess_native_modbus_client','bess_native_raw_tcp_hal',
                'bess_native_joint_control_adapter','bess_native_bess_model')],'-lm','-o',str(binary)]
        p=subprocess.run(args,text=True,capture_output=True,timeout=30);assert p.returncode==0,p.stderr[-8000:]
        bins[mode]=binary
    return bins

@pytest.mark.parametrize('mode,scenario',[
    ('trace',1),('single',0),('single',1),('continuous',1),('target-one',1),('continuous',2),
    ('continuous',3),('continuous',4),('continuous',5),('continuous',6),
    ('continuous',7),('continuous',8),('model',9)])
def test_complete_real_joint_main(actual_joint_main,mode,scenario):
    p=subprocess.run([str(actual_joint_main[mode]),str(scenario)],text=True,capture_output=True,timeout=10)
    assert p.returncode==0,p.stderr


def test_runtime_from_generated_main(actual_joint_main):
    """Decode the exact directory and values emitted by the compiled ST pair."""
    import struct
    import time
    from demo import runtime, points
    if 'directory' not in actual_joint_main:
        # FBD rebuild has a different source identity and uses trace v3 only.
        assert 'trace' in actual_joint_main
        return
    for scenario in (1, 5, 8):
        result = subprocess.run([str(actual_joint_main['directory']), str(scenario)],
                                capture_output=True, timeout=10, check=True)
        assert len(result.stdout) == 2784

        class Memory:
            def _read_reply(self, req, *, maximum, deadline):
                address, bits = struct.unpack_from('<II',req,14)
                start = (address-0x00407D00)//8-1080
                assert req[8] == 1 and req[3] == 3 and 0 <= start < len(result.stdout)
                data = result.stdout[start:start+bits//8]
                return struct.pack('<H', maximum)+req[2:8]+b'\x02'+req[9:]+data

        profile = {"notes":[], "allow_device_map":True}
        trace = runtime.observe(Memory(), time.monotonic()+1, 4, profile)
        assert profile["source_match"] and profile["st"] == points.ST
        assert profile["_device_reads"] == {"X0":(1,1,"BOOL"), "S1.AI0":(49,16,"WORD")}
        assert len(trace["values"]) == 413 and not profile["notes"]
        assert trace["values"]["FB_BESS_JOINT_PQ.rVpu"] == pytest.approx(.88706234)
        assert all(value is not None for value in trace["values"].values())


def test_builder_requires_explicit_provision_before_creating_output(tmp_path):
    spec=importlib.util.spec_from_file_location('_test_joint_builder',ROOT/'tools/compile_bess_joint_native_application.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    out=tmp_path/'forbidden'
    with pytest.raises(ValueError,match='zero-initialization'):
        module.build(source='none',safety_source='none',output_dir=out)
    assert not out.exists()
