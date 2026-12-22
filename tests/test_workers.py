"""Exercise native resource limits with synthetic local process trees."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase

from craft_shared.governor import Governor, Lease
from craft_shared.resources import CapacityDecision, ResourceHost, ResourcePool
from craft_shared.workers import WorkerGroup, WorkerLimits, WorkerLimitsUnavailable


_MIB = 1024**2
_TIMEOUT = 12
_LINUX_ROOT = os.environ.get("CRAFT_TEST_WORKER_CGROUP")
_RUN = os.environ.get("CRAFT_TEST_WORKER_RUN", "local")
_REPORT = os.environ.get("CRAFT_TEST_WORKER_REPORT") == "1"
_PYTHON = (sys.executable, "-IBS", "-c")


def _until(predicate):
    deadline = monotonic() + _TIMEOUT
    while not predicate():
        if monotonic() >= deadline:
            raise TimeoutError("Expected worker event was not observed")
        sleep(0.01)


def _pid_stopped(pid):
    if sys.platform == "linux":
        try:
            status = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except FileNotFoundError:
            return True
        return status in ("Z", "X")
    import ctypes as c
    from ctypes import wintypes as w

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    kernel.WaitForSingleObject.argtypes = (w.HANDLE, w.DWORD)
    kernel.WaitForSingleObject.restype = w.DWORD
    handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return c.get_last_error() == 87  # Unknown PID
    try:
        return kernel.WaitForSingleObject(handle, 0) == 0
    finally:
        kernel.CloseHandle(handle)


def _windows_memory(pid):
    import ctypes as c
    from ctypes import wintypes as w

    class Counters(c.Structure):
        _fields_ = [("size", w.DWORD), ("faults", w.DWORD),
                    ("peak_rss", c.c_size_t), ("rss", c.c_size_t),
                    ("pool_and_pagefile", c.c_size_t * 6),
                    ("private_commit", c.c_size_t)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    psapi = c.WinDLL("psapi", use_last_error=True)
    psapi.GetProcessMemoryInfo.argtypes = (w.HANDLE, c.POINTER(Counters), w.DWORD)
    psapi.GetProcessMemoryInfo.restype = w.BOOL
    handle = kernel.OpenProcess(0x410, False, pid)  # Query information and read VM.
    if not handle:
        raise c.WinError(c.get_last_error())
    try:
        values = Counters()
        values.size = c.sizeof(values)
        if not psapi.GetProcessMemoryInfo(handle, c.byref(values), values.size):
            raise c.WinError(c.get_last_error())
        return values.private_commit, values.rss
    finally:
        kernel.CloseHandle(handle)


class WorkerLimitsTest(TestCase):
    def setUp(self):
        if not (sys.platform == "win32" or sys.platform == "linux" and _LINUX_ROOT):
            self.skipTest("Native worker test requires Windows or an enabled delegated cgroup")
        temporary = TemporaryDirectory(prefix="craft-workers-" + _RUN + "-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def group(self, cpu=900, memory=96):
        try:
            group = WorkerGroup(WorkerLimits(cpu, memory * _MIB), linux_root=_LINUX_ROOT)
            group.__enter__()
        except WorkerLimitsUnavailable:
            if _REPORT:
                raise
            self.skipTest("Native worker resource controls are unavailable")
        self.addCleanup(group.__exit__, None, None, None)
        return group

    def launch(self, governor, group, name, code, *args, kind="interactive",
               allowed=lambda: True, timeout=_TIMEOUT, check=True):
        with governor.slot(name, kind=kind, allowed=allowed, timeout=_TIMEOUT) as lease:
            result = group.run(lease, (*_PYTHON, code, *args), timeout=timeout)
            if check and result:
                raise subprocess.CalledProcessError(result, name)
            return result

    def test_native_resource_budget_and_admission_fallback(self):
        controls = ExitStack()
        self.addCleanup(controls.close)
        permitted = True
        group = None

        def apply(capacity):
            nonlocal group
            controls.close()
            group = None
            if not permitted:
                raise PermissionError("Synthetic loss of native controller access")
            group = controls.enter_context(WorkerGroup(
                WorkerLimits(250 * capacity, 96 * _MIB), linux_root=_LINUX_ROOT,
            ))

        pool = ResourcePool(2, apply_optional_native_limit=apply)
        target = ResourceHost({"device": pool}, {"work": "device"})
        first = pool.update_load(0)
        if not first.native_limit_active and not _REPORT:
            self.skipTest("Native worker resource controls are unavailable")
        self.assertEqual(first, CapacityDecision(2, True))
        with target.slot("work", "native", kind="interactive", allowed=lambda: True) as lease:
            self.assertEqual(group.run(lease, (*_PYTHON, "pass")), 0)
        permitted = False
        self.assertEqual(pool.update_load(1), CapacityDecision(1, False))
        self.assertIsNone(group)
        with target.slot("work", "internal", kind="interactive", allowed=lambda: True):
            self.assertEqual(pool.governor.active, 1)
            with self.assertRaises(TimeoutError), target.slot(
                "work", "over-capacity", kind="interactive", allowed=lambda: True, timeout=0,
            ):
                self.fail("An optional controller outage overbooked internal capacity")
        permitted = True
        self.assertEqual(pool.update_load(0), CapacityDecision(2, True))
        with target.slot("work", "recovered", kind="interactive", allowed=lambda: True) as lease:
            self.assertEqual(group.run(lease, (*_PYTHON, "pass")), 0)
        self.assertEqual(pool.governor.active, 0)

    def test_local_inference_requires_granted_native_boundary(self):
        prediction = self.root / "predictions"
        # A small nearest-neighbor classifier using only synthetic examples.
        predict = """from pathlib import Path
