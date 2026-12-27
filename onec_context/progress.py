"""Monotonic progress, cooperative cancellation and Windows resource counters."""

import ctypes
import os
import time
from collections.abc import Callable
from threading import Event

from .errors import Problem


class Progress:
    def __init__(self, emit: Callable[[str], None] | None = None, interval: float = 10):
        self._emit = emit
        self._stop = Event()
        self.start = time.monotonic()
        self._next = self.start
        self.interval = interval
        self.step = "start"
        self._detail = ""

    @property
    def elapsed(self) -> float:
        return round(time.monotonic() - self.start, 3)

    def cancel(self) -> None:
        self._stop.set()

    def check(self) -> None:
        if self._stop.is_set():
            raise Problem("CANCELLED", "Операция отменена.")

    def update(self, detail: str = "", *, step: str | None = None) -> None:
        self.check()
        if step is not None:
            self.step = step
        # A long SQL statement may trigger the next update between page writes.
        if step is not None or detail:
            self._detail = detail
        now = time.monotonic()
        if self._emit and (step is not None or now >= self._next):
            self._next = now + self.interval
            self._emit(f"[{self.elapsed:.1f} с] {self.step} {self._detail}".rstrip())


class _MemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("faults", ctypes.c_uint32),
        ("peak", ctypes.c_size_t),
        ("rest", ctypes.c_size_t * 7),
    ]


def io_bytes(handle: int | None) -> tuple[int, int] | None:
    """Cumulative process transfers, not physical disk usage or percent complete."""
    if os.name != "nt" or handle is None:
        return None
    counts = (ctypes.c_uint64 * 6)()
    if ctypes.windll.kernel32.GetProcessIoCounters(ctypes.c_void_p(int(handle)), counts):
        return counts[3], counts[4]
    return None


def peak_working_set(handle: int | None = None) -> int | None:
    """PeakWorkingSetSize in bytes for this process or a still-owned child handle."""
    if os.name != "nt":
        return None
    counters = _MemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    # GetCurrentProcess() returns the documented pseudo handle -1.
    process = ctypes.c_void_p(-1 if handle is None else int(handle))
    if ctypes.windll.psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
        return counters.peak
    return None
