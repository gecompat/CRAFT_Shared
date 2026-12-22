"""Run the native worker tests inside an explicitly owned probe scope."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


def _activate(scope_name):
    membership = Path("/proc/self/cgroup").read_text().splitlines()
    _, unified = next(line.split("::") for line in membership if line.startswith("0::"))
    scope = Path("/sys/fs/cgroup") / unified.lstrip("/")
    if scope.name != scope_name:
        raise RuntimeError("Start this probe in its own named, delegated user scope")
    if (scope / "cgroup.procs").read_text().split() != [str(os.getpid())]:
        raise RuntimeError("The scope must contain only this probe")
    supervisor = scope / "supervisor"
    supervisor.mkdir()
    (supervisor / "cgroup.procs").write_text(str(os.getpid()))
    (scope / "cgroup.subtree_control").write_text("+cpu +memory")
    return scope


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("-k", help="Run matching unittest cases only")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9]{6,24}", args.run_id):
        parser.error("Use a unique lower-case alphanumeric run ID of 6 to 24 characters")

    repo = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(repo / "src"), "PYTHONDONTWRITEBYTECODE": "1",
           "CRAFT_TEST_WORKER_RUN": args.run_id, "CRAFT_TEST_WORKER_REPORT": "1"}
    scope = None
    print(f"Run {args.run_id}, runtime={sys.platform}, Python={sys.version.split()[0]}", flush=True)
    if sys.platform == "linux":
        scope = _activate(f"craft-workers-{args.run_id}.scope")
        env["CRAFT_TEST_WORKER_CGROUP"] = str(scope)
        children = {item.name for item in scope.iterdir() if item.is_dir()}
        print(f"Baseline own cgroup children: {len(children)} (supervisor)", flush=True)
    else:
        env.pop("CRAFT_TEST_WORKER_CGROUP", None)
        print("Baseline unnamed worker jobs: 0", flush=True)

    with TemporaryDirectory(prefix="craft-workers-" + args.run_id + "-") as temporary:
        env.update(TEMP=temporary, TMP=temporary, TMPDIR=temporary)
        try:
            command = [sys.executable, "-B", "-m", "unittest", "discover", "-v",
                       "-s", "tests", "-p", "test_workers.py"]
            if args.k:
                command.extend(("-k", args.k))
            result = subprocess.run(command, cwd=repo, env=env, check=False).returncode
        finally:
            if scope is not None:
                current = {item.name for item in scope.iterdir() if item.is_dir()}
                if current != children:
                    raise RuntimeError("Owned worker cgroup inventory differs from baseline")
                print("Final worker cgroup inventory matches baseline", flush=True)
    if Path(temporary).exists():
        raise RuntimeError("Probe temporary directory remains")
    print("Final probe temporary directory absent", flush=True)
    return result


if __name__ == "__main__":
    sys.exit(main())
