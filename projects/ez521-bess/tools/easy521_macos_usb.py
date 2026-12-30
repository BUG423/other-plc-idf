"""Easy521 application file transfer over the Mac's CDC serial endpoint.

The host identifies a single 0471:a531 device in IOKit and holds the port
exclusively. Application frames are checked by the existing vendor codec.
Read operations are separate from explicit observed-application restoration.
"""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import subprocess
import sys
import termios
import time
import tty

from tools import easy521_application_protocol as application
from tools import easy521_memory_protocol as memory
from tools import easy521_protocol as runtime


def discover_port():
    """Return one IOKit-confirmed Easy52x CDC data device path."""
    if sys.platform != "darwin":
        raise OSError("Easy521 CDC transport requires macOS")
    listing = subprocess.run(
        ["/usr/sbin/ioreg", "-r", "-n", "Easy52x USB Device v2.4", "-l", "-w0"],
        check=True, capture_output=True, text=True, timeout=5,
    ).stdout
    roots = re.split(r"^\+-o ", listing, flags=re.MULTILINE)[1:]
    ports = re.findall(r'"IOCalloutDevice" = "(/dev/cu\.usbmodem[\w.-]+)"', listing)
    if (len(roots) != 1 or len(ports) != 1
            or not re.search(r'"idVendor" = 1137\s*$', roots[0], re.MULTILINE)
            or not re.search(r'"idProduct" = 42289\s*$', roots[0], re.MULTILINE)):
        raise OSError("Expected a single Easy52x CDC device with USB ID 0471:a531")
    return ports[0]


class SerialReads:
    """One exclusive CDC connection with separate deadlines for each read."""

    def __init__(self):
        self.port = discover_port()
        self.fd = None
        self.options = None

    def __enter__(self):
        self.fd = os.open(self.port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            fcntl.ioctl(self.fd, termios.TIOCEXCL)
            self.options = termios.tcgetattr(self.fd)
            tty.setraw(self.fd, termios.TCSANOW)
            termios.tcflush(self.fd, termios.TCIFLUSH)
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        try:
            if self.options is not None:
                termios.tcsetattr(self.fd, termios.TCSANOW, self.options)
        finally:
            os.close(self.fd)
            self.fd = self.options = None

    def _read_reply(self, request, *, maximum, deadline):
        send_deadline = min(deadline, time.monotonic() + 2.0)
        remaining_data = memoryview(request)
        while remaining_data:
            remaining = send_deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [self.fd], [], remaining)[1]:
                raise TimeoutError("Serial send deadline expired; no replay")
            sent = os.write(self.fd, remaining_data)
            if not sent:
                raise OSError("Serial send stalled; no replay")
            remaining_data = remaining_data[sent:]
        deadline = min(deadline, time.monotonic() + 2.0)
        response = bytearray()
        while (remaining := deadline - time.monotonic()) > 0:
            if not select.select([self.fd], [], [], remaining)[0]:
                break
            chunk = os.read(self.fd, maximum + 1 - len(response))
            if not chunk:
                raise OSError("Easy521 CDC disconnected while reading")
            response.extend(chunk)
            if len(response) < 2:
                continue
            length = int.from_bytes(response[:2], "little")
            if not 9 <= length <= maximum or len(response) > length:
                raise ValueError("Invalid Easy521 frame length")
            if len(response) == length:
                return bytes(response)
        raise TimeoutError("No complete correlated read reply before deadline")

    def cpu_state(self):
        """Return the raw read-only GCM state as decoded by the project codec."""
        profile = runtime.VENDOR_GCM_STATE
        request = runtime.build_read_request(profile=profile, sequence=secrets.randbits(16))
        reply = self._read_reply(request, maximum=14, deadline=time.monotonic() + 4)
        result = runtime.parse_read_response(reply, request=request, profile=profile)
        if not result["ok"]:
            raise OSError("PLC rejected the GCM state read")
        return result["raw_value"]

    def diagnostics(self):
        """Return one read-only, guarded application diagnostic observation."""
        from tools.monitor_device import decode_diagnostics

        profile = "bess-client-diagnostics"
        request = memory.build_read_request(profile=profile, sequence=secrets.randbits(16))
        reply = self._read_reply(request, maximum=memory.response_frame_bytes(profile),
                                 deadline=time.monotonic() + 4)
        result = memory.parse_read_response(reply, request=request, profile=profile)
        if not result["ok"]:
            raise OSError("PLC rejected the application diagnostic read")
        return decode_diagnostics(result["value_candidate"]["words"])

    def read_file(self, name, credential, *, deadline):
        """Read one allowlisted application basename. Return its bytes only."""
        def exchange(request, expected=None):
            reply = self._read_reply(request, maximum=512, deadline=deadline)
            result = application.parse_response(reply, request=request, expected_data_bytes=expected)
            if not result["ok"]:
                raise OSError(f"PLC rejected read of {name}: {result['error_code_u32']}")
            return result

        sequence = secrets.randbits(16)
        opened = exchange(application.build_file_open(
            remote_name=name, credential=credential, sequence=sequence))
        size = opened["ack_u32"]
        if not 0 <= size <= application.MAX_APPLICATION_BYTES:
            raise ValueError("PLC file exceeds the application size limit")
        result = bytearray()
        for block, offset in enumerate(range(0, size, application.READ_CHUNK_BYTES)):
            sequence = (sequence + 1) & 0xFFFF
            request = application.build_file_read(block=block, sequence=sequence)
            reply = exchange(request, min(application.READ_CHUNK_BYTES, size - offset))
            result.extend(bytes.fromhex(reply["data_hex"]))
        if len(result) != size:
            raise ValueError("PLC readback size differs from the file-open reply")
        return bytes(result)


