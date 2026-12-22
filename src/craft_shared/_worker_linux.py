"""Linux worker budgets under a caller-delegated cgroup v2 subtree."""

from pathlib import Path
from time import sleep
from uuid import uuid4

from .workers import WorkerUsage


def _write(path, value):
    path.write_text(str(value), encoding="ascii")


def _fields(path):
    return dict(line.split() for line in path.read_text(encoding="ascii").splitlines())


class _Cgroup:
    def __init__(self, root):
        self._path = root / ("craft-worker-" + uuid4().hex)
        self._path.mkdir()
        try:
            # Verify access before allowing any worker into the subtree.
            _write(self._path / "cgroup.kill", 1)
        except OSError:
            self._path.rmdir()
            raise

    def attach(self, pid):
        _write(self._path / "cgroup.procs", pid)

    def stop(self):
        _write(self._path / "cgroup.kill", 1)
        while _fields(self._path / "cgroup.events")["populated"] == "1":
            sleep(0.01)

    def close(self):
        self._path.rmdir()


class LinuxGroup(_Cgroup):
    def __init__(self, limits, root):
        root = Path(root).resolve(strict=True)
        controllers = (root / "cgroup.subtree_control").read_text(encoding="ascii").split()
        if not {"cpu", "memory"}.issubset(controllers):
            raise OSError("CPU and memory controllers must be delegated and enabled")
        super().__init__(root)
        try:
            _write(self._path / "cpu.max", f"{limits.cpu_millicores * 100} 100000")
            _write(self._path / "memory.max", limits.memory_bytes)
            _write(self._path / "memory.swap.max", 0)
            _write(self._path / "cgroup.subtree_control", "+cpu +memory")
        except OSError:
            self.close()
            raise

    def worker(self):
        return _Cgroup(self._path)

    def usage(self):
        cpu = int(_fields(self._path / "cpu.stat")["usage_usec"]) / 1_000_000
        try:
            memory = int((self._path / "memory.peak").read_text(encoding="ascii"))
        except FileNotFoundError:
            memory = None
        return WorkerUsage(cpu, memory)
