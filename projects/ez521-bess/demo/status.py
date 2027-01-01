"""Read a running local panel's latest sample. No COM connection or device command."""
import sys, json, re, http.client
from pathlib import Path
if len(sys.argv)>1 and sys.argv[1]=='--check':
    # Embedded Windows Python uses an isolated python312._pth. Even the
    # script directory can be absent from its initial module search path.
    from importlib.util import find_spec
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from watch import adapter, CDC, DEBUG, cpu, WATCH, discovery, points, symbols
    from tools.bess_joint_context import validate_source_layout
    from tools.monitor_device import decode_diagnostics
    from tools import easy521_memory_protocol as codec
    validate_source_layout()
    if symbols.decode(symbols.directory_bytes())["st"] != points.ST:
        raise ValueError("本地 ST 目录校验失败")
    print("joint v2/v3/v4 · 本机 ST 源码摘要", symbols.source_hash().hex()[:12])
    cpu.parse_read_request(cpu.build_read_request(profile=cpu.VENDOR_GCM_STATE, sequence=11), profile=cpu.VENDOR_GCM_STATE)
    for key in (*adapter._PROFILES, *DEBUG):
        codec.parse_read_request(codec.build_read_request(profile=key,sequence=12),profile=key)
    MAPPING, info = discovery.discover(WATCH)
    print(info["scope"], *info["notes"], sep=" · ")
    print("已映射点位",len(MAPPING),"ST 声明",len(points.ST),"基础端子未映射",sorted(points.BASE.keys()-MAPPING.keys()))
    if sys.platform == "darwin" and find_spec("tools.easy521_macos_usb") is not None:
        from tools.easy521_macos_usb import discover_port
        try:
            ports = [discover_port()]
        except OSError:
            ports = []
    else:
        from serial.tools.list_ports import comports
        ports = [p.device for p in comports() if (p.vid,p.pid)==(0x0471,0xa531)]
    print('Offline checks OK. Easy521 ports:', ports)
    raise SystemExit
url=input("Paste local panel URL: ").strip() if len(sys.argv)<2 else sys.argv[1]
m=re.fullmatch(r'http://127\.0\.0\.1:(\d{1,5})(/[a-zA-Z0-9_-]{32}/)',url)
if not m: raise SystemExit("Use the exact loopback address printed by START.cmd")
conn=http.client.HTTPConnection("127.0.0.1",int(m[1]),timeout=3)
conn.request("GET",m[2]+"sample")
r=conn.getresponse()
if r.status!=200: raise SystemExit("Panel unavailable")
print(json.dumps(json.loads(r.read(262144)),ensure_ascii=False,indent=2))
