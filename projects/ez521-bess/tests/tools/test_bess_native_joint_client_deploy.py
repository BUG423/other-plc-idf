"""Joint deployment provenance/isolation tests; no host or PLC operations."""
import json
from pathlib import Path
import pytest
from tools import bess_native_client_deploy as legacy
from tools import bess_native_joint_client_deploy as joint
from tests.tools.test_bess_native_client_deploy import fixture, record


@pytest.fixture
def joint_fixture(fixture):
    f=fixture
    roles=(legacy.SOURCE_ROLES-joint.ROLE_REMOVE)|joint.ROLE_ADD
    parent=f['report_path'].parent
    for role in joint.ROLE_ADD:
        path=parent/role
        raw=(b'#define PLCIDF_JOINT_INITIAL_ZERO_PROVISIONED 1\n'
             if role=='bess_native_joint_bench_provision.h' else role.encode())
        path.write_bytes(raw);f['files'][role]=path
    safety=f['files']['joint-safety-st'].read_bytes()
    control=f['files']['joint-controller-st'].read_bytes()
    f['files']['source.st'].write_bytes(safety+b'\n'+control)
    f['report'].update(profile=joint.PROFILE,
        source_sha256=legacy.sha(f['files']['source.st'].read_bytes()),
        bench_initial_zero_provisioned=True,provenance_scope=joint.PROVISION_SCOPE,
        joint_source_composition=dict(parts=['joint-safety-st','joint-controller-st'],separator_hex='0a'))
    f['report']['source_chain']=[record(f['files'][r],r) for r in sorted(roles)]
    f['save']()
    return f


def prepare(f,**kw):
    return joint.prepare(f['report_path'],f['base'],f['output'],**kw)


def refresh(f):
    roles=(legacy.SOURCE_ROLES-joint.ROLE_REMOVE)|joint.ROLE_ADD
    f['report']['source_chain']=[record(f['files'][r],r) for r in sorted(roles)]
    f['report']['source_sha256']=legacy.sha(f['files']['source.st'].read_bytes())
    f['save']()


def test_explicit_provision_required_without_touching_private_core(monkeypatch):
    monkeypatch.setattr(joint,'_core',lambda:pytest.fail('refusal must not load or access external implementation'))
    with pytest.raises(ValueError,match='explicit'):
        joint.validate_candidate('not-used')
    r=joint.perform('download',execute=True)
    assert not r['ok'] and not r['device_access'] and r['request_outcome']=='not_sent'


def test_joint_profile_does_not_mutate_legacy_globals():
    profile,roles=legacy.PROFILE,set(legacy.SOURCE_ROLES)
    c=joint._core()
    assert c.PROFILE==joint.PROFILE and legacy.PROFILE==profile
    assert legacy.SOURCE_ROLES==roles


def test_joint_complete_candidate_and_each_action_preview(joint_fixture):
    f=joint_fixture;prepare(f,bench_initial_zero_provisioned=True)
    manifest=f['output']/'application-candidate.json'
    checked=joint.validate_candidate(manifest,bench_initial_zero_provisioned=True)
    assert json.loads(manifest.read_text())['profile']==joint.PROFILE and len(checked['files'])==18
    for action in ('download','readback'):
        r=joint.perform(action,manifest_path=manifest,credential=bytes(8),bench_initial_zero_provisioned=True)
        assert r['ok'] and r['status']=='preview' and r['device_access'] is False
        rejected=joint.perform(action,manifest_path=manifest,credential=bytes(8),execute=True)
        assert not rejected['ok'] and not rejected['transaction_invoked']


@pytest.mark.parametrize('change',['undeclared','wrong-scope','reverse-order','wrong-join','zero-macro','undef-macro','legacy-profile'])
def test_joint_source_contract_drift_rejected_before_candidate_or_device(joint_fixture,change):
    f=joint_fixture
    if change=='undeclared':f['report']['bench_initial_zero_provisioned']=False
    elif change=='wrong-scope':f['report']['provenance_scope']='PLC-write-ACK'
    elif change=='reverse-order':f['report']['joint_source_composition']['parts'].reverse()
    elif change=='wrong-join':f['files']['source.st'].write_bytes(b'other compiled source')
    elif change=='zero-macro':f['files']['bess_native_joint_bench_provision.h'].write_bytes(b'#define PLCIDF_JOINT_INITIAL_ZERO_PROVISIONED 0\n')
    elif change=='undef-macro':
        q=f['files']['bess_native_joint_bench_provision.h'];q.write_bytes(q.read_bytes()+b'#undef PLCIDF_JOINT_INITIAL_ZERO_PROVISIONED\n')
    elif change=='legacy-profile':f['report']['profile']=legacy.PROFILE
    refresh(f)
    with pytest.raises(ValueError):prepare(f,bench_initial_zero_provisioned=True)
    assert not f['output'].exists()


@pytest.mark.parametrize("drift", [False,True])
def test_debug_headers_part_of_source_chain(joint_fixture, drift, monkeypatch):
    from demo import points, runtime
    import hashlib
    from tools import inspect_vendor_variables
    from tests.tools.test_vendor_variables import PREAMBLE, fixture as mock_gvt
    monkeypatch.setattr(inspect_vendor_variables,"PREAMBLE_SHA256",hashlib.sha256(PREAMBLE).hexdigest())
    f = joint_fixture
    files = f["files"]
    for role, filename in (("joint-safety-st","safety.st"), ("joint-controller-st","main.st")):
        files[role].write_bytes((points.SOURCE/filename).read_bytes())
    files["source.st"].write_bytes(files["joint-safety-st"].read_bytes()+b"\n"+files["joint-controller-st"].read_bytes())
    refresh(f)
    f["report"].update(trace_st=True,debug_symbols=True)
    csv = "x0\t0x1\t-\t1\ngMode\t0x02100010\t-\t16".encode("utf16")
    gvt = mock_gvt([("gMode",4,0x02100010)])
    for role, data in (("VarNameAndAddr.csv", csv), ("变量表.gvt",gvt)):
        path=f["report_path"].parent/role
        path.write_bytes(data)
        f["report"]["inputs"].append(record(path,role))
    for role, text in (("joint_trace.h",points.snapshot_header()),("joint_symbols.h",runtime.directory_header(csv,gvt))):
        path=f["report_path"].parent/role
        path.write_text(text+(" " if drift and role=="joint_symbols.h" else ""))
        f["report"]["source_chain"].append(record(path,role))
    f["save"]()
    if drift:
        with pytest.raises(ValueError,match="debug layout"):
            prepare(f,bench_initial_zero_provisioned=True)
    else:
        prepare(f,bench_initial_zero_provisioned=True)
        result = joint.validate_candidate(f["output"]/"application-candidate.json",bench_initial_zero_provisioned=True)
        assert len(result["files"])==18
