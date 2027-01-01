"""EZ521 joint v2-v4 observer. Fixed USB pages and optional local point READs.
Windows CDC support requires one matching COM driver. Never controls the PLC.
"""
import json, secrets, sys, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from target import adapter
from demo import points, discovery, runtime as symbols
from tools import easy521_memory_protocol as codec, easy521_protocol as cpu

WATCH = ROOT / "data" / "watch"


def _profile(mac=None):
    # A stale or incomplete export must not suppress fixed CPU diagnostics,
    # authorize old requests or cause the monitor process to stop retrying.
    try:
        return discovery.discover(WATCH, mac)
    except (OSError, ValueError, RecursionError, OverflowError) as exc:
        return {}, {"mapped": {}, "metadata": {}, "scope": "点位表无效，已暂停扩展读取",
                    "notes": [str(exc)[:150]], "revision": "invalid"}


DEBUG = ("ethernet-status", "m8000", "m8001", "m8013", "cur-error-count", "bess-output-mailbox")


def identify_only(channel, deadline):
    """Return just the family-level model record for an unrecognized application.

    One root read shares the monotonic deadline. Never interpret project
    registers, read mapped channels, or assume a terminal count in this mode.
    """
    system = discovery.read_system(channel, deadline, slots=False)
    hardware = {"_DevInfo."+k:v for k,v in system["device"].items()}
    return {"profile":{"st":{}, "metadata":{}, "mapped":{}, "base":{}, "source_match":False,
                       "scope":"仅识别设备", "revision":"unknown/"+str(hardware.get("_DevInfo.Device")),
                       "notes":["当前程序无可识别的 joint 运行时，未读取工程变量"]},
            "hardware":hardware, "version":None, "system":system, "terminals":{}, "types":{},
            "registers":{}, "runtime":{}, "values":{"CONTEXT_MATCHED":False}, "scan_count":None,
            "sample_ms":time.time_ns()//1000000}


def inspect_io(channel, deadline, diag, words, version=2):
    """Collect Easy521 fixed readbacks within the shared deadline, without logging.

    Returns raw images and publish() fields for joint v2 through v4. Register content
    can persist after a disconnect. No terminal feedback is inferred.
    """
    from ipaddress import IPv4Address

    hardware = {}
    registers = {220: diag, 1000: words}
    for key in DEBUG:
        value = adapter._read(channel, key, secrets.randbits(16), deadline, allowed=DEBUG)
        if key == "ethernet-status":
            # Shared _Ethernet layout from easy521_set_simulator_network.decode_snapshot.
            raw = bytes(value["bytes"])
            hardware["Ethernet MAC"] = raw[:6].hex(":")
            for name, offset in (("IPv4", 6), ("子网掩码", 10), ("网关", 14)):
                hardware[name] = str(IPv4Address(raw[offset:offset+4][::-1]))
        elif key == "bess-output-mailbox":
            registers[200] = value["words"]
        else:
            hardware[key.upper() if key.startswith("m") else "_CurErrLst.Quantity"] = value
    profile = cpu.VENDOR_GCM_STATE
    request = cpu.build_read_request(profile=profile, sequence=secrets.randbits(16))
    cpu.parse_read_request(request, profile=profile)
    reply = channel._read_reply(request, maximum=14, deadline=deadline)
    state = cpu.parse_read_response(reply, request=request, profile=profile)
    hardware["CPU GCM"] = {1: "RUN", 0: "STOP"}.get(state["raw_value"]) if state["ok"] else None
    # bess_native_joint_client_main.c publish(), high word first.
    runtime = {}
    for i, name in ((10, "tx_bytes"), (12, "rx_bytes"), (20, "nominal_ms"),
                    (24, "submissions"), (26, "invoke_count")):
        runtime[f"D{220+i} {name}"] = (diag[i] << 16) | diag[i+1]
    for i, name in ((17, "raw.operation"), (18, "raw.phase"), (19, "last_dispatch_result"),
                    (22, "control.error"), (23, "CLIENT_ENABLE")):
        runtime[f"D{220+i} {name}"] = diag[i]
    errors = {}
    mapping, profile = _profile(hardware["Ethernet MAC"])
    system = discovery.read_system(channel, deadline, slots=profile.get("auto_slots", False))
    hardware.update({"_DevInfo."+k:v for k,v in system["device"].items()})
    trace = symbols.observe(channel, deadline, version, profile)
    mapping = profile.pop("_device_reads", mapping)
    if isinstance(channel, CDC):
        channel.permitted = tuple(mapping.values())
    # Layout and version changes are also observation boundaries on the same MAC.
    profile["revision"] += f"/{version}/{profile.get('source_sha256')}/{profile.get('source_match')}/"
    if version == 4:
        profile["revision"] += profile.get("directory_id","invalid")
    terminals = points.read_points(channel, mapping, deadline, errors=errors)
    return {"profile": profile, "system":system, "trace": trace, "version": version, "point_errors": errors,
            "terminals": terminals, "types": {**adapter._INPUTS, **adapter._OUTPUTS}, "hardware": hardware, "registers": registers, "runtime": runtime,
            "sample_ms": time.time_ns() // 1000000}


class CDC:
    """Open one matching Windows USB COM port per observation, no auto-selection among duplicates."""
    permitted = ()

    def __enter__(self):
        import serial
        from serial.tools.list_ports import comports
        ports=[p.device for p in comports() if (p.vid,p.pid)==(0x0471,0xa531)]
        if len(ports)!=1:
            raise OSError("未找到唯一的 Easy521 COM 口，请检查 Type-C、驱动和设备管理器")
        self.port=serial.Serial(port=None,baudrate=115200,timeout=.25,write_timeout=.5)
        self.port.port=ports[0]
        self.port.dtr=self.port.rts=False
        self.port.open()
        return self

    def __exit__(self,*args):
        self.port.close()

    def _read_reply(self,request,*,maximum,deadline):
        # Validate the exact fixed selector before sending any bytes.
        for key in (*adapter._PROFILES, *DEBUG):
            try:
                codec.parse_read_request(request,profile=key)
                break
            except ValueError:
                continue
        else:
            seq = int.from_bytes(request[4:6], "little")
            fixed = (*points.TRACE, *symbols.PAGES, *discovery.SYSTEM.values())
            if not any(request == points.request(p, seq) for p in (*self.permitted, *fixed)):
                cpu.parse_read_request(request, profile=cpu.VENDOR_GCM_STATE)
        if time.monotonic()>=deadline or self.port.write(request)!=len(request):
            raise OSError("读取请求未完成")
        buf=bytearray()
        size=2
        while time.monotonic()<deadline:
            buf.extend(self.port.read(size-len(buf)))
            if len(buf)==2:
                size=int.from_bytes(buf,'little')
                if not 9<=size<=maximum:
                    raise ValueError("响应长度异常")
            if len(buf)==size:
                return bytes(buf)
        raise TimeoutError("Type-C 读取超时")


def serve(read, page="panel.html"):
    """Serve one local shared sample, expire it on loss and never write logs."""
    token="/"+secrets.token_urlsafe(24)+"/"
    html=Path(__file__).with_name(page).read_bytes()
    catalog = json.dumps({"source": points.source_lines(), "st": points.ST, "base": points.BASE,
                          **_profile()[1]}).encode()
    latest=(0,{"status":"等待 Type-C 采样"})
    def poll():
        nonlocal latest
        while True:
            try:
                data=read()
                if data["age_ms"]>1500:
                    raise TimeoutError()
                latest=time.monotonic(),data
            except Exception as e:
                latest=time.monotonic(),{"status":"采样不可用 · "+str(e)[:125]}
            time.sleep(.5)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            if self.headers.get("Host")!=f"127.0.0.1:{self.server.server_port}":
                return self.send_error(403)
            if self.path==token:
                payload,kind=html,"text/html"
            elif self.path==token+"catalog":
                payload,kind=catalog,"application/json"
            elif self.path==token+"sample":
                t,item=latest
                if time.monotonic()-t+item.get("age_ms",0)/1000>2:
                    item={"status":"采样过期 · 检查 USB"}
                payload,kind=json.dumps(item,allow_nan=False).encode(),"application/json"
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type",kind+"; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length",str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
        url=f"http://127.0.0.1:{server.server_port}"+token
        print(url,flush=True)
        threading.Thread(target=poll,daemon=True).start()
        threading.Timer(.7,webbrowser.open,args=(url,)).start()
        try: server.serve_forever()
        except KeyboardInterrupt: pass


def observe_debug():
    """Return one joint sample and its own validated catalog, or raise on USB failure."""
    sample = adapter._observe("demo", CDC if sys.platform=="win32" else None,
                              inspect_io=inspect_io, inspect_unknown=identify_only)
    sample["source_sha256"] = sample["profile"].get("source_sha256")
    return points.enrich(sample)


if __name__=="__main__":
    serve(observe_debug, "debug.html")
