"""Use separate real processes. Enable SQL Server with CRAFT_TEST_SQL_POOL=1."""

from concurrent.futures import CancelledError
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time_ns
from unittest import TestCase
from uuid import uuid4

from craft_shared.distributed import DistributedGovernor, SqlPool
from craft_shared.request import admission


_INITIAL = ('{"attempts":{},"burst":0,"capacity":1,"max":2,"min":0,'
            '"next":0,"version":1}')
_SQL = os.environ.get("CRAFT_TEST_SQL_POOL") == "1"
_LIMIT = 25


@dataclass(frozen=True)
class LocalPool:
    path: Path

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, isolation_level=None, timeout=5)) as db:
            db.execute("BEGIN IMMEDIATE")
            state = json.loads(db.execute("SELECT state FROM pool").fetchone()[0])
            def register(attempt_id):
                try:
                    db.execute("INSERT INTO seen VALUES (?)", (attempt_id,))
                except sqlite3.IntegrityError:
                    raise ValueError("Reused attempt ID") from None

            yield state, time_ns() // 1_000_000, register
            db.execute("UPDATE pool SET state = ?", (json.dumps(state),))
            db.commit()


def _sql_connection():
    import pymssql

    return pymssql.connect(
        server=os.environ["CRAFT_TEST_SQL_SERVER"],
        database=os.environ["CRAFT_TEST_SQL_DATABASE"],
        user=os.environ["CRAFT_TEST_SQL_USER"],
        password=os.environ["CRAFT_TEST_SQL_PASSWORD"],
        appname="craft-shared-resource-test",
        login_timeout=3,
        timeout=3,
    )


def _worker(pool, attempt, kind, output, proceed, mode, permitted):
    governor = DistributedGovernor(pool, poll_seconds=0.05)
    guard = admission(permitted.is_set) if mode == "admission" else permitted.is_set
    try:
        with governor.slot(attempt, kind=kind, allowed=guard, timeout=_LIMIT) as lease:
            output.put((attempt, "entered"))
            if not proceed.wait(_LIMIT):
                raise TimeoutError("Missing signal to continue")
            if mode == "checkpoint":
                output.put((attempt, "checkpoint"))
                lease.checkpoint()
                output.put((attempt, "resumed"))
    except CancelledError:
        output.put((attempt, "cancelled"))
    except PermissionError:
        output.put((attempt, "denied"))
    else:
        output.put((attempt, "completed"))
    output.put((attempt, governor.history[0]))