import sys
examples = [((0, 0), 0), ((1, 0), 0), ((0, 1), 0),
            ((9, 9), 1), ((9, 8), 1), ((8, 9), 1)]
def classify(point):
    nearest = sorted(examples, key=lambda row: sum((a - b)**2 for a, b in zip(row[0], point)))
    return int(sum(label for _, label in nearest[:3]) >= 2)
Path(sys.argv[1]).write_text(' '.join(str(classify(point)) for point in [(1, 2), (8, 7)]))
"""
        cmd = (*_PYTHON, predict, prediction)
        group = self.group()
        with self.assertRaises(PermissionError):
            group.run(Lease(lambda: True), cmd)
        governor = Governor()
        with governor.slot("granted", kind="interactive", allowed=lambda: True) as lease:
            with self.assertRaises(RuntimeError):
                WorkerGroup(WorkerLimits(100, _MIB)).run(lease, cmd)
            self.assertFalse(prediction.exists())
            self.assertEqual(group.run(lease, cmd), 0)
            self.assertEqual(prediction.read_text(), "0 1")
        prediction.unlink()
        with self.assertRaises(PermissionError):
            group.run(lease, cmd)
        self.assertFalse(prediction.exists())

    def test_aggregate_cpu_and_memory_are_enforced_independently(self):
        smaller = self.group(cpu=250, memory=96)
        larger = self.group(cpu=750, memory=192)
        governor = Governor(3)
        burn = """from time import monotonic
end = monotonic() + 2.5
value = 1
while monotonic() < end:
    value = (value * 17 + 3) % 99991
"""
        with ThreadPoolExecutor(3) as pool:
            start = monotonic()
            futures = [pool.submit(self.launch, governor, group, name, burn)
                       for group, name in ((smaller, "cpu-first"), (smaller, "cpu-second"),
                                           (larger, "cpu-other"))]
            for future in futures:
                future.result(_TIMEOUT)
            elapsed = monotonic() - start
        low, high = smaller.usage.cpu_seconds, larger.usage.cpu_seconds
        if _REPORT:
            print(f"CPU wall={elapsed:.3f}s smaller(two workers)={low:.3f}s larger={high:.3f}s",
                  flush=True)
        self.assertGreater(low, 0.1)
        self.assertLess(low, elapsed * 0.43)
        self.assertGreater(high, low * 1.3)
        self.assertLess(high, elapsed)

        allocate = """import os, sys
from pathlib import Path
from time import monotonic, sleep
try:
    payload = bytearray(int(sys.argv[1]) * 1024**2)
except MemoryError:
    sys.exit(46)
for index in range(0, len(payload), 4096):
    payload[index] = 1
if len(sys.argv) > 2:
    Path(sys.argv[2]).write_text(str(os.getpid()))
    deadline = monotonic() + 8
    while not Path(sys.argv[3]).exists():
        if monotonic() >= deadline:
            sys.exit(7)
        sleep(0.01)
"""
        ready, release = self.root / "allocated", self.root / "release"
        holder_memory = None
        with ThreadPoolExecutor(3) as pool:
            holder = pool.submit(self.launch, governor, smaller, "memory-first", allocate,
                                 "52", ready, release, check=False)
            try:
                _until(lambda: ready.exists() and ready.stat().st_size > 0)
                if sys.platform == "win32":
                    holder_memory = _windows_memory(int(ready.read_text()))
                overflow = pool.submit(self.launch, governor, smaller, "memory-second",
                                       allocate, "52", check=False)
                unaffected = pool.submit(self.launch, governor, larger, "memory-other",
                                         allocate, "128")
                second = overflow.result(_TIMEOUT)
                unaffected.result(_TIMEOUT)
            finally:
                release.touch()
            first = holder.result(_TIMEOUT)
        if sys.platform == "win32":
            self.assertEqual((first, second), (0, 46), "Expected an explicit failed commit")
            private, resident = holder_memory
            self.assertGreaterEqual(private, 52 * _MIB)
            self.assertGreaterEqual(resident, 52 * _MIB)
            self.assertLess(private, 96 * _MIB)
            if _REPORT:
                print(f"Windows holder private commit={private} bytes, RSS={resident} bytes; "
                      "second commit denied", flush=True)
        else:
            self.assertIn(-9, (first, second), "Expected a cgroup memory kill under contention")
            self.assertIn(0, (first, second), "Expected one allocation to fit the module budget")
        small_peak, large_peak = smaller.usage.peak_memory_bytes, larger.usage.peak_memory_bytes
        if _REPORT:
            print(f"Memory peak bytes smaller={small_peak} larger={large_peak}; "
                  f"smaller excess observed={first != 0 or second != 0}", flush=True)
        if small_peak is not None:
            self.assertGreaterEqual(small_peak, 52 * _MIB)
            if sys.platform == "linux":
                self.assertLessEqual(small_peak, 96 * _MIB)
        if large_peak is not None:
            self.assertGreaterEqual(large_peak, 128 * _MIB)
            self.assertLessEqual(large_peak, 192 * _MIB)
        self.assertEqual((governor.active, governor.pending), (0, ()))

    def test_priority_at_safe_checkpoint_and_queued_revocation(self):
        importer, searcher = self.group(), self.group()
        governor = Governor()
        ready, release, notes = (self.root / name for name in ("started", "release", "effects"))
        permitted = Event()
        permitted.set()
        first_chunk = """from pathlib import Path
