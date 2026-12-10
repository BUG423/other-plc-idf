"""Observed macOS process facts via libproc/sysctl; skipped on other hosts.

These checks use real processes (`/bin/sleep`, `/bin/sh`) so the values come from
the kernel, not from parsing text. Nothing here sends a signal.
"""

import os
import platform
import subprocess
import time

import pytest

pytestmark = pytest.mark.skipif(platform.system() != "Darwin",
                                reason="libproc and sysctl(KERN_PROCARGS2) are macOS-only")

from plc_idf.backends import darwin_proc  # noqa: E402


@pytest.fixture
def child():
    proc = subprocess.Popen(["/bin/sleep", "30"])
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait(timeout=5)


def test_argv_and_executable_path_come_from_the_live_process(child):
    observed = darwin_proc.observe(child.pid)
    assert observed is not None
    assert observed["argv"] == ["/bin/sleep", "30"]
    assert observed["state"] == "S"
    assert darwin_proc.executable_path(child.pid) == "/bin/sleep"


def test_start_time_is_stable_for_one_process_and_differs_for_another(child):
    first = darwin_proc.start_time(child.pid)
    assert first == darwin_proc.start_time(child.pid)
    other = subprocess.Popen(["/bin/sleep", "30"])
    try:
        if darwin_proc.start_time(other.pid) == first:
            # The two processes started inside the same microsecond; that is a
            # legitimate tie, so retry only the comparison, never the identity.
            time.sleep(0.01)
            assert darwin_proc.start_time(other.pid) != first
    finally:
        other.kill()
        other.wait(timeout=5)


def test_an_exited_unreaped_child_is_never_reported_as_live():
    """Measured on macOS 27.2.1: libproc answers ESRCH for such a zombie.

    The contract under test is the one callers rely on: an exited child is never
    reported as a live process. Either `None` (what this host does) or a "Z"
    state satisfies it; "S" with a stale argv would not.
    """
    gone = subprocess.Popen(["/bin/sh", "-c", "exit 0"])
    try:
        time.sleep(0.3)  # long enough for /bin/sh to exit without being reaped
        # The child has exited but is not reaped, so it still owns its pid.
        # Do not spawn a helper process here: creating another Popen reaps it.
        os.kill(gone.pid, 0)
        observed = darwin_proc.observe(gone.pid)
        assert observed is None or observed["state"] == "Z"
    finally:
        gone.wait(timeout=5)
    assert darwin_proc.observe(gone.pid) is None
    assert darwin_proc.executable_path(gone.pid) is None


def test_an_unused_pid_is_reported_as_unobservable():
    unused = 2 ** 22
    while True:
        try:
            os.kill(unused, 0)
        except ProcessLookupError:
            break
        except PermissionError:
            unused += 1
            continue
        unused += 1
    assert darwin_proc.observe(unused) is None
    assert darwin_proc.start_time(unused) is None
