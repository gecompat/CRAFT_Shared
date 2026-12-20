"""Exercise the actual scheduler using coordinated threads and synthetic IDs."""

import unittest
from concurrent.futures import CancelledError, ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep

from craft_shared.governor import Governor
from craft_shared.request import RequestScope, admission


def allow():
    return True


def slot(governor, key, kind="interactive", allowed=allow, timeout=5):
    return governor.slot(key, kind=kind, allowed=allowed, timeout=timeout)


class SchedulerTests(unittest.TestCase):
    def wait_for_queue(self, governor, key):
        deadline = monotonic() + 3
        while key not in governor.pending:
            if monotonic() >= deadline:
                self.fail("Worker did not queue")
            sleep(0.001)

    def test_two_workers_overlap_third_waits_and_failure_releases(self):
        governor = Governor(2)
        release = Event()
        started = [Event() for _ in range(3)]

        def run(worker):
            with slot(governor, str(worker)):
                started[worker].set()
                if not release.wait(5):
                    raise TimeoutError()
                if worker == 0:
                    raise RuntimeError("Worker failed")

        with ThreadPoolExecutor(3) as pool:
            try:
                first = pool.submit(run, 0)
                second = pool.submit(run, 1)
                self.assertTrue(started[0].wait(3) and started[1].wait(3))
                third = pool.submit(run, 2)
                self.wait_for_queue(governor, "2")
                self.assertEqual(governor.active, 2)
                self.assertFalse(started[2].is_set())
            finally:
                release.set()
            with self.assertRaises(RuntimeError):
                first.result(3)
            second.result(3)
            third.result(3)
        self.assertEqual(governor.active, 0)
        self.assertEqual(governor.pending, ())
        self.assertEqual(governor.summary()["outcomes"], {"completed": 2, "failed": 1})

    def test_interactive_priority_is_bounded_and_fifo(self):
        governor = Governor()
        order = []

        def run(key):
            kind = "background" if key.startswith("b") else "interactive"
            with slot(governor, key, kind):
                order.append(key)

        with ThreadPoolExecutor(7) as pool:
            with slot(governor, "holder"):
                futures = []
                for key in ("b1", "b2", "i1", "i2", "i3", "i4", "i5"):
                    futures.append(pool.submit(run, key))
                    self.wait_for_queue(governor, key)
            for future in futures:
                future.result(5)
        self.assertEqual(order, ["i1", "i2", "i3", "b1", "i4", "i5", "b2"])

    def test_revocation_and_cancel_in_queue_run_no_work(self):
        governor = Governor()
        permitted = Event()
        permitted.set()
        effects = []

        def run(key):
            with slot(governor, key, allowed=admission(permitted.is_set)):
                effects.append(key)

        with ThreadPoolExecutor(2) as pool:
            with slot(governor, "holder"):
                revoked = pool.submit(run, "revoked")
                cancelled = pool.submit(run, "cancelled")
                self.wait_for_queue(governor, "revoked")
                self.wait_for_queue(governor, "cancelled")
                permitted.clear()
                self.assertTrue(governor.cancel("cancelled"))
                with self.assertRaises(CancelledError):
                    cancelled.result(3)
                self.assertFalse(governor.cancel("cancelled"))
                self.assertEqual(governor.pending, ("revoked",))
            with self.assertRaises(PermissionError):
                revoked.result(3)
        self.assertEqual(effects, [])
        self.assertEqual(governor.active, 0)
        for row in governor.history:
            if row.attempt_id != "holder":
                self.assertIsNone(row.run_seconds)

    def test_cancel_does_not_free_running_capacity_early(self):
        governor = Governor()
        started = Event()
        release = Event()

        def run():
            with slot(governor, "active") as lease:
                started.set()
                if not release.wait(5):
                    raise TimeoutError()
                lease.check()
                self.fail("Cancelled worker continued")

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(run)
            try:
                self.assertTrue(started.wait(3))
                self.assertTrue(governor.cancel("active"))
                self.assertEqual(governor.active, 1)
                with self.assertRaises(TimeoutError):
                    with slot(governor, "other", timeout=0):
                        self.fail("Premature release")
            finally:
                release.set()
            with self.assertRaises(CancelledError):
                future.result(3)
        self.assertEqual(governor.active, 0)
        self.assertEqual(governor.summary()["outcomes"], {"cancelled": 1, "timed_out": 1})

    def test_internal_pause_keeps_original_decision_and_new_work_waits_for_admission(self):
        governor = Governor()
        grants = {"first"}
        checks = []

        def admitted(name):
            checks.append(name)
            return name in grants

        def run(key, guard):
            with slot(governor, key, allowed=guard) as lease:
                lease.check()

        self.assertTrue(admitted("first"))
        with RequestScope() as active, ThreadPoolExecutor(3) as pool:
            with slot(governor, "holder"):
                continued = pool.submit(run, "resume", active.guard(allow))
                denied = pool.submit(run, "next", admission(lambda: admitted("first")))
                added = pool.submit(run, "another", admission(lambda: admitted("second")))
                for key in ("resume", "next", "another"):
                    self.wait_for_queue(governor, key)
                self.assertEqual(checks, ["first"])
                grants.clear()
                grants.add("second")
            continued.result(3)
            self.assertRaises(PermissionError, denied.result, 3)
            added.result(3)
        self.assertCountEqual(checks, ["first", "first", "second"])

    def test_cancel_request_wakes_internal_waiter_while_capacity_is_held(self):
        governor = Governor()
        with RequestScope() as request, ThreadPoolExecutor(1) as pool:
            def wait():
                with slot(governor, "paused", allowed=request.guard(allow)):
                    self.fail()

            with slot(governor, "holder"):
                pending = pool.submit(wait)
                self.wait_for_queue(governor, "paused")
                request.cancel()
                self.assertRaises(CancelledError, pending.result, 3)
                self.assertEqual(governor.active, 1)
                self.assertEqual(governor.pending, ())

    def test_guard_failure_releases_and_retry_uses_new_id(self):
        governor = Governor()

        def broken():
            raise RuntimeError("Guard unavailable")

        with self.assertRaises(RuntimeError):
            with slot(governor, "initial", allowed=broken):
                self.fail()
        with self.assertRaises(ValueError):
            with slot(governor, "initial"):
                self.fail()
        with slot(governor, "next", timeout=0) as lease:
            lease.record(retry=True)
        self.assertEqual(governor.active, 0)

    def test_aggregation_distinguishes_zero_from_unknown(self):
        governor = Governor()
        self.assertIsNone(governor.summary()["cache_hit"]["mean"])
        with slot(governor, "unknown"):
            pass
        with slot(governor, "known") as lease:
            lease.record(cache_hit=False, retry=True, model_seconds=2.0)
        with slot(governor, "cached") as lease:
            lease.record(cache_hit=True, retry=False, model_seconds=0.0)
        stats = governor.summary()
        self.assertEqual(stats["attempts"], 3)
        self.assertEqual(stats["model_seconds"], {"observations": 2, "total": 2, "mean": 1})
        self.assertEqual(stats["cache_hit"]["mean"], 0.5)
        self.assertEqual(stats["retry"]["mean"], 0.5)
        self.assertEqual(stats["queue_seconds"]["observations"], 3)
        self.assertEqual(stats["run_seconds"]["observations"], 3)
        self.assertTrue(all(row.run_seconds >= 0 for row in governor.history))

    def test_invalid_inputs(self):
        for capacity in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                Governor(capacity)
        governor = Governor()
        for timeout in (-1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                with slot(governor, "invalid", timeout=timeout):
                    self.fail()
        with slot(governor, "valid") as lease:
            with self.assertRaises(ValueError):
                lease.record(model_seconds=-1)
            with self.assertRaises(ValueError):
                lease.record(cache_hit=1)

    def test_cancel_at_exit_and_revocation_on_next_admission(self):
        governor = Governor()
        with self.assertRaises(CancelledError):
            with slot(governor, "running"):
                self.assertTrue(governor.cancel("running"))
        permit = Event()
        permit.set()
        with slot(governor, "admitted", allowed=admission(permit.is_set)) as lease:
            permit.clear()
            lease.check()
        with self.assertRaises(PermissionError):
            with slot(governor, "revoked", allowed=admission(permit.is_set)):
                self.fail("A new request used revoked access")
        with slot(governor, "replacement", timeout=0):
            self.assertEqual(governor.active, 1)
        self.assertEqual(governor.summary()["outcomes"],
                         {"cancelled": 1, "denied": 1, "completed": 2})
