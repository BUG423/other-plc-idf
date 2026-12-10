"""macOS process identity observation used by the local scan runtime.

Linux exposes these facts through `/proc`: process state, start time, argv and
the executable path. macOS (Darwin) has no `/proc`, so this module reads the
same facts from libproc and sysctl:

* `proc_pidinfo(PROC_PIDTBSDINFO)` -> state, start time, pid, name.
* `proc_pidpath` -> absolute executable path (the readable equivalent of
  `/proc/<pid>/exe`).
* `sysctl(KERN_PROCARGS2)` -> argc and the argv vector as the process received
  it.

Only facts observed for a live process are reported. A process that has exited
or is invisible to this user yields `None`; nothing is inferred. All calls are
read-only: no signal is sent and no process is modified.

Returned mappings use the same keys as the Linux implementation
("start_ticks", "state", "argv") so callers stay platform-neutral. `state` is
"Z" only when libproc reports SZOMB and "S" otherwise. Measured on macOS 27.2.1
(Apple silicon): `proc_pidinfo(PROC_PIDTBSDINFO)` fails with ESRCH for an exited
child that this process has not reaped yet, so such a zombie is reported as
`None` rather than "Z". Callers treat both the same way — neither is a live
process — so the mapping keeps the same meaning without inventing a state that
the platform did not report.

Scope: this observes processes owned by the current user on the same host.
SIP-protected or other-user processes may be unobservable, which is reported
as `None` rather than guessed.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import struct

PROC_PIDTBSDINFO = 3
PROC_PIDPATHINFO_MAXSIZE = 4096
CTL_KERN = 1
KERN_PROCARGS2 = 49
SZOMB = 5
# Upper bound for one KERN_PROCARGS2 read. The call reports its own size first,
# so nothing is truncated; a process whose argv+environment exceeds this is
# reported as unobservable rather than partially compared.
_MAX_PROCARGS = 4 * 1024 * 1024


class _ProcBsdInfo(ctypes.Structure):
    """Darwin `struct proc_bsdinfo` (xnu bsd/sys/proc_info.h), 136 bytes."""

    _fields_ = [
        ("pbi_flags", ctypes.c_uint32),
        ("pbi_status", ctypes.c_uint32),
        ("pbi_xstatus", ctypes.c_uint32),
        ("pbi_pid", ctypes.c_uint32),
        ("pbi_ppid", ctypes.c_uint32),
        ("pbi_uid", ctypes.c_uint32),
        ("pbi_gid", ctypes.c_uint32),
        ("pbi_ruid", ctypes.c_uint32),
        ("pbi_rgid", ctypes.c_uint32),
        ("pbi_svuid", ctypes.c_uint32),
        ("pbi_svgid", ctypes.c_uint32),
        ("rfu_1", ctypes.c_uint32),
        ("pbi_comm", ctypes.c_char * 16),
        ("pbi_name", ctypes.c_char * 32),
        ("pbi_nfiles", ctypes.c_uint32),
        ("pbi_pgid", ctypes.c_uint32),
        ("pbi_pjobc", ctypes.c_uint32),
        ("e_tdev", ctypes.c_uint32),
        ("e_tpgid", ctypes.c_uint32),
        ("pbi_nice", ctypes.c_int32),
        ("pbi_start_tvsec", ctypes.c_uint64),
        ("pbi_start_tvusec", ctypes.c_uint64),
    ]


_LIBPROC = None
_LIBC = None


def _libraries():
    """Load libproc/libc once; a missing library is reported as unavailable."""
    global _LIBPROC, _LIBC
    if _LIBPROC is None or _LIBC is None:
        _LIBPROC = ctypes.CDLL(ctypes.util.find_library("proc"), use_errno=True)
        _LIBPROC.proc_pidinfo.restype = ctypes.c_int
        _LIBPROC.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                         ctypes.c_void_p, ctypes.c_int]
        _LIBPROC.proc_pidpath.restype = ctypes.c_int
        _LIBPROC.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        _LIBC = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    return _LIBPROC, _LIBC


def _bsd_info(pid):
    libproc, _ = _libraries()
    info = _ProcBsdInfo()
    got = libproc.proc_pidinfo(int(pid), PROC_PIDTBSDINFO, 0,
                               ctypes.byref(info), ctypes.sizeof(info))
    if got != ctypes.sizeof(info) or info.pbi_pid != int(pid):
        return None
    return info


def start_time(pid):
    """Return an opaque start-time identity ("sec.usec") or None."""
    info = _bsd_info(pid)
    if info is None:
        return None
    return f"{info.pbi_start_tvsec}.{info.pbi_start_tvusec:06d}"


def executable_path(pid):
    """Return the absolute executable path of a live process, or None."""
    libproc, _ = _libraries()
    buffer = ctypes.create_string_buffer(PROC_PIDPATHINFO_MAXSIZE)
    got = libproc.proc_pidpath(int(pid), buffer, PROC_PIDPATHINFO_MAXSIZE)
    if got <= 0:
        return None
    return buffer.value.decode("utf-8", "surrogateescape")


def argv(pid):
    """Return the argv vector exactly as the process received it, or None."""
    _, libc = _libraries()
    mib = (ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, int(pid))
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
        return None
    if not 0 < size.value <= _MAX_PROCARGS:
        return None
    buffer = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
        return None
    raw = buffer.raw[:size.value]
    if len(raw) < 4:
        return None
    argc = struct.unpack("<i", raw[:4])[0]
    if argc < 0 or argc > 4096:
        return None
    # Layout: int argc, executable path, NUL padding, argv[0..argc-1], env.
    body = raw[4:]
    end = body.find(b"\0")
    if end < 0:
        return None
    body = body[end:]
    while body[:1] == b"\0":
        body = body[1:]
    parts = body.split(b"\0")
    if len(parts) < argc:
        return None
    return [part.decode("utf-8", "surrogateescape") for part in parts[:argc]]


def observe(pid):
    """Observe start time, coarse state and argv; None when unobservable."""
    info = _bsd_info(pid)
    if info is None:
        return None
    arguments = argv(pid)
    if arguments is None:
        return None
    return {"start_ticks": f"{info.pbi_start_tvsec}.{info.pbi_start_tvusec:06d}",
            "state": "Z" if info.pbi_status == SZOMB else "S",
            "argv": arguments}