def backup_application(destination: Path, credential: bytes):
    """Save one bounded, private readback of the deployed application files."""
    from tools.bess_native_client_deploy import READBACK_ORDER

    destination.mkdir(mode=0o700)
    result = {}
    with SerialReads() as serial:
        deadline = time.monotonic() + 90
        for name in READBACK_ORDER:
            data = serial.read_file(name, credential, deadline=deadline)
            with (destination / name).open("xb") as stream:
                stream.write(data)
            result[name] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    return result


class SerialDeployment(SerialReads):
    """Apply the existing GCM and file exchange ordering over macOS CDC."""

    def write_request(self, request, deadline):
        metadata = application.parse_request(request)
        if not metadata["application_write"]:
            raise ValueError("This operation requires an explicit application writer")
        try:
            reply = self._read_reply(request, maximum=512, deadline=deadline)
            result = application.parse_response(reply, request=request)
        except (ValueError, OSError) as error:
            raise OSError(f"{metadata['action']}: outcome unknown, no replay: {error}") from error
        if not result["ok"]:
            raise OSError(f"PLC rejected {metadata['action']}: {result['error_code_u32']}")

    def change_cpu_state(self, state):
        """Send one STOP or RUN request, then verify using separate read requests."""
        if state not in (0, 1):
            raise ValueError("CPU transition requires explicit STOP or RUN")
        self.write_request(application.build_gcm_set(state=state, sequence=secrets.randbits(16)),
                           time.monotonic() + 4)
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            time.sleep(0.1)
            if self.cpu_state() == state:
                return state
        raise OSError(f"CPU state {state} was not observed after ACK")

    def write_application(self, files, credential):
        """Transfer a checked ordered file set once. Does not issue RUN."""
        sequence = secrets.randbits(16)
        deadline = time.monotonic() + 90

        def next_sequence():
            nonlocal sequence
            value, sequence = sequence, (sequence + 1) & 0xFFFF
            return value

        self.write_request(application.build_gcm_set(state=2, sequence=next_sequence()), deadline)
        for name, data in files:
            try:
                request = application.build_file_open(remote_name=name, credential=credential,
                                                       direction="write", file_bytes=len(data),
                                                       sequence=next_sequence())
                self.write_request(request, deadline)
                for block, offset in enumerate(range(0, len(data), application.WRITE_CHUNK_BYTES)):
                    request = application.build_file_write(
                        block=block, data=data[offset:offset + application.WRITE_CHUNK_BYTES],
                        sequence=next_sequence())
                    self.write_request(request, deadline)
            except OSError as error:
                raise OSError(f"Download stopped at {name}: {error}") from error
        self.write_request(application.build_gcm_set(state=3, sequence=next_sequence()), deadline)


