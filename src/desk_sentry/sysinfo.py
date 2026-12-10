"""CPU, memory and uptime read straight from Windows (ctypes, no extra packages).

These numbers feed the 系統狀態 bubble and page. They are real: the bubble has
to work as the small system monitor it looks like.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass

CpuTimes = tuple[int, int, int]  # idle, kernel (includes idle), user; 100 ns units


@dataclass(frozen=True, slots=True)
class SystemStats:
    cpu_percent: float | None  # None until two samples exist, or when unreadable
    memory_percent: float | None
    memory_used_gb: float | None
    memory_total_gb: float | None
    uptime_seconds: float | None


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = (
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    )


def _filetime(value: wintypes.FILETIME) -> int:
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


def read_cpu_times() -> CpuTimes | None:
    if sys.platform != "win32":
        return None
    idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None
    return _filetime(idle), _filetime(kernel), _filetime(user)


def read_memory() -> tuple[int, int] | None:
    """(total, available) physical bytes."""

    if sys.platform != "win32":
        return None
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(status.ullTotalPhys), int(status.ullAvailPhys)


def read_uptime_seconds() -> float | None:
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    return float(kernel32.GetTickCount64()) / 1000.0


def cpu_percent(previous: CpuTimes, current: CpuTimes) -> float | None:
    """Busy share between two GetSystemTimes samples; None when no time passed."""

    idle = current[0] - previous[0]
    total = (current[1] - previous[1]) + (current[2] - previous[2])
    if total <= 0 or idle < 0:
        return None
    return min(100.0, max(0.0, 100.0 * (total - idle) / total))


class SystemSampler:
    """Call sample() on a timer; CPU load is measured between consecutive calls."""

    def __init__(
        self,
        cpu_times: Callable[[], CpuTimes | None] = read_cpu_times,
        memory: Callable[[], tuple[int, int] | None] = read_memory,
        uptime: Callable[[], float | None] = read_uptime_seconds,
    ) -> None:
        self._cpu_times = cpu_times
        self._memory = memory
        self._uptime = uptime
        self._previous: CpuTimes | None = None

    def sample(self) -> SystemStats:
        try:
            current = self._cpu_times()
        except OSError:
            current = None
        cpu = None
        if current is not None and self._previous is not None:
            cpu = cpu_percent(self._previous, current)
        if current is not None:
            self._previous = current
        try:
            memory = self._memory()
        except OSError:
            memory = None
        memory_percent = used_gb = total_gb = None
        if memory is not None and memory[0] > 0:
            total, available = memory
            used = max(0, total - available)
            memory_percent = min(100.0, 100.0 * used / total)
            used_gb, total_gb = used / 2**30, total / 2**30
        try:
            uptime = self._uptime()
        except OSError:
            uptime = None
        return SystemStats(cpu, memory_percent, used_gb, total_gb, uptime)


def format_uptime(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "—"
    minutes = int(seconds // 60)
    days, rest = divmod(minutes, 24 * 60)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days} 天 {hours} 小時"
    if hours:
        return f"{hours} 小時 {mins} 分"
    return f"{mins} 分"
