"""Run caller-approved local workers inside an operating-system resource budget."""

from contextlib import contextmanager
from dataclasses import dataclass
from math import isfinite
import os
from pathlib import Path
import subprocess
import sys
from threading import RLock
from time import monotonic

from .governor import Lease


# Isolated startup skips site hooks before the parent attaches the process.
_START = """
import os
import sys

if sys.stdin.buffer.read(1) != b"1":
    sys.exit(125)
if os.name == "posix":
    os.execvp(sys.argv[1], sys.argv[1:])
import subprocess

sys.exit(subprocess.call(sys.argv[1:]))
"""
_POLL = 0.05


class WorkerLimitsUnavailable(RuntimeError):
    """The required operating-system controls could not be established."""


@dataclass(frozen=True)
class WorkerLimits:
    """Aggregate CPU in thousandths of a logical CPU and memory in bytes."""

    cpu_millicores: int
    memory_bytes: int

    def __post_init__(self):
        if type(self.cpu_millicores) is not int or self.cpu_millicores < 10:
            raise ValueError("Expected an integer CPU budget of at least 10 millicores")
        if type(self.memory_bytes) is not int or not 1 <= self.memory_bytes <= 2**63 - 1:
            raise ValueError("Expected a positive memory budget in bytes")


@dataclass(frozen=True)
class WorkerUsage:
    cpu_seconds: float
    peak_memory_bytes: int | None


class WorkerGroup:
    """Apply one budget to all workers and descendants of a caller-owned module.

    Use a single live group per module and budget. The caller supplies the
    module identity, command authorization and selected resource lease.
    """

    def __init__(self, limits: WorkerLimits, *, linux_root: Path | None = None):
        self._limits = limits
        self._linux_root = linux_root
        self._lock = RLock()
        self._backend = None
        self._workers = 0

    def __enter__(self):
        with self._lock:
            if self._backend is not None:
                raise RuntimeError("Worker group is already open")
            try:
                if sys.platform == "win32":
                    from ._worker_windows import WindowsGroup

                    self._backend = WindowsGroup(self._limits)
                elif sys.platform == "linux" and self._linux_root is not None:
                    from ._worker_linux import LinuxGroup

                    self._backend = LinuxGroup(self._limits, self._linux_root)
                else:
                    raise WorkerLimitsUnavailable("No supported worker resource authority supplied")
            except OSError as exc:
                raise WorkerLimitsUnavailable("Cannot configure the worker resource budget") from exc
            return self

    def __exit__(self, *_):
        with self._lock:
            if self._workers:
                raise RuntimeError("Wait for the group's worker calls before closing it")
            self._backend.close()
            self._backend = None

    @property
    def usage(self) -> WorkerUsage:
        with self._lock:
            if self._backend is None:
                raise RuntimeError("Worker group is closed")
            return self._backend.usage()

    @contextmanager
    def _boundary(self):
        with self._lock:
            if self._backend is None:
                raise RuntimeError("Worker group is closed")
            try:
                worker = self._backend.worker()
            except OSError as exc:
                raise WorkerLimitsUnavailable("Cannot create the worker execution boundary") from exc
            self._workers += 1
        try:
            yield worker
        finally:
            worker.close()
            with self._lock:
                self._workers -= 1

    def run(self, lease: Lease, argv, *, timeout: float = 60,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) -> int:
        """Run one command and return its exit code after its process tree stops.

        A live lease is required for launch and checked during execution. Wait
        for this call to return before yielding the lease at a checkpoint.
        """
        if not isinstance(lease, Lease):
            raise TypeError("Expected a Shared resource lease")
        if isinstance(argv, (str, bytes)):
            raise ValueError("Expected an argument sequence")
        command = tuple(os.fspath(arg) for arg in argv)
        if not command or not command[0]:
            raise ValueError("Expected a command")
        if type(timeout) not in (int, float) or not isfinite(timeout) or timeout <= 0:
            raise ValueError("Expected a finite positive worker timeout")
        if stdout == subprocess.PIPE or stderr == subprocess.PIPE:
            raise ValueError("Redirect worker output to a caller-owned stream or file")

        deadline = monotonic() + timeout
        with lease._worker_run(), self._boundary() as worker:
            with subprocess.Popen([sys.executable, "-IBS", "-c", _START, *command],
                                  stdin=subprocess.PIPE, stdout=stdout, stderr=stderr) as process:
                try:
                    try:
                        worker.attach(process.pid)
                    except OSError as exc:
                        raise WorkerLimitsUnavailable("Cannot attach worker to its resource budget") from exc
                    lease.check()
                    process.stdin.write(b"1")
                    process.stdin.close()
                    while True:
                        lease.check()
                        remaining = deadline - monotonic()
                        if remaining <= 0:
                            raise TimeoutError("Worker execution timed out")
                        try:
                            result = process.wait(timeout=min(_POLL, remaining))
                            break
                        except subprocess.TimeoutExpired:
                            continue
                finally:
                    try:
                        worker.stop()
                    finally:
                        if process.poll() is None:
                            process.kill()
                        process.wait()
            lease.check()
        return result
