"""
Жёсткие лимиты процесса через Windows Job Objects.

Зачем: подпроцесс сам по себе лимитов не имеет, а опрос RSS через psutil
пропускает всплески между опросами и не мешает потомству разбежаться. Job Object
даёт ядровые лимиты и атомарное убийство всего дерева.

Что даёт:

* ``JOB_OBJECT_LIMIT_PROCESS_MEMORY`` / ``_JOB_MEMORY`` — лимит памяти;
* ``JOB_OBJECT_LIMIT_ACTIVE_PROCESS`` — лимит числа процессов в job;
* ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` — закрытие handle убивает всё дерево;
* ``TerminateJobObject`` — атомарное убийство дерева при срабатывании лимита.

Гонка «процесс уже запущен, но ещё не в job» устраняется через
``CREATE_SUSPENDED``: процесс создаётся остановленным, привязывается к job и
только потом возобновляется (``NtResumeProcess``).
"""

from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes
from dataclasses import dataclass
from typing import List, Optional, Tuple

IS_SUPPORTED = os.name == "nt"

# Job Object limit flags
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

# Права на процесс
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_SUSPEND_RESUME = 0x0800

CREATE_SUSPENDED = 0x00000004

_large = wintypes.LARGE_INTEGER if hasattr(wintypes, "LARGE_INTEGER") else ctypes.c_longlong


if IS_SUPPORTED:
    # Явные прототипы: без argtypes/restype ctypes угадывает типы, и на 64-битных
    # HANDLE/указателях это даёт мусор вместо ошибки.
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll", use_last_error=True)

    _kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    _ntdll.NtResumeProcess.restype = ctypes.c_long


class JobError(RuntimeError):
    """Не удалось создать job или привязать к нему процесс."""


if IS_SUPPORTED:

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", _large),
            ("PerJobUserTimeLimit", _large),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


@dataclass(frozen=True)
class JobLimits:
    """Лимиты, которые применяются к процессу и всему его потомству."""

    memory_mb: int
    max_processes: int


class ProcessJob:
    """Job Object: привязка процесса, лимиты, атомарное убийство дерева."""

    def __init__(self, limits: JobLimits):
        if not IS_SUPPORTED:
            raise JobError("Job Objects доступны только на Windows")
        self.limits = limits
        self._handle = _kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise JobError(f"CreateJobObjectW: код {ctypes.get_last_error()}")
        self._apply_limits()

    def _apply_limits(self) -> None:
        memory_bytes = int(self.limits.memory_mb) * 1024 * 1024
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | _JOB_OBJECT_LIMIT_JOB_MEMORY
            | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        info.BasicLimitInformation.ActiveProcessLimit = int(self.limits.max_processes)
        info.ProcessMemoryLimit = memory_bytes
        info.JobMemoryLimit = memory_bytes
        ok = _kernel32.SetInformationJobObject(
            self._handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            error = ctypes.get_last_error()
            self.close()
            raise JobError(f"SetInformationJobObject: код {error}")

    def assign(self, process_handle: int) -> None:
        if not _kernel32.AssignProcessToJobObject(self._handle, process_handle):
            raise JobError(f"AssignProcessToJobObject: код {ctypes.get_last_error()}")

    def terminate(self) -> None:
        """Атомарно убивает все процессы job."""
        if self._handle:
            _kernel32.TerminateJobObject(self._handle, 1)

    def peak_memory_mb(self) -> Optional[float]:
        """Пиковое потребление памяти job (по данным ядра, без опроса)."""
        if not self._handle:
            return None
        info = _ExtendedLimits()
        returned = wintypes.DWORD()
        ok = _kernel32.QueryInformationJobObject(
            self._handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
            ctypes.byref(returned),
        )
        if not ok:
            return None
        return round(info.PeakJobMemoryUsed / (1024 * 1024), 1)

    def close(self) -> None:
        if self._handle:
            _kernel32.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self) -> "ProcessJob":
        return self

    def __exit__(self, *exc_info) -> None:
        self.terminate()
        self.close()


def _open_process(pid: int) -> int:
    handle = _kernel32.OpenProcess(
        _PROCESS_TERMINATE | _PROCESS_SET_QUOTA | _PROCESS_SUSPEND_RESUME, False, pid
    )
    if not handle:
        raise JobError(f"OpenProcess({pid}): код {ctypes.get_last_error()}")
    return handle


def _terminate_process(pid: int) -> None:
    """Убивает конкретный процесс, даже если он не попал в job."""
    handle = _kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
    if not handle:
        return
    try:
        _kernel32.TerminateProcess(handle, 1)
    finally:
        _kernel32.CloseHandle(handle)


def _resume_process(process_handle: int) -> None:
    # NtResumeProcess снимает заморозку со всех потоков процесса.
    status = _ntdll.NtResumeProcess(process_handle)
    if status != 0:
        raise JobError(f"NtResumeProcess: статус 0x{status & 0xFFFFFFFF:08x}")


def popen_in_job(cmd: List[str], limits: JobLimits, **kwargs) -> Tuple[subprocess.Popen, ProcessJob]:
    """
    Запускает процесс приостановленным, привязывает к job и только потом возобновляет.

    Так между стартом процесса и его присоединением к job не существует окна, в
    котором потомство могло бы остаться вне лимитов.
    """
    if not IS_SUPPORTED:
        raise JobError("Job Objects доступны только на Windows")
    job = ProcessJob(limits)
    flags = int(kwargs.pop("creationflags", 0)) | CREATE_SUSPENDED
    process_handle = None
    proc = None
    try:
        proc = subprocess.Popen(cmd, creationflags=flags, **kwargs)  # noqa: S603
        process_handle = _open_process(proc.pid)
        job.assign(process_handle)
        _resume_process(process_handle)
        return proc, job
    except (OSError, JobError, BaseException):
        # TerminateJobObject не достанет процесс, который не успел попасть в job,
        # поэтому приостановленный процесс убивается отдельно — иначе он останется
        # висеть навсегда (заморожен и без лимитов).
        if proc is not None:
            _terminate_process(proc.pid)
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001 — процесс мог уже умереть
                pass
        job.terminate()
        job.close()
        raise
    finally:
        if process_handle:
            _kernel32.CloseHandle(process_handle)
