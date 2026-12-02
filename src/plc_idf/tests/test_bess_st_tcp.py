"""TCP loopback into actual compiled mailbox ST, using fresh state per case.

The endpoint is a local test adapter: FC16 supplies the input image, two
deterministic 5 ms scans execute via MatIEC/GCC, and FC03 returns those outputs.
This verifies the wire/PLC-source contract without a Python control policy.
It does not verify Easy521 memory binding, ARM execution, Ethernet or timing.
"""
import json
import os
from pathlib import Path
import socketserver
import struct
import threading

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.bess.mailbox import Mailbox, exercise
from plc_idf.bess.modbus import Endpoint, decode_values, encode_values


@pytest.fixture(scope="module")
def compiled_mailbox(tmp_path_factory):
    toolchain = os.environ.get("PLCIDF_OPEN_LINUX_TOOLCHAIN")
    if not toolchain:
        pytest.skip("real ST/TCP integration requires PLCIDF_OPEN_LINUX_TOOLCHAIN")
    work = tmp_path_factory.mktemp("bess_st_tcp")
    project = Path(__file__).resolve().parents[3] / "examples/open_linux/bess_supervisor/mailbox"
    contract = json.loads((project / "plcidf.json").read_text())
    backend = OpenLinuxBackend(toolchain, work / "state")
    build = backend.build(project / "main.st", work / "builds", cycle_ms=5, signals=contract["signals"])
    assert build["ok"], build
    release = backend.deploy(build["manifest_path"], execute=True)
    return backend, release


@pytest.mark.parametrize("measurements,mode,pcmd,qcmd", [
    ([1., .5, .2, .5, .6, 0., 0.], 0, 0., 0.),
    ([.94, .5, .2, .5, .6, 0., 0.], 1, 0., .3),
    ([1., 1.2, .2, 1.1, .6, 0., 0.], 2, .16855232923821894, 0.),
    ([1., -1.2, .2, 1.1, .6, 0., 0.], 3, -.16855232923821894, 0.),
])
def test_synthetic_tcp_measurements_are_computed_by_st(compiled_mailbox, measurements, mode, pcmd, qcmd):
    backend, release = compiled_mailbox
    errors, executed = [], []

    class Handler(socketserver.BaseRequestHandler):
        def receive(self, count):
            data = bytearray()
            while len(data) < count:
                piece = self.request.recv(count - len(data))
                if not piece:
                    raise EOFError()
                data.extend(piece)
            return bytes(data)

        def handle(self):
            self.request.settimeout(5)
            try:
                output = None
                while True:
                    header = self.receive(7)
                    tid, protocol, length, unit = struct.unpack(">HHHB", header)
                    assert protocol == 0 and unit == 1 and 2 <= length <= 254
                    pdu = self.receive(length - 1)
                    if pdu[0] == 16:
                        address, count, size = struct.unpack(">HHB", pdu[1:6])
                        assert (address, count, size) == (100, 19, 38)
                        words = list(struct.unpack(">19H", pdu[6:]))
                        begin = struct.unpack(">i", struct.pack(">HH", *words[:2]))[0]
                        end = struct.unpack(">i", struct.pack(">HH", *words[-2:]))[0]
                        values = decode_values(words[3:17], "easy521_real32_candidate", 7)
                        frame = dict(zip(("VPU", "PLINE", "QLINE", "LOADING", "SOC", "PESS", "QESS"), values))
                        frame.update(INPUT_SEQ_BEGIN=begin, INPUT_SEQ_END=end, INPUT_FLAGS=words[2], TIMEOUT_SCANS=20)
                        replay = backend.replay(release["manifest_path"], [frame, frame], timeout_s=4)
                        assert replay["ok"], replay
                        executed.extend(replay["samples"])
                        observed = replay["samples"][-1]["values"]

                        def dint(value):
                            return list(struct.unpack(">HH", struct.pack(">i", value)))

                        output = (dint(observed["OUTPUT_PUBLISH_BEGIN"]) + dint(observed["CONSUMED_SEQ"])
                                  + [observed["OUTPUT_FLAGS"]]
                                  + encode_values([observed["PCMD"], observed["QCMD"]], "easy521_real32_candidate")
                                  + [observed["MODE"]] + dint(observed["OUTPUT_PUBLISH_END"]))
                        reply = bytes([16]) + struct.pack(">HH", address, count)
                    else:
                        assert pdu[0] == 3 and output is not None
                        assert struct.unpack(">HH", pdu[1:]) == (200, 12)
                        reply = bytes([3, 24]) + struct.pack(">12H", *output)
                    self.request.sendall(struct.pack(">HHHB", tid, 0, len(reply) + 1, unit) + reply)
            except EOFError:
                return
            except BaseException as exc:
                errors.append(exc)

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            endpoint = Endpoint("127.0.0.1", port=server.server_address[1], timeout_s=5,
                                protocol="easy521_real32_candidate")
            result = exercise(endpoint, Mailbox(100, 200, binding_verified=True), measurements,
                              sequence=1, enable=True, execute=True)
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert not errors, errors
    assert result["ok"], result
    assert result["output"]["output_valid"] is True
    assert result["output"]["mode"] == mode
    assert result["output"]["Pcmd"] == pytest.approx(pcmd, abs=2e-6)
    assert result["output"]["Qcmd"] == pytest.approx(qcmd, abs=2e-6)
    assert len(executed) == 2
    assert all(row["runtime"] == "matiec-local-scan-v2" for row in executed)
