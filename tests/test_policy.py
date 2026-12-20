"""Synthetic policy tests. No network access or real credentials."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from craft_shared.policy import CredentialStore, Limits, Policy, Route, Selection, Step


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.primary = Route("one", "model-a")
        self.other = Route("two", "model-b")
        self.relay = Route("one", "model-a", "gateway")
        self.policy = Policy({
            "draft": Step(self.primary, 100, fallback=self.other),
            "check": Step(self.other, 30),
            "relay": Step(self.relay, 50),
        })

    def test_intersection_and_step_choices(self):
        first = Limits({self.primary, self.other}, 90)
        second = Limits({self.primary, self.other}, 60)
        self.assertEqual(self.policy.resolve("draft", first, second), Selection(self.primary, 60))
        self.assertEqual(self.policy.resolve("check", second, first), Selection(self.other, 30))
        deny = Limits(set(), 50)
        with self.assertRaises(PermissionError):
            self.policy.resolve("check", first, deny)
        with self.assertRaises(PermissionError):
            self.policy.resolve("unknown", first)
        with self.assertRaises(PermissionError):
            self.policy.resolve("draft")

    def test_fallback_is_explicit_and_subject_to_all_limits(self):
        only_other = Limits({self.other}, 50)
        with self.assertRaises(PermissionError):
            self.policy.resolve("draft", only_other)
        self.assertEqual(self.policy.resolve("draft", only_other, fallback=True),
                         Selection(self.other, 50))
        with self.assertRaises(PermissionError):
            self.policy.resolve("draft", only_other, Limits({self.primary}, 50), fallback=True)
        with self.assertRaises(PermissionError):
            self.policy.resolve("check", only_other, fallback=True)
        with self.assertRaises(TypeError):
            self.policy.resolve("draft", only_other, fallback="yes")

    def test_relay_requires_unanimous_trust(self):
        trusted = Limits({self.relay}, 20, {"gateway"})
        untrusted = Limits({self.relay}, 30)
        with self.assertRaises(PermissionError):
            self.policy.resolve("relay", trusted, untrusted)
        self.assertEqual(self.policy.resolve("relay", trusted), Selection(self.relay, 20))

    def test_caller_mutation_cannot_open_a_route(self):
        choices = {self.other}
        boundary = Limits(choices, 50)
        choices.add(self.primary)
        with self.assertRaises(PermissionError):
            self.policy.resolve("draft", boundary)
        with self.assertRaises(ValueError):
            Step(self.primary, 0)
        with self.assertRaises(ValueError):
            Route(" ", "model")


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.permissions = {("worker", "use"), ("owner", "reveal"), ("owner", "rotate")}
        self.calls = []

        def adapter(key, request):
            self.calls.append(request)
            return b"accepted" if key == b"fixture-a" else b"updated"

        self.store = CredentialStore(
            b"fixture-a", allowed=lambda actor, action: (actor, action) in self.permissions,
            adapter=adapter,
        )

    def test_use_is_separate_from_reveal_and_rotate(self):
        self.assertEqual(self.store.use("worker", b"sample"), b"accepted")
        with self.assertRaises(PermissionError):
            self.store.reveal("worker")
        with self.assertRaises(PermissionError):
            self.store.rotate("worker", b"fixture-b", validate=bool)
        with self.assertRaises(PermissionError):
            self.store.use("owner", b"sample")
        self.permissions.clear()
        with self.assertRaises(PermissionError):
            self.store.use("worker", b"blocked")
        self.assertEqual(self.calls, [b"sample"])
        self.assertNotIn("fixture", repr(self.store))

    def test_revocation_during_work_affects_next_request(self):
        permitted = Event()
        permitted.set()

        def run(key, request):
            permitted.clear()
            return b"private result"

        store = CredentialStore(b"fixture", allowed=lambda *_: permitted.is_set(), adapter=run)
        self.assertEqual(store.use("worker", b"sample"), b"private result")
        with self.assertRaises(PermissionError):
            store.use("worker", b"sample")

    def test_interruption_and_rejection_keep_previous_version(self):
        def interrupt(candidate):
            raise InterruptedError()

        for check, error in ((interrupt, InterruptedError), (lambda _: False, ValueError)):
            with self.assertRaises(error):
                self.store.rotate("owner", b"fixture-b", validate=check)
            self.assertEqual(self.store.version, 1)
            self.assertEqual(self.store.reveal("owner"), b"fixture-a")
            self.assertEqual(self.store.use("worker", b"sample"), b"accepted")

    def test_rotation_retains_admission_only_for_the_current_operation(self):
        def revoke(candidate):
            self.permissions.remove(("owner", "rotate"))
            return True

        self.assertEqual(self.store.rotate("owner", b"fixture-b", validate=revoke), 2)
        with self.assertRaises(PermissionError):
            self.store.rotate("owner", b"fixture-c", validate=bool)
        self.assertEqual(self.store.reveal("owner"), b"fixture-b")

    def test_old_validation_cannot_overwrite_newer_rotation(self):
        started = Event()
        release = Event()

        def slow_check(candidate):
            started.set()
            return release.wait(5)

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.store.rotate, "owner", b"fixture-b", validate=slow_check)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.store.use("worker", b"sample"), b"accepted")
                self.assertEqual(self.store.rotate("owner", b"fixture-c", validate=bool), 2)
            finally:
                release.set()
            with self.assertRaises(RuntimeError):
                future.result(3)
        self.assertEqual(self.store.reveal("owner"), b"fixture-c")
        self.assertEqual(self.store.use("worker", b"sample"), b"updated")
