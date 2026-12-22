"""Windows worker budgets using nested Job Objects."""

import ctypes as c
from ctypes import wintypes as w
import os
from time import sleep

from .workers import WorkerUsage


class _BasicLimits(c.Structure):
    _fields_ = [
        ("process_time", c.c_longlong), ("job_time", c.c_longlong),
        ("flags", w.DWORD), ("ws_min", c.c_size_t), ("ws_max", c.c_size_t),
        ("active", w.DWORD), ("affinity", c.c_size_t), ("priority", w.DWORD),
        ("scheduling", w.DWORD),
    ]


class _ExtendedLimits(c.Structure):
    _fields_ = [
        ("basic", _BasicLimits), ("io", c.c_ulonglong * 6),
        ("process_memory", c.c_size_t), ("job_memory", c.c_size_t),
        ("peak_process_memory", c.c_size_t), ("peak_job_memory", c.c_size_t),
    ]


class _Accounting(c.Structure):
    _fields_ = [
        ("user_time", c.c_longlong), ("kernel_time", c.c_longlong),
        ("period_user_time", c.c_longlong), ("period_kernel_time", c.c_longlong),
        ("page_faults", w.DWORD), ("process_count", w.DWORD),
        ("active", w.DWORD), ("terminated", w.DWORD),
    ]


class _CpuRate(c.Structure):
    _fields_ = [("flags", w.DWORD), ("rate", w.DWORD)]


_kernel = c.WinDLL("kernel32", use_last_error=True)


def _api(name, result, *args):
    func = getattr(_kernel, name)
    func.restype = result
    func.argtypes = args
    return func


_create = _api("CreateJobObjectW", w.HANDLE, c.c_void_p, w.LPCWSTR)
_open_process = _api("OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_close = _api("CloseHandle", w.BOOL, w.HANDLE)
_assign = _api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
_terminate = _api("TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
_set = _api("SetInformationJobObject", w.BOOL, w.HANDLE, c.c_int, c.c_void_p, w.DWORD)
_query = _api("QueryInformationJobObject", w.BOOL, w.HANDLE, c.c_int, c.c_void_p,
              w.DWORD, c.POINTER(w.DWORD))

_BASIC_ACCOUNTING = 1
_EXTENDED_LIMITS = 9
_CPU_RATE = 15
_KILL_ON_CLOSE = 0x2000
_JOB_MEMORY = 0x200
_CPU_ENABLE_HARD_CAP = 0x1 | 0x4
_PROCESS_SET_QUOTA_AND_TERMINATE = 0x100 | 0x1


def _checked(result):
    if not result:
        raise c.WinError(c.get_last_error())
    return result


class _Job:
    def __init__(self, parent=None, memory_bytes=0):
        self._parent = parent
        self._handle = _checked(_create(None, None))
        try:
            limits = _ExtendedLimits()
            limits.basic.flags = _KILL_ON_CLOSE
            if memory_bytes:
                if memory_bytes > c.c_size_t(-1).value:
                    raise OSError("Memory budget exceeds the native job limit")
                limits.basic.flags |= _JOB_MEMORY
                limits.job_memory = memory_bytes
            self._set(_EXTENDED_LIMITS, limits)
        except BaseException:
            self.close()
            raise

    def _set(self, category, values):
        _checked(_set(self._handle, category, c.byref(values), c.sizeof(values)))

    def _read(self, category, structure):
        values = structure()
        _checked(_query(self._handle, category, c.byref(values), c.sizeof(values), None))
        return values

    def attach(self, pid):
        process = _checked(_open_process(_PROCESS_SET_QUOTA_AND_TERMINATE, False, pid))
        try:
            _checked(_assign(self._parent._handle, process))
            _checked(_assign(self._handle, process))
        finally:
            _checked(_close(process))

    def stop(self):
        if self._read(_BASIC_ACCOUNTING, _Accounting).active:
            _checked(_terminate(self._handle, 1))
            while self._read(_BASIC_ACCOUNTING, _Accounting).active:
                sleep(0.01)

    def close(self):
        _checked(_close(self._handle))


class WindowsGroup(_Job):
    def __init__(self, limits):
        logical_cpus = os.cpu_count() or 1
        rate = min(10_000, limits.cpu_millicores * 10 // logical_cpus)
        if rate < 1:
            raise OSError("CPU budget is below the available Job Object precision")
        super().__init__(memory_bytes=limits.memory_bytes)
        try:
            self._set(_CPU_RATE, _CpuRate(_CPU_ENABLE_HARD_CAP, rate))
            observed = self._read(_CPU_RATE, _CpuRate)
            accounting = self._read(_EXTENDED_LIMITS, _ExtendedLimits)
            if ((observed.flags, observed.rate) != (_CPU_ENABLE_HARD_CAP, rate)
                    or accounting.job_memory != limits.memory_bytes
                    or not accounting.basic.flags & _JOB_MEMORY):
                raise OSError("Job Object did not retain the required worker limits")
        except BaseException:
            self.close()
            raise

    def worker(self):
        return _Job(parent=self)

    def usage(self):
        times = self._read(_BASIC_ACCOUNTING, _Accounting)
        memory = self._read(_EXTENDED_LIMITS, _ExtendedLimits)
        return WorkerUsage((times.user_time + times.kernel_time) / 10_000_000,
                           memory.peak_job_memory)