import sys
from time import sleep
Path(sys.argv[1]).touch()
while not Path(sys.argv[2]).exists():
    sleep(0.01)
with Path(sys.argv[3]).open('a') as effects:
    effects.write('chunk-1\\n')
"""
        append = """from pathlib import Path
import sys
with Path(sys.argv[1]).open('a') as effects:
    effects.write(sys.argv[2] + '\\n')
"""

        def import_document():
            with governor.slot("import", kind="background", allowed=lambda: True) as lease:
                self.assertEqual(importer.run(lease, (*_PYTHON, first_chunk, ready, release, notes)), 0)
                lease.checkpoint()
                self.assertEqual(importer.run(lease, (*_PYTHON, append, notes, "chunk-2")), 0)

        with ThreadPoolExecutor(3) as pool:
            background = pool.submit(import_document)
            try:
                _until(ready.exists)
                search = pool.submit(self.launch, governor, searcher, "search", append,
                                     notes, "search")
                revoked = pool.submit(self.launch, governor, importer, "revoked", append,
                                      notes, "disabled", kind="background", allowed=permitted.is_set)
                _until(lambda: set(governor.pending) == {"search", "revoked"})
                permitted.clear()
                self.assertEqual(governor.active, 1)
                self.assertFalse(notes.exists(), "Search ran before the safe checkpoint")
            finally:
                release.touch()
            search.result(_TIMEOUT)
            with self.assertRaises(PermissionError):
                revoked.result(_TIMEOUT)
            background.result(_TIMEOUT)
        self.assertEqual(notes.read_text().splitlines(), ["chunk-1", "search", "chunk-2"])
        self.assertEqual((governor.active, governor.pending), (0, ()))
        observations = {row.attempt_id: row for row in governor.history}
        self.assertEqual(observations["revoked"].outcome, "denied")
        self.assertGreater(observations["search"].queue_seconds, 0)
        self.assertGreater(observations["import"].queue_seconds, 0)
        if _REPORT:
            for name in ("search", "import"):
                row = observations[name]
                print(f"{row.kind} queue={row.queue_seconds:.3f}s run={row.run_seconds:.3f}s",
                      flush=True)

    def test_cancel_revoke_timeout_and_crash_stop_owned_descendants(self):
        main, independent = self.group(), self.group()
        governor = Governor(2)
        descendant = (
            "from pathlib import Path; import os, sys, time; "
            "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(20)"
        )
        parent = """from pathlib import Path
import os, subprocess, sys
from time import sleep
subprocess.Popen([sys.executable, '-IBS', '-c', sys.argv[1], sys.argv[2]])
while not Path(sys.argv[2]).exists():
    sleep(0.01)
if sys.argv[3] == 'crash':
    os._exit(37)
sleep(20)
"""
        for mode, error in (("cancel", CancelledError), ("revoke", PermissionError),
                            ("timeout", TimeoutError), ("crash", subprocess.CalledProcessError)):
            with self.subTest(mode=mode), ThreadPoolExecutor(2) as pool:
                permitted = Event()
                permitted.set()
                pidfile = self.root / mode
                running = pool.submit(self.launch, governor, main, mode, parent,
                                      descendant, pidfile, mode, allowed=permitted.is_set,
                                      timeout=2 if mode == "timeout" else _TIMEOUT)
                _until(lambda: pidfile.exists() and pidfile.stat().st_size > 0)
                if mode == "cancel":
                    self.assertTrue(governor.cancel(mode))
                elif mode == "revoke":
                    permitted.clear()
                pool.submit(self.launch, governor, independent, "independent-" + mode,
                            "pass").result(_TIMEOUT)
                with self.assertRaises(error):
                    running.result(_TIMEOUT)
                self.assertTrue(_pid_stopped(int(pidfile.read_text())))
                self.assertEqual((governor.active, governor.pending), (0, ()))
        self.assertEqual(self.launch(governor, main, "reuse", "pass"), 0)
