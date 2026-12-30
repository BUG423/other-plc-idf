"""Check status decoding from the native source contract, without a device."""
import pytest
from tools.monitor_device import decode_diagnostics


def sample():
    w=[0]*32
    w[1]=w[31]=101
    w[2]=1
    w[3]=14
    w[7]=22
    w[9]=20
    w[14]=4
    w[16]=115
    return w


def test_unknown_write_is_visible_without_claiming_cpu_stopped():
    s=decode_diagnostics(sample())
    assert s['state']=='UNKNOWN_LOCKED' and s['p_outcome']==4
    assert s['cycles']==20 and s['generation']==22 and s['fb_error']==115
    assert 'cpu_state' not in s


@pytest.mark.parametrize('failure',['torn','schema','length','range'])
def test_invalid_snapshot_is_not_a_device_state(failure):
    w=sample()
    if failure=='torn':w[31]=102
    if failure=='schema':w[2]=9
    if failure=='length':w.pop()
    if failure=='range':w[4]=-1
    with pytest.raises(ValueError):decode_diagnostics(w)