def reinstall_observed_application(backup: Path, candidate: Path, manifest_sha256: str,
                                   credential: bytes, progress):
    """Reinstall the observed image with the freshly reproduced user object.

    The validated candidate supplies the exact Empty marker. Only the known
    historical-link difference in stprog.o is taken from the active backup.
    Every device payload is compared to a fresh full readback before STOP,
    and again after download before RUN. A failed write is never replayed.
    """
    from tools.bess_native_client_deploy import FILE_ORDER, READBACK_ORDER

    manifest = (candidate / "application-candidate.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != manifest_sha256:
        raise ValueError("Candidate manifest does not match independently validated SHA256")
    records = json.loads(manifest)["files"]
    if tuple(item["remote_name"] for item in records) != FILE_ORDER:
        raise ValueError("Candidate does not have the exact application file order")
    expected = json.loads((backup / "checksums.json").read_text())
    files = {}
    for item in records:
        name = item["remote_name"]
        built = (candidate / "files" / name).read_bytes()
        if len(built) != item["size"] or hashlib.sha256(built).hexdigest() != item["sha256"]:
            raise ValueError(f"Candidate file differs from its verified manifest: {name}")
        if name == "project.hcpp":
            if built != b"Empty":
                raise ValueError("Expected the reviewed Empty project marker")
            files[name] = built
            continue
        observed = (backup / "files" / name).read_bytes()
        if (len(observed) != expected[name]["size"]
                or hashlib.sha256(observed).hexdigest() != expected[name]["sha256"]):
            raise ValueError(f"Observed backup file changed: {name}")
        if name != "stprog.o" and built != observed:
            raise ValueError(f"Freshly built payload differs from the running image: {name}")
        files[name] = observed if name == "stprog.o" else built
    if any(not 1 <= len(data) <= application.MAX_APPLICATION_BYTES for data in files.values()):
        raise ValueError("Application file size is outside the transfer limits")
    if len(credential) != 8:
        raise ValueError("Expected the configured eight-byte transfer credential")

    def verify_files():
        with SerialReads() as serial:
            deadline = time.monotonic() + 90
            for name in READBACK_ORDER:
                if serial.read_file(name, credential, deadline=deadline) != files[name]:
                    raise ValueError(f"Independent device readback differs: {name}")

    verify_files()
    progress("preflight-files-verified", len(READBACK_ORDER))
    with SerialDeployment() as serial:
        progress("cpu-stop-request", None)
        progress("cpu-stop-confirmed", serial.change_cpu_state(0))
    with SerialDeployment() as serial:
        progress("download-started", len(files))
        serial.write_application(files.items(), credential)
    progress("download-acknowledged", len(files))
    verify_files()
    progress("post-download-files-verified", len(READBACK_ORDER))
    with SerialDeployment() as serial:
        progress("cpu-run-request", None)
        progress("cpu-run-confirmed", serial.change_cpu_state(1))
    with SerialReads() as serial:
        before = serial.diagnostics()
        time.sleep(0.5)
        after = serial.diagnostics()
    if before["publication"] == after["publication"]:
        raise OSError("CPU RUN was observed but application scan did not advance")
    progress("application-scan-advancing", {
        "first_publication": before["publication"],
        "last_publication": after["publication"],
        "communication_state": after["state"],
        "generation": after["generation"],
        "completed_cycles": after["cycles"],
    })
