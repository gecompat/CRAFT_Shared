"""Use a disposable SQL pool from two workers on different hosts."""

import argparse
from contextlib import closing
from importlib import import_module
import json
import re
from time import monotonic, sleep

from craft_shared.distributed import DistributedGovernor, SqlPool
from test_distributed import _INITIAL, _sql_connection


def _wait_for(governor, attempt, seconds=60):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        if attempt in governor.pending:
            return
        sleep(0.1)
    raise TimeoutError("Expected waiting worker was not observed")


def background(governor):
    chunks = [1]
    with governor.slot("import", kind="background", allowed=lambda: True) as lease:
        print("Background acquired; start foreground now.", flush=True)
        _wait_for(governor, "search")
        if governor.active != 1:
            raise RuntimeError("The search ran before the safe checkpoint")
        lease.checkpoint()
        chunks.append(2)
    if chunks != [1, 2]:
        raise RuntimeError("Background work did not resume exactly once")


def foreground(governor):
    if governor.active != 1:
        raise RuntimeError("Start this worker after the background acquires")
    with governor.slot("search", kind="interactive", allowed=lambda: True) as lease:
        if governor.active != 1 or "import" not in governor.pending:
            raise RuntimeError("The interactive worker did not win the contested slot")
        lease.check()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("setup", "background", "foreground", "cleanup"))
    parser.add_argument("pool_id", help="Unique synthetic ID beginning with test_")
    parser.add_argument("--factory", help="Importable module:factory for the SQL connection")
    args = parser.parse_args()
    if not re.fullmatch(r"test_[a-z0-9_-]{1,58}", args.pool_id):
        parser.error("Use a unique synthetic pool ID beginning with test_")
    connect = _sql_connection
    if args.factory:
        module, name = args.factory.split(":", 1)
        connect = getattr(import_module(module), name)
    pool = SqlPool(connect, args.pool_id)
    if args.role == "setup":
        with closing(connect()) as db, db.cursor() as cursor:
            cursor.execute("INSERT INTO dbo.craft_resource_pool (pool_id, state) VALUES (%s, %s)",
                           (args.pool_id, _INITIAL))
            db.commit()
        return
    if args.role == "cleanup":
        # Stop both workers before removing the disposable test pool.
        with pool.transaction() as (state, _now, _register):
            if state["attempts"]:
                raise RuntimeError("Reconcile remaining claims before cleanup")
        with closing(connect()) as db, db.cursor() as cursor:
            cursor.execute("DELETE FROM dbo.craft_resource_pool WHERE pool_id = %s",
                           (args.pool_id,))
            db.commit()
            cursor.execute("SELECT COUNT(*) FROM dbo.craft_resource_pool WHERE pool_id = %s",
                           (args.pool_id,))
            if cursor.fetchone()[0] != 0:
                raise RuntimeError("Test pool remains after cleanup")
        return
    governor = DistributedGovernor(pool)
    run = background if args.role == "background" else foreground
    run(governor)
    row, = governor.history
    print(json.dumps({"class": row.kind, "outcome": row.outcome,
                      "queue_seconds": row.queue_seconds, "run_seconds": row.run_seconds}))


if __name__ == "__main__":
    main()
