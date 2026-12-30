"""EZ521 joint v2 offline observer. Only three fixed memory READ profiles.
Windows CDC support requires one matching COM driver. Never controls the PLC.
"""
import json, secrets, sys, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from target import adapter
from tools import easy521_memory_protocol as codec


class CDC:
    """Open one matching Windows USB COM port per observation, no auto-selection among duplicates."""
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
        for key in adapter._PROFILES:
            try:
                codec.parse_read_request(request,profile=key)
                break
            except ValueError:
                continue
        else:
            raise ValueError("拒绝未授权请求")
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


def serve(read):
    """Serve one local shared sample, expire it on loss and never write logs."""
    token="/"+secrets.token_urlsafe(24)+"/"
    html=Path(__file__).with_name("panel.html").read_bytes()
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


if __name__=="__main__":
    serve(lambda:adapter._observe("demo",CDC if sys.platform=="win32" else None))
