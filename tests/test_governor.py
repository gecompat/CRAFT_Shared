"""Exercise the actual scheduler using coordinated threads and synthetic IDs."""

import unittest
from concurrent.futures import CancelledError, ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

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

    def test_capacity_changes_respect_configured_bounds(self):
        for bounds in ({"min_capacity": -1}, {"min_capacity": True},
                       {"min_capacity": 2}, {"max_capacity": 0},
                       {"max_capacity": 2.0}):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                Governor(**bounds)

        governor = Governor(2, min_capacity=1, max_capacity=3)
        for value in (0, 4, True, 2.0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                governor.set_capacity(value)
            self.assertEqual(governor.capacity, 2)
        governor.set_capacity(1)
        self.assertEqual(governor.capacity, 1)
        governor.set_capacity(3)
        self.assertEqual(governor.capacity, 3)
        with self.assertRaises(ValueError):
            Governor(2).set_capacity(3)

    def test_reduction_drains_running_leases_before_next_grant(self):
        governor = Governor(2)

        def wait_for_slot():
            with slot(governor, "queued"):
                return governor.active

        with ThreadPoolExecutor(1) as pool:
            with slot(governor, "first") as first:
                with slot(governor, "second") as second:
                    queued = pool.submit(wait_for_slot)
                    self.wait_for_queue(governor, "queued")
                    governor.set_capacity(1)
                    self.assertEqual(governor.active, 2)
                    first.check()
                    second.check()
                self.assertEqual(governor.active, 1)
                self.assertEqual(governor.pending, ("queued",))
                with self.assertRaises(TimeoutError):
                    with slot(governor, "excess", timeout=0):
                        self.fail("The reduced limit allowed another lease")
            self.assertEqual(queued.result(3), 1)
        self.assertEqual(governor.active, 0)
        self.assertEqual(governor.pending, ())

    def test_increase_wakes_waiter_while_existing_lease_is_still_active(self):
        governor = Governor(1, max_capacity=2)

        def wait_for_slot():
            with slot(governor, "queued"):
                return governor.active

        with ThreadPoolExecutor(1) as pool, slot(governor, "existing"):
            queued = pool.submit(wait_for_slot)
            self.wait_for_queue(governor, "queued")
            governor.set_capacity(2)
            self.assertEqual(queued.result(3), 2)

    def test_pause_queues_and_resumes_background_work_under_existing_rules(self):
        governor = Governor(min_capacity=0)
        permitted = Event()
        permitted.set()
        completed = []

        def wait_for_slot(key, kind="background", allowed=allow):
            with slot(governor, key, kind=kind, allowed=allowed):
                completed.append(key)

        governor.set_capacity(0)
        with ThreadPoolExecutor(4) as pool:
            background = pool.submit(wait_for_slot, "background")
            self.wait_for_queue(governor, "background")
            cancelled = pool.submit(wait_for_slot, "cancelled")
            self.wait_for_queue(governor, "cancelled")
            denied = pool.submit(wait_for_slot, "denied", allowed=admission(permitted.is_set))
            self.wait_for_queue(governor, "denied")
            interactive = pool.submit(wait_for_slot, "interactive", "interactive")
            self.wait_for_queue(governor, "interactive")
            self.assertEqual(governor.active, 0)
            self.assertTrue(governor.cancel("cancelled"))
            with self.assertRaises(CancelledError):
                cancelled.result(3)
            permitted.clear()
            governor.set_capacity(1)
            interactive.result(3)
            background.result(3)
            with self.assertRaises(PermissionError):
                denied.result(3)
        self.assertEqual(completed, ["interactive", "background"])
        self.assertEqual(governor.active, 0)
        self.assertEqual(governor.pending, ())

    def test_capacity_increase_never_grants_expired_waiter(self):
        governor = Governor(0, min_capacity=0, max_capacity=1)
        deadline_passed = Event()

        def clock():
            return 15.0 if deadline_passed.is_set() else 10.0

        def wait_for_slot():
            with slot(governor, "expired", timeout=5):
                self.fail("An expired waiter acquired a slot")

        with patch("craft_shared.governor.monotonic", clock), ThreadPoolExecutor(1) as pool:
            queued = pool.submit(wait_for_slot)
            self.wait_for_queue(governor, "expired")
            # Deliver the deadline and capacity change in the same scheduler observation.
            with governor._condition:
                deadline_passed.set()
                governor.set_capacity(1)
            with self.assertRaises(TimeoutError):
                queued.result(3)
        with slot(governor, "immediate", timeout=0):
            self.assertEqual(governor.active, 1)
        self.assertEqual(governor.summary()["outcomes"], {"timed_out": 1, "completed": 1})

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

    def test_checkpoint_resumes_same_attempt_after_bounded_interactive_priority(self):
        governor = Governor()
        ready = Event()
        checkpoint = Event()
        order = []
        decision = []

        def run_background():
            def authorize():
                decision.append("admitted")
                return len(decision) == 1

            with slot(governor, "running", "background", admission(authorize)) as lease:
                order.append("first chunk")
                lease.record(model_seconds=1.0, retry=False)
                ready.set()
                self.assertTrue(checkpoint.wait(3))
                lease.checkpoint()
                order.append("second chunk")

        def run_queued(key, kind):
            with slot(governor, key, kind):
                order.append(key)

        with ThreadPoolExecutor(7) as pool:
            running = pool.submit(run_background)
            queued = []
            try:
                self.assertTrue(ready.wait(3))
                for key in ("older", "i1", "i2", "i3", "i4", "i5"):
                    kind = "background" if key == "older" else "interactive"
                    queued.append(pool.submit(run_queued, key, kind))
                    self.wait_for_queue(governor, key)
            finally:
                checkpoint.set()
            running.result(3)
            for worker in queued:
                worker.result(3)
        self.assertEqual(order, ["first chunk", "i1", "i2", "i3", "older",
                                 "i4", "i5", "second chunk"])
        self.assertEqual(decision, ["admitted"])
        rows = [row for row in governor.history if row.attempt_id == "running"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].model_seconds, rows[0].retry), (1.0, False))
        self.assertEqual(governor.active, 0)
        self.assertEqual(governor.pending, ())

    def test_checkpoint_accounts_for_pause_and_keeps_scope_at_zero_capacity(self):
        governor = Governor(min_capacity=0)
        permitted = Event()
        permitted.set()
        time_now = [0.0]
        effects = []

        def run_interactive():
            with slot(governor, "interactive"):
                time_now[0] = 4.0
                governor.set_capacity(0)
                permitted.clear()

        with (patch("craft_shared.governor.monotonic", lambda: time_now[0]),
              RequestScope() as scope, ThreadPoolExecutor(2) as pool):
            self.assertTrue(permitted.is_set())  # Caller retains these approved inputs.

            def background():
                with slot(governor, "running", "background", scope.guard(allow)) as lease:
                    time_now[0] = 2.0
                    queued = pool.submit(run_interactive)
                    self.wait_for_queue(governor, "interactive")
                    lease.checkpoint()
                    queued.result(3)
                    effects.append("resumed")
                    time_now[0] = 10.0

            future = pool.submit(background)
            deadline = monotonic() + 3
            try:
                while governor.capacity:
                    if monotonic() >= deadline:
                        self.fail("Capacity did not pause")
                    sleep(0.001)
                self.wait_for_queue(governor, "running")
                self.assertEqual(effects, [])
                self.assertEqual(governor.active, 0)
                time_now[0] = 7.0
            finally:
                governor.set_capacity(1)
            future.result(3)
            with self.assertRaises(PermissionError), slot(
                    governor, "next", allowed=admission(permitted.is_set)):
                self.fail("A new request used the original admission")
        self.assertEqual(effects, ["resumed"])
        row = next(row for row in governor.history if row.attempt_id == "running")
        self.assertEqual((row.queue_seconds, row.run_seconds), (5.0, 5.0))
        self.assertEqual(governor.active, 0)
        self.assertEqual(governor.pending, ())

    def test_checkpoint_rechecks_live_guard_and_wakes_on_cancellation(self):
        for action, error in (("route", PermissionError),
                              ("scope", CancelledError),
                              ("attempt", CancelledError),
                              ("closed", PermissionError)):
            with self.subTest(action=action), RequestScope() as scope:
                governor = Governor()
                permitted = Event()
                permitted.set()
                active = Event()
                release = Event()

                def interactive():
                    with slot(governor, "interactive"):
                        active.set()
                        self.assertTrue(release.wait(5))

                def background(pool):
                    with slot(governor, "running", "background", scope.guard(permitted.is_set)) as lease:
                        pool.submit(interactive)
                        self.wait_for_queue(governor, "interactive")
                        lease.checkpoint()
                        self.fail("Invalidated work resumed")

                with ThreadPoolExecutor(2) as pool:
                    future = pool.submit(background, pool)
                    try:
                        self.assertTrue(active.wait(3))
                        self.assertEqual(governor.pending, ("running",))
                        if action == "route":
                            permitted.clear()
                            release.set()
                        elif action == "scope":
                            scope.cancel()
                        elif action == "attempt":
                            self.assertTrue(governor.cancel("running"))
                        else:
                            scope.close()
                        with self.assertRaises(error):
                            future.result(3)
                        self.assertEqual(governor.pending, ())
                        if action != "route":
                            self.assertEqual(governor.active, 1)
                    finally:
                        release.set()
                self.assertEqual(governor.active, 0)
                self.assertEqual(len(governor.history), 2)

    def test_checkpoint_keeps_capacity_when_it_cannot_help_interactive_work(self):
        governor = Governor(2)
        with slot(governor, "running", "background") as lease:
            lease.checkpoint()
            self.assertEqual(governor.active, 1)

        class Adapter(Governor):
            pass

        for governor in (Governor(0, min_capacity=0, max_capacity=1), Adapter()):
            with self.subTest(governor=type(governor), capacity=governor.capacity):
                governor.set_capacity(1)
                with slot(governor, "running", "background") as lease:
                    if type(governor) is Governor:
                        governor.set_capacity(0)
                    with ThreadPoolExecutor(1) as pool:
                        def interactive():
                            with slot(governor, "queued"):
                                pass

                        queued = pool.submit(interactive)
                        self.wait_for_queue(governor, "queued")
                        try:
                            lease.checkpoint()
                            self.assertEqual(governor.pending, ("queued",))
                        finally:
                            governor.set_capacity(1)
                            governor.cancel("queued")
                        with self.assertRaises(CancelledError):
                            queued.result(3)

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
