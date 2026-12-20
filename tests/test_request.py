"""Exercise request lifetimes with synthetic admission and delivery boundaries."""

from concurrent.futures import CancelledError
from copy import copy, deepcopy
import pickle
import unittest
from unittest.mock import Mock, patch

from craft_shared.governor import Governor
from craft_shared.policy import Limits, Policy, Route, Step
from craft_shared.request import RequestScope, admission


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.pool = Governor()

    def slot(self, key, allowed):
        return self.pool.slot(key, kind="interactive", allowed=allowed, timeout=1)

    def test_one_admission_per_attempt(self):
        decision = Mock(side_effect=[True, False, True])
        allowed = admission(decision)
        with self.slot("first", allowed) as lease:
            lease.check()
            lease.check()
        self.assertEqual(decision.call_count, 1)
        self.assertRaises(PermissionError, lease.check)
        with self.assertRaises(PermissionError), self.slot("second", allowed):
            self.fail()
        with self.slot("third", allowed) as lease:
            lease.check()
        self.assertEqual(decision.call_count, 3)

    def test_existing_unmarked_technical_checks_remain_live(self):
        route = Mock(side_effect=[True, False])
        with self.assertRaises(PermissionError), self.slot("technical", route) as lease:
            lease.check()
        self.assertEqual(route.call_count, 2)
        self.assertEqual(self.pool.active, 0)

    def test_decisions_and_live_guards_are_not_interchangeable(self):
        with RequestScope() as request:
            self.assertRaises(TypeError, admission, request.guard(lambda: True))
            self.assertRaises(TypeError, request.guard, admission(lambda: True))
            self.assertRaises(TypeError, admission, None)
            self.assertRaises(TypeError, request.guard, False)

    def test_reuse_only_inside_the_same_active_request(self):
        with RequestScope() as request:
            route = Mock(return_value=True)
            bound = request.guard(route)
            for key in ("first", "resume"):
                with self.slot(key, bound) as lease:
                    lease.check()
            self.assertEqual(route.call_count, 4)
        self.assertRaises(PermissionError, bound)
        with self.assertRaises(PermissionError), self.slot("lost", bound):
            self.fail()
        self.assertEqual(self.pool.active, 0)
        self.assertEqual(self.pool.pending, ())
        self.assertEqual(route.call_count, 4)

    def test_scope_is_local_and_single_use(self):
        with RequestScope() as request:
            for operation in (copy, deepcopy, pickle.dumps):
                self.assertRaises(TypeError, operation, request)
            with self.assertRaises(PermissionError), request:
                self.fail()
            with patch("craft_shared.request.os.getpid", return_value=-1):
                self.assertRaises(PermissionError, request.check)
        self.assertRaises(PermissionError, request.check)
        with self.assertRaises(PermissionError), request:
            self.fail()

    def test_error_closes_scope(self):
        with self.assertRaises(RuntimeError), RequestScope() as request:
            raise RuntimeError("interrupted")
        self.assertRaises(PermissionError, request.check)

    def test_delivery_route_remains_live_without_new_user_checks(self):
        route = Route("local", "model")
        fallback = Route("remote", "other")
        policy = Policy({"query": Step(route, 100, fallback)})
        approved = Limits({route}, 30)
        current = [Limits({route, fallback}, 60)]

        def check_delivery():
            selection = policy.resolve("query", approved, current[0])
            return selection.route == route and selection.max_tokens <= 30

        with RequestScope() as request:
            with self.assertRaises(PermissionError):
                with self.slot("internal", request.guard(check_delivery)) as lease:
                    current[0] = Limits({fallback}, 30)
                    lease.check()
            self.assertRaises(PermissionError, policy.resolve, "query", approved,
                              current[0], fallback=True)
        self.assertEqual(self.pool.summary()["outcomes"], {"denied": 1})

    def test_unavailable_delivery_never_permits_work(self):
        with RequestScope() as request:
            for i, decision in enumerate((None, 1, False)):
                check = request.guard(lambda: decision)
                with self.assertRaises(PermissionError), self.slot(str(i), check):
                    self.fail()

    def test_cancel_during_route_check_or_at_exit(self):
        with RequestScope() as request:
            def cancel():
                request.cancel()
                return True

            with self.assertRaises(CancelledError), self.slot("admission", request.guard(cancel)):
                self.fail()
        with RequestScope() as request:
            with self.assertRaises(CancelledError), self.slot("exit", request.guard(lambda: True)):
                request.cancel()
        self.assertEqual(self.pool.summary()["outcomes"], {"cancelled": 2})

    def test_governor_cancellation_ends_all_steps_in_the_scope(self):
        with RequestScope() as request:
            bound = request.guard(lambda: True)
            with self.assertRaises(CancelledError), self.slot("first", bound) as lease:
                self.assertTrue(self.pool.cancel("first"))
                lease.check()
            self.assertRaises(CancelledError, bound)
            self.assertRaises(CancelledError, request.check)
        self.assertEqual(self.pool.active, 0)
