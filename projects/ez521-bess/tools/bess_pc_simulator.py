#!/usr/bin/env python3
"""Finite PC Modbus/TCP simulator SERVER for PLC NET2 bench acceptance.

The PLC is the client and sole strategy executor. This process serves coherent
seven-BE64 snapshots, accepts explicit P/Q setpoint writes and simulates only
an independently declared local feeder/chart58 actuator. No USB operation,
PLC controller, CPU command, download, command replay or real electrical
circuit is executed. ACK-send evidence is not proof that the PLC received it.

Default CLI is preview. --execute opens the selected TCP listener for a finite
interval. Live control JSON must be atomically replaced; reset flags are applied
once per changed configuration, never on every read. The coordinator must STOP
and reconcile the PLC before resetting commands/state. All evidence stays local.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import random
import signal
import socket
import struct
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA = "plcidf.pc-modbus-simulator.v1"
MAX_CONTROL_BYTES = 1024 * 1024
SCENARIOS = {
    "healthy": (1.0, .65, .2, 1.5),
    "joint-low-overload": (.88, 1.8, .65, 1.45),
    "infeasible-target": (.92, 1.9, .7, 1.05),
    "reverse-overload": (1.04, -1.7, .4, 1.4),
    "threshold-noise": (.9502, .88, .15, 1.0),
    "model-mismatch": (.90, 1.55, .6, 1.3),
    "lag-mismatch": (.88, 1.8, .65, 1.45),
    "low-soc": (.90, 1.55, .6, 1.3),
    "near-soc-boundary": (.88, 1.8, .65, 1.45),
}


def utc():
    return datetime.now(timezone.utc).isoformat()


def finite(value):
    return type(value) in (float, int) and abs(value) <= 1e30 and math.isfinite(value)


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def values64(values):
    """Encode a complete ordered snapshot; no register or byte swapping."""
    return struct.pack(">" + "d" * len(values), *values)


@dataclass
class Plant:
    """Original chart58 fixed-parameter proxy; no measured BMS state claimed."""
    p: float = 0.0
    q: float = 0.0
    soc: float = .6

    def step(self, p_cmd, q_cmd, dt=.005, tau_p=.1, tau_q=.05):
        qlim = min(.4, max(-.4, q_cmd))
        available = min(.8, math.sqrt(max(1 - qlim * qlim, 0)))
        plim = min(available, max(-available, p_cmd))
        if (self.soc <= .1 and plim > 0) or (self.soc >= .9 and plim < 0):
            plim = 0.0
        ap = math.exp(-dt / max(tau_p, dt))
        aq = math.exp(-dt / max(tau_q, dt))
        p = ap * self.p + (1 - ap) * plim
        q = aq * self.q + (1 - aq) * qlim
        smag = math.hypot(p, q)
        if smag > 1:
            p, q = p / smag, q / smag
        if (self.soc <= .1 and p > 0) or (self.soc >= .9 and p < 0):
            p = 0.0
        dsoc = -(p * 2 / .95) / 1800 if p >= 0 else -(.95 * p * 2) / 1800
        self.p, self.q = p, q
        self.soc = min(.9, max(.1, self.soc + dt * dsoc))


class Simulator:
    """Single-owner plant, register image and fault counters; no network I/O."""
    def __init__(self, config=None, now=None):
        self.config = {}
        self.commands = [0.0, 0.0]
        self.plant = Plant()
        self.generation = 0
        self.reads = self.writes_p = self.writes_q = 0
        self.last_values = None
        self.origin = self.last_step = time.monotonic() if now is None else now
        self.rng = random.Random(20261204)
        self.drop_reads = 0
        self.drop_write = None
        self.set_config(config or {"mode": "fixture", "values": [1, .5, .2, .5, .6, 0, 0]}, self.last_step)

    @staticmethod
    def validate(config):
        """Validate local fixture/proxy contract before modifying any register."""
        if type(config) is not dict:
            raise ValueError("control must be a JSON object")
        if config.get("stop") is True:
            return dict(config)
        c = dict(config)
        mode = c.get("mode", "fixture")
        if mode not in ("fixture", "proxy", "history"):
            raise ValueError("mode must be fixture, proxy or history")
        c["mode"] = mode
        if type(c.get("control_id", "default")) not in (str, int):
            raise ValueError("control_id must be a string/integer")
        if c.get("feedback", "bess") not in ("bess", "zeros"):
            raise ValueError("feedback must be bess or zeros")
        for name in ("reset_state", "reset_commands", "timeline"):
            if name in c and type(c[name]) is not bool:
                raise ValueError(name + " must be boolean")
        if mode == "fixture":
            v = c.get("values")
            if type(v) is not list or len(v) not in (4, 7) or not all(finite(x) for x in v):
                raise ValueError("fixture values must contain four or seven finite numbers")
        elif mode == "proxy":
            if c.get("scenario", "healthy") not in SCENARIOS:
                raise ValueError("unknown declared proxy scenario")
            for name in ("v_native", "p_native", "q_native", "s_nom", "s_vp", "s_vq", "k_p", "k_q", "tau_p", "tau_q", "initial_soc", "noise_sigma"):
                if name in c and not finite(c[name]):
                    raise ValueError(name + " must be finite")
            if not .001 <= c.get("s_nom", 1.5) <= 100:
                raise ValueError("positive bounded s_nom required")
            if not 0 <= c.get("initial_soc", .6) <= 1:
                raise ValueError("initial_soc must be 0..1")
            if not 0 <= c.get("noise_sigma", 0) <= .05:
                raise ValueError("noise sigma must be 0..0.05")
            if any(not .001 <= c.get(x, .1 if x == "tau_p" else .05) <= 10 for x in ("tau_p", "tau_q")):
                raise ValueError("time constants must be 0.001..10s")
        else:
            path = Path(c.get("history_manifest", ""))
            if not path.is_file() or path.stat().st_size > MAX_CONTROL_BYTES:
                raise ValueError("bounded existing history manifest required")
            manifest = json.loads(path.read_text())
            matches = [x for x in manifest.get("frames", []) if x.get("id") == c.get("frame_id")]
            if len(matches) != 1:
                raise ValueError("history frame_id must identify exactly one complete frame")
            record = matches[0]
            v = record.get("values")
            if not isinstance(v, list) or len(v) != 7 or not all(finite(x) for x in v):
                raise ValueError("history frame needs seven finite values")
            if values64(v).hex() != record.get("payload_hex"):
                raise ValueError("history values differ from recorded complete wire payload")
            c["history_values"] = v
            c["history_origins"] = record.get("origins", [])
        delay = c.get("response_delay_s", 0)
        if not finite(delay) or not 0 <= delay <= 5:
            raise ValueError("read response delay must be 0..5s")
        drop = c.get("drop_read_responses", 0)
        if type(drop) is not int or not 0 <= drop <= 20:
            raise ValueError("drop_read_responses must be integer0..20")
        if c.get("drop_write_reply") not in (None, "P", "Q"):
            raise ValueError("drop_write_reply is a one-shot P/Q fault or null")
        return c

    def set_config(self, config, now):
        c = self.validate(config)
        self.advance(now)
        if c.get("reset_state"):
            initial = c.get("initial_soc", .11 if c.get("scenario") == "low-soc" else .1201 if c.get("scenario") == "near-soc-boundary" else .6)
            if not finite(initial) or not 0 <= initial <= 1:
                raise ValueError("reset initial SOC must be 0..1")
            self.plant = Plant(soc=initial)
            self.last_step = now
        if c.get("reset_commands"):
            self.commands = [0.0, 0.0]
        self.config = c
        self.origin = now
        self.drop_reads = c.get("drop_read_responses", 0)
        self.drop_write = c.get("drop_write_reply")
        self.generation += 1

    def advance(self, now):
        elapsed = now - self.last_step
        if elapsed < 0 or elapsed > 60:
            raise ValueError("proxy clock gap outside bounded0..60s scope")
        count = int((elapsed + 1e-12) / .005)
        c = self.config
        tau_p = c.get("tau_p", .35 if c.get("scenario") == "lag-mismatch" else .1)
        tau_q = c.get("tau_q", .25 if c.get("scenario") == "lag-mismatch" else .05)
        for _ in range(count):
            self.plant.step(*self.commands, tau_p=tau_p, tau_q=tau_q)
        self.last_step += count * .005

    def snapshot(self, now):
        self.advance(now)
        c = self.config
        if c["mode"] == "history":
            values = list(c["history_values"])
        elif c["mode"] == "fixture":
            values = list(c["values"])
            if len(values) == 4:
                values += [0, 0, 0] if c.get("feedback") == "zeros" else [self.plant.soc, self.plant.p, self.plant.q]
        else:
            vn, pn, qn, rating = SCENARIOS[c.get("scenario", "healthy")]
            if c.get("timeline") and not 1 <= now - self.origin < 9:
                vn, pn, qn = 1.0, .65, .2
            vn, pn, qn = c.get("v_native", vn), c.get("p_native", pn), c.get("q_native", qn)
            rating = c.get("s_nom", rating)
            mismatch = c.get("scenario") == "model-mismatch"
            svp, svq = c.get("s_vp", .07 if mismatch else .12), c.get("s_vq", .16 if mismatch else .1)
            kp, kq = c.get("k_p", .85 if mismatch else 1), c.get("k_q", 1.1 if mismatch else 1)
            pl, ql = pn - kp * self.plant.p, qn - kq * self.plant.q
            noise = self.rng.gauss(0, c.get("noise_sigma", .0008 if c.get("scenario") == "threshold-noise" else 0))
            values = [vn + svp * self.plant.p + svq * self.plant.q + noise, pl, ql, math.hypot(pl, ql) / rating]
            values += [0, 0, 0] if c.get("feedback") == "zeros" else [self.plant.soc, self.plant.p, self.plant.q]
        self.last_values = values
        self.reads += 1
        return values

    def response(self, unit, pdu, now):
        """Process one request, return PDU plus audit; never sends/retries it."""
        self.advance(now)
        audit = {"state_generation_before": self.generation, "control_id": self.config.get("control_id", "default")}
        fc = pdu[0] if pdu else 0
        def exception(code):
            audit["exception_code"] = code
            return bytes([fc | 0x80, code]), audit
        if unit != 1 or not pdu:
            return exception(3)
        if fc == 3:
            if len(pdu) != 5:
                return exception(3)
            address, count = struct.unpack(">HH", pdu[1:])
            audit.update(function=3, address=address, count=count)
            if (address, count) == (0, 28):
                values = self.snapshot(now)
                audit.update(operation_kind="measurement", values=values, feedback_source="proxy-model" if self.config.get("feedback", "bess") == "bess" and self.config["mode"] == "proxy" else "fixture-or-placeholder")
            elif (address, count) in ((28, 8), (28, 4), (32, 4)):
                values = self.commands[:] if count == 8 else [self.commands[0 if address == 28 else 1]]
                audit.update(operation_kind="held-command-readback", values=values)
            else:
                return exception(2)
            return bytes([3, count * 2]) + values64(values), audit
        if fc == 16:
            if len(pdu) != 14:
                return exception(3)
            address, count, nbytes = struct.unpack(">HHB", pdu[1:6])
            audit.update(function=16, address=address, count=count)
            if address not in (28, 32) or count != 4 or nbytes != 8:
                return exception(2)
            value = struct.unpack(">d", pdu[6:])[0]
            if not finite(value) or (address == 28 and not -.800001 <= value <= .800001) or (address == 32 and not -1e-7 <= value <= .400001):
                return exception(3)
            channel = "P" if address == 28 else "Q"
            self.commands[0 if address == 28 else 1] = value
            self.writes_p += channel == "P"
            self.writes_q += channel == "Q"
            self.generation += 1
            audit.update(operation_kind="command-write", channel=channel, value=value, applied_to_proxy_setpoint=True,
                         state_generation_after=self.generation, command_origin="received TCP request; no PC controller executed")
            return struct.pack(">BHH", 16, address, count), audit
        return exception(1)


class BenchServer:
    """Finite sequential TCP service with streaming evidence and live controls."""
    def __init__(self, *, host="0.0.0.0", port=1502, duration_s=300, control_file=None,
                 output_dir, start_delay_s=0, max_requests=50000, initial_config=None):
        if (not isinstance(host, str) or type(port) is not int or not 0 <= port <= 65535
                or not finite(duration_s) or not .1 <= duration_s <= 3600
                or not finite(start_delay_s) or not 0 <= start_delay_s < duration_s
                or type(max_requests) is not int or not 1 <= max_requests <= 50000):
            raise ValueError("explicit bounded listener, duration, startup delay and request limit required")
        self.host, self.port, self.duration = host, port, duration_s
        self.start_delay, self.max_requests = start_delay_s, max_requests
        self.control_file = Path(control_file) if control_file else None
        self.output = Path(output_dir).absolute()
        if self.output.exists() or not self.output.parent.is_dir():
            raise ValueError("output_dir must be fresh under an existing parent")
        self.run_id = str(uuid.uuid4())
        self.source_sha256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        self.started = time.monotonic()
        self.deadline = self.started + duration_s
        self.sim = Simulator(initial_config, self.started)
        self.control_digest = None
        self.control_id = self.sim.config.get("control_id", "default")
        self.pairs = 0
        self.p_acked = False
        self.paused = False
        self.stopping = False
        self.control_error = None
        self.requests = self.connections = self.exceptions = self.command_responses_unknown = 0
        self.pair_records = 0
        self.address = (host, port)
        self.status = "starting"
        self.last_event = None
        self.output.mkdir(mode=0o700)
        self.events = (self.output / "events.jsonl").open("x", encoding="utf-8")
        import csv
        self.measurement_stream = (self.output / "measurements.csv").open("x", newline="", encoding="utf-8")
        self.measurements = csv.writer(self.measurement_stream)
        self.measurements.writerow(["utc", "elapsed_s", "control_id", "state_generation", "read_index", "Vpu", "Pline", "Qline", "loading", "SOC", "Pess", "Qess"])
        self.write_stream = (self.output / "writes.csv").open("x", newline="", encoding="utf-8")
        self.write_rows = csv.writer(self.write_stream)
        self.write_rows.writerow(["utc", "elapsed_s", "control_id", "transaction_id", "channel", "value", "reply_outcome", "state_generation", "held_p", "held_q"])

    def event(self, kind, **details):
        self.last_event = kind
        value = dict(kind=kind, utc=utc(), elapsed_s=time.monotonic()-self.started,
                     run_id=self.run_id, **details)
        self.events.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")
        self.events.flush()
        return value

    def current_report(self):
        return dict(schema=SCHEMA, run_id=self.run_id, server_run_id=self.run_id, source_sha256_at_initialization=self.source_sha256, pid=os.getpid(), status=self.status,
                    listen_host=self.address[0], listen_port=self.address[1],
                    listen={"host":self.address[0],"port":self.address[1]},
                    initial_PQ=[0.0, 0.0], held_PQ=self.sim.commands,
                    state_generation=self.sim.generation, control_id=self.control_id,
                    completed_reply_pairs=self.pairs, read_paused=self.paused,
                    reads=self.sim.reads, p_writes=self.sim.writes_p, q_writes=self.sim.writes_q,
                    requests=self.requests, connections=self.connections,
                    read_count=self.sim.reads, write_count=self.sim.writes_p+self.sim.writes_q,
                    command_reply_unknown=self.command_responses_unknown, exceptions=self.exceptions,
                    control_error=self.control_error, last_event=self.last_event,
                    device_usb_access=False, pc_strategy_execution=False,
                    complete_electrical_model=False, elapsed_s=time.monotonic()-self.started,
                    scope="PC surrogate server, not full SLX; sent reply is not proof of PLC receipt")

    def publish(self):
        atomic_json(self.output / "ready.json", self.current_report())

    def refresh_control(self):
        if self.control_file is None:
            return
        try:
            raw = self.control_file.read_bytes()
            if not 0 < len(raw) <= MAX_CONTROL_BYTES:
                raise ValueError("control JSON must be nonempty and bounded")
            digest = hashlib.sha256(raw).hexdigest()
            if digest == self.control_digest:
                return
            config = json.loads(raw)
            if type(config) is not dict:
                raise ValueError("control JSON must be an object")
            if config.get("stop") is True:
                self.stopping = True
                self.control_digest = digest
                self.event("stop_requested", control_sha256=digest)
                return
            config = Simulator.validate(config)
            pause = config.get("pause_after_pairs")
            if pause is not None and (type(pause) is not int or not 1 <= pause <= 10000):
                raise ValueError("pause_after_pairs must be integer1..10000 or absent")
            next_id = config.get("control_id", "default")
            self.sim.set_config(config, time.monotonic())
            if next_id != self.control_id:
                self.pairs, self.p_acked, self.paused = 0, False, False
            self.control_id = next_id
            self.control_digest, self.control_error = digest, None
            self.event("control_applied", control_id=next_id, control_sha256=digest,
                       state_generation=self.sim.generation, config=config,
                       reset_scope="coordinator must stop/reconcile PLC before explicit resets")
            self.publish()
        except (OSError, ValueError, TypeError, KeyError) as exc:
            reason = str(exc)
            if self.control_error != reason:
                self.event("control_invalid", reason=reason)
            self.control_error = reason
            self.publish()

    def alive(self):
        self.refresh_control()
        self.sim.advance(time.monotonic())
        return not self.stopping and time.monotonic() < self.deadline

    def receive_exact(self, conn, count, *, timeout_s=5):
        result = bytearray()
        deadline = min(self.deadline, time.monotonic() + timeout_s)
        while len(result) < count and self.alive() and time.monotonic() < deadline:
            conn.settimeout(min(.2, max(.001, deadline-time.monotonic())))
            try:
                part = conn.recv(count-len(result))
            except socket.timeout:
                continue
            if not part:
                return None
            result.extend(part)
        return bytes(result) if len(result) == count else None

    def wait_paused_read(self, conn, tid):
        import select
        threshold = self.sim.config.get("pause_after_pairs")
        if threshold is None or self.pairs < threshold:
            return True
        if not self.paused:
            self.paused = True
            self.event("read_paused", transaction_id=tid, control_id=self.control_id,
                       reply_pairs=self.pairs,
                       scope="next FC03 reached after P/Q replies; coordinator verifies PLC state over USB")
            self.publish()
        original_id = self.control_id
        while self.alive() and self.control_id == original_id:
            readable, _, _ = select.select([conn], [], [], .05)
            if readable:
                try:
                    if not conn.recv(1, socket.MSG_PEEK):
                        return False
                except (OSError, BlockingIOError):
                    return False
                time.sleep(.01)
        return self.alive() and self.control_id != original_id

    def handle(self, conn, peer):
        self.connections += 1
        self.event("connection", peer=list(peer), connection=self.connections)
        while self.alive() and self.requests < self.max_requests:
            header = self.receive_exact(conn, 7)
            if header is None:
                return
            tid, protocol, length, unit = struct.unpack(">HHHB", header)
            if protocol != 0 or not 2 <= length <= 254:
                self.event("malformed_header", peer=list(peer), request_hex=header.hex())
                return
            pdu = self.receive_exact(conn, length-1)
            if pdu is None:
                self.event("incomplete_request", request_hex=header.hex())
                return
            self.requests += 1
            request = header+pdu
            read_measurement = len(pdu)==5 and pdu == struct.pack(">BHH",3,0,28)
            if read_measurement and not self.wait_paused_read(conn,tid):
                return
            if not self.alive():
                return
            if self.control_error:
                response, audit = bytes([pdu[0]|0x80,4]), dict(exception_code=4,control_error=self.control_error)
            else:
                response, audit = self.sim.response(unit,pdu,time.monotonic())
            if audit.get("exception_code"):
                self.exceptions += 1
            drop = False
            if read_measurement and self.sim.drop_reads:
                self.sim.drop_reads -= 1
                drop = True
            channel = audit.get("channel")
            if channel and self.sim.drop_write == channel:
                self.sim.drop_write = None
                drop = True
            delay = self.sim.config.get("response_delay_s",0) if read_measurement else 0
            until = min(self.deadline,time.monotonic()+delay)
            while time.monotonic()<until and self.alive():
                time.sleep(min(.02,max(0,until-time.monotonic())))
            packet = struct.pack(">HHHB",tid,0,len(response)+1,unit)+response
            outcome = "deliberately_withheld" if drop else "not_sent"
            if not drop and not self.stopping:
                try:
                    conn.settimeout(min(.5,max(.001,self.deadline-time.monotonic())))
                    conn.sendall(packet)
                    outcome = "sent"
                except OSError:
                    outcome = "unknown"
            if channel and outcome != "sent":
                self.command_responses_unknown += 1
            event = self.event("modbus_request", peer=list(peer), transaction_id=tid,
                               request_hex=request.hex(), response_hex=packet.hex(), reply_outcome=outcome,
                               plc_received_reply_verified=False, **audit)
            if audit.get("operation_kind") == "measurement":
                self.measurements.writerow([event["utc"],event["elapsed_s"],audit.get("control_id",self.control_id),
                    audit.get("state_generation_before",self.sim.generation),self.sim.reads,*audit["values"]])
                self.measurement_stream.flush()
            if channel:
                self.write_rows.writerow([event["utc"],event["elapsed_s"],self.control_id,tid,
                    channel,audit["value"],outcome,self.sim.generation,*self.sim.commands])
                self.write_stream.flush()
                if outcome == "sent":
                    if channel == "P":
                        self.p_acked = True
                    elif self.p_acked:
                        self.pairs += 1
                        self.p_acked = False
            self.publish()
            if drop or outcome != "sent":
                return

    def run(self):
        """Listen once, no bind/reply retries; final evidence survives failures."""
        listener = None
        error = None
        try:
            self.refresh_control()
            self.publish()
            until = self.started+self.start_delay
            while time.monotonic()<until and self.alive():
                time.sleep(.02)
            if not self.alive():
                self.status="stopped"
                stopped=self.current_report();stopped.update(ok=True,error=None)
                return stopped
            listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            listener.bind((self.host,self.port));listener.listen(4);listener.settimeout(.2)
            self.address=listener.getsockname()
            self.status="listening"
            self.event("listening",address=list(self.address));self.publish()
            while self.alive() and self.requests < self.max_requests:
                try:
                    conn,peer=listener.accept()
                except socket.timeout:
                    continue
                with conn:
                    try:
                        self.handle(conn,peer)
                    except (OSError,ValueError,struct.error) as exc:
                        self.event("connection_error",peer=list(peer),reason=str(exc))
                self.publish()
            self.status="stopped" if self.stopping else "completed"
        except (OSError,ValueError,TypeError) as exc:
            error=str(exc);self.status="failed"
            self.event("server_error",reason=error)
        finally:
            if listener is not None:
                listener.close()
            report=self.current_report();report["ok"]=error is None;report["error"]=error
            atomic_json(self.output/"summary.json",report);self.publish()
            self.events.close();self.measurement_stream.close();self.write_stream.close()
        return report


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="action")
    export=sub.add_parser("export-history")
    export.add_argument("--archive-root",type=Path,default=ROOT/".plcidf/bess_supervisor")
    export.add_argument("--day",default="20261202")
    export.add_argument("--output",type=Path,required=True)
    serve=sub.add_parser("serve")
    serve.add_argument("--execute",action="store_true")
    serve.add_argument("--host",default="0.0.0.0")
    serve.add_argument("--port",type=int,default=1502)
    serve.add_argument("--duration-s",type=float,default=300)
    serve.add_argument("--start-delay-s",type=float,default=0)
    serve.add_argument("--max-requests",type=int,default=50000)
    serve.add_argument("--control-file",type=Path)
    serve.add_argument("--output-dir",type=Path,required=True)
    raw=sys.argv[1:] if argv is None else list(argv)
    # Keep root's initial command contract: omitted 'serve' means serve.
    if not raw or raw[0] not in ("serve","export-history"):
        raw=["serve",*raw]
    args=parser.parse_args(raw)
    if args.action=="export-history":
        from tools.replay_bess_recorded_strategies import collect_saved_frames
        if args.output.exists():
            raise ValueError("history output must be a new file")
        result=collect_saved_frames(args.archive_root,day=args.day)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
        print(json.dumps(dict(ok=True,output=str(args.output),frames=len(result["frames"]))))
        return 0
    options=vars(args);options.pop("action")
    execute=options.pop("execute")
    options["duration_s"]=options.pop("duration_s")
    if not execute:
        print(json.dumps(dict(schema=SCHEMA,ok=True,status="preview",socket_opened=False,
                              options={k:str(v) if isinstance(v,Path) else v for k,v in options.items()})))
        return 0
    server=BenchServer(**options)
    def stop_signal(signum,frame):
        server.stopping=True
    signal.signal(signal.SIGTERM,stop_signal);signal.signal(signal.SIGINT,stop_signal)
    report=server.run();print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report["ok"] else 1


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (OSError,ValueError,TypeError) as exc:
        print(json.dumps(dict(schema=SCHEMA,ok=False,status="failed",error=str(exc))))
        raise SystemExit(1)