class DistributedPoolTest(TestCase):
    def setUp(self):
        if _SQL:
            self.pool_id = "test_" + uuid4().hex
            self.pool = SqlPool(_sql_connection, self.pool_id)
            self.addCleanup(self._remove_sql_pool)
            with closing(_sql_connection()) as db, db.cursor() as cursor:
                cursor.execute("INSERT INTO dbo.craft_resource_pool (pool_id, state) VALUES (%s, %s)",
                               (self.pool_id, _INITIAL))
                db.commit()
        else:
            directory = TemporaryDirectory(prefix="craft-pool-")
            self.addCleanup(directory.cleanup)
            self.pool = LocalPool(Path(directory.name) / "scheduler.sqlite")
            with closing(sqlite3.connect(self.pool.path)) as db:
                db.execute("CREATE TABLE pool (state TEXT NOT NULL)")
                db.execute("CREATE TABLE seen (attempt_id TEXT PRIMARY KEY)")
                db.execute("INSERT INTO pool VALUES (?)", (_INITIAL,))
                db.commit()
        self.control = DistributedGovernor(self.pool, poll_seconds=0.05)
        self.ctx = multiprocessing.get_context("spawn")
        self.output = self.ctx.Queue()
        self.addCleanup(self.output.close)
        self.addCleanup(self.output.cancel_join_thread)
        self.messages = {}

    def _remove_sql_pool(self):
        # All workers have exited by the time the test fixture reaches cleanup.
        with closing(_sql_connection()) as db, db.cursor() as cursor:
            cursor.execute("DELETE FROM dbo.craft_resource_pool WHERE pool_id = %s",
                           (self.pool_id,))
            db.commit()
            cursor.execute("SELECT COUNT(*) FROM dbo.craft_resource_pool WHERE pool_id = %s",
                           (self.pool_id,))
            self.assertEqual(cursor.fetchone()[0], 0)

    def _start(self, attempt, kind="interactive", mode="normal"):
        proceed, permitted = self.ctx.Event(), self.ctx.Event()
        permitted.set()
        process = self.ctx.Process(target=_worker, args=(
            self.pool, attempt, kind, self.output, proceed, mode, permitted,
        ))
        process.start()
        self.addCleanup(self._stop, process, proceed, permitted)
        return process, proceed, permitted

    @staticmethod
    def _stop(process, *events):
        process.join(0.1)
        if process.is_alive():
            process.kill()
            process.join(5)
        process.close()

    def _take(self, attempt):
        deadline = monotonic() + _LIMIT
        while not self.messages.get(attempt):
            key, message = self.output.get(timeout=max(0.01, deadline - monotonic()))
            self.messages.setdefault(key, []).append(message)
        return self.messages[attempt].pop(0)

    def _expect(self, attempt, event):
        self.assertEqual(self._take(attempt), event)

    def _queued(self, attempt):
        deadline = monotonic() + _LIMIT
        while monotonic() < deadline:
            if attempt in self.control.pending:
                return
            sleep(0.02)
        self.fail(f"Missing queued attempt {attempt}")

    def test_interactive_first_at_checkpoint_and_background_resumes_once(self):
        _, background, _ = self._start("import", kind="background", mode="checkpoint")
        self._expect("import", "entered")
        _, foreground, _ = self._start("search")
        self._queued("search")
        self.assertEqual(self.control.active, 1)
        self.assertNotIn("import", self.control.pending)
        background.set()
        self._expect("import", "checkpoint")
        self._expect("search", "entered")
        self.assertIn("import", self.control.pending)
        self.assertEqual(self.control.active, 1)
        foreground.set()
        self._expect("search", "completed")
        self._expect("import", "resumed")
        self._expect("import", "completed")
        search, imported = self._take("search"), self._take("import")
        self.assertEqual((search.kind, imported.kind), ("interactive", "background"))
        self.assertGreater(search.queue_seconds, 0)
        self.assertGreater(imported.queue_seconds, 0)
        self.assertEqual(self.control.active, 0)
        self.assertEqual(self.control.pending, ())
        with self.assertRaises(ValueError), self.control.slot(
            "import", kind="background", allowed=lambda: True, timeout=0
        ):
            self.fail("Completed attempt ID was reused")

    def test_queued_revocation_capacity_adjustment_and_active_cancellation(self):
        self.control.set_capacity(0)
        _, cancelled, _ = self._start("cancelled")
        _, _, revoked = self._start("revoked", mode="admission")
        self._queued("cancelled")
        self._queued("revoked")
        revoked.clear()
        self.assertTrue(self.control.cancel("cancelled"))
        self._expect("cancelled", "cancelled")
        self.assertEqual(self._take("cancelled").outcome, "cancelled")
        self.assertEqual(self.control.active, 0)
        self.control.set_capacity(2)
        self._expect("revoked", "denied")
        self.assertEqual(self._take("revoked").outcome, "denied")
        _, first, _ = self._start("first")
        _, second, _ = self._start("second")
        self._expect("first", "entered")
        self._expect("second", "entered")
        self.assertEqual(self.control.active, 2)
        self.control.set_capacity(1)
        self.assertTrue(self.control.cancel("first"))
        self.assertEqual(self.control.active, 2)
        _, third, _ = self._start("third")
        self._queued("third")
        first.set()
        self._expect("first", "cancelled")
        self.assertEqual(self.control.active, 1)
        self.assertIn("third", self.control.pending)
        second.set()
        self._expect("second", "completed")
        self._expect("third", "entered")
        third.set()
        self._expect("third", "completed")
        self.assertEqual(self.control.active, 0)

    def test_crash_requires_fencing_before_capacity_can_be_granted_again(self):
        process, _, _ = self._start("stopped", kind="background")
        self._expect("stopped", "entered")
        process.kill()
        process.join(5)
        self.assertFalse(process.is_alive())
        self.assertEqual(self.control.active, 1)
        with self.assertRaises(TimeoutError), self.control.slot(
            "expired", kind="interactive", allowed=lambda: True, timeout=0.15
        ):
            self.fail("Uncertain capacity was granted")
        with self.assertRaises(PermissionError):
            self.control.reconcile_stopped("stopped", confirm_stopped=lambda: False)
        self.assertTrue(self.control.reconcile_stopped(
            "stopped", confirm_stopped=lambda: not process.is_alive(),
        ))
        with self.control.slot("fresh", kind="interactive", allowed=lambda: True, timeout=0):
            self.assertEqual(self.control.active, 1)
        self.assertEqual(self.control.active, 0)
        self.assertEqual(self.control.pending, ())

    def test_denied_live_route_cannot_continue_after_yield(self):
        _, background, permitted = self._start("import", kind="background", mode="checkpoint")
        self._expect("import", "entered")
        _, foreground, _ = self._start("search")
        self._queued("search")
        background.set()
        self._expect("import", "checkpoint")
        self._expect("search", "entered")
        permitted.clear()
        foreground.set()
        self._expect("import", "denied")
        self.assertEqual(self._take("import").outcome, "denied")
        self.assertEqual(self.control.active, 0)
        self.assertEqual(self.control.pending, ())
