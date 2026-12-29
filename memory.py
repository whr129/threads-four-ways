"""Measures the memory a process and all its children use, on Linux and macOS."""

import ctypes
import platform
import re
import subprocess
import time
from pathlib import Path

MAC = platform.system() == "Darwin"


def mac_usage(pid, flavor, field):
    """One field of rusage_info_v<flavor>: a 16-byte uuid, then 64-bit numbers."""
    info = (ctypes.c_uint64 * 64)()
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    if lib.proc_pid_rusage(pid, flavor, ctypes.byref(info)) != 0:
        raise OSError(ctypes.get_errno(), f"proc_pid_rusage failed for {pid}")
    return info[2 + field]


def peak(pid):
    """The most bytes a running process has held so far, or 0 if it has just exited.

    getrusage is not used, because on Linux its maximum includes the runner itself.
    """
    try:
        if MAC:
            return mac_usage(pid, 4, 28)  # ri_lifetime_max_phys_footprint
        status = Path(f"/proc/{pid}/status").read_text()
        found = re.search(r"^VmHWM:\s+(\d+) kB", status, re.M)
        return int(found[1]) * 1024 if found else 0
    except OSError:
        return 0


def one_process(pid):
    """Bytes in use. Memory shared between processes is split between them on Linux."""
    if not MAC:
        rollup = Path(f"/proc/{pid}/smaps_rollup").read_text()
        return int(re.search(r"^Pss:\s+(\d+) kB", rollup, re.M)[1]) * 1024
    return mac_usage(pid, 0, 7)  # ri_phys_footprint, as in Activity Monitor


def family(pid):
    """The process and everything it started."""
    table = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=True)
    pairs = [tuple(map(int, line.split())) for line in table.stdout.splitlines()]
    found = [pid]
    for parent in found:
        found += [child for child, its_parent in pairs if its_parent == parent]
    return found


def measure(command, cwd):
    """Start a program, wait until it says it is ready, and return (bytes, processes)."""
    with subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
        if p.stdout.readline().strip() != "ready":
            raise RuntimeError(f"Failed: {' '.join(command)}")
        time.sleep(0.3)
        pids = family(p.pid)
        total = sum(one_process(pid) for pid in pids)
        p.stdin.close()
        p.wait(timeout=60)
    if p.returncode:
        raise RuntimeError(f"Failed: {' '.join(command)}")
    return total, len(pids)
