from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest import TestCase

from craft_shared.request import admission
from craft_shared.resources import CapacityDecision, ResourceHost, ResourcePool
from craft_shared.workers import WorkerLimitsUnavailable


def host(pool, **kwargs):
    return ResourceHost({"device": pool}, {"search": "device", "embed": "device"}, **kwargs)


def queued(pool, attempt):
    deadline = monotonic() + 3
    while attempt not in pool.governor.pending:
        if monotonic() >= deadline:
            raise TimeoutError("Expected queued attempt")
        sleep(0.005)


def slot(target, attempt, *, service="search", kind="interactive", allowed=lambda: True,
         source=None, timeout=0):
    return target.slot(service, attempt, kind=kind, allowed=allowed, source=source, timeout=timeout)


class ResourceTests(TestCase):
    def test_capacity_adjusts_on_both_hosts_and_recovers_native_control(self):
        for slots in (3, 5):
            with self.subTest(slots=slots):
                attempts = []

                def native(capacity):
                    attempts.append(capacity)
                    if len(attempts) == 2:
                        raise WorkerLimitsUnavailable("Synthetic native control outage")

                pool = ResourcePool(slots, reserve=1, apply_optional_native_limit=native)
                target = host(pool)
                self.assertEqual(pool.update_load(0), CapacityDecision(slots - 1, True))
                self.assertEqual(pool.update_load(slots - 2), CapacityDecision(1, False))
                with slot(target, "admitted-in-fallback"):
                    with self.assertRaises(TimeoutError), slot(target, "above-fallback"):
                        self.fail("Internal admission exceeded the adjusted capacity")
                self.assertEqual(pool.update_load(slots), CapacityDecision(0, True))
                with self.assertRaises(TimeoutError), slot(target, "no-headroom"):
                    self.fail("The stability reserve was consumed")
                self.assertEqual(pool.update_load(1), CapacityDecision(slots - 2, True))
                self.assertEqual(attempts, [slots - 1, 1, 0, slots - 2])
                with slot(target, "work-after-native-recovery"):
                    self.assertEqual(pool.governor.active, 1)
                self.assertEqual(pool.governor.active, 0)

    def test_background_yields_capacity_at_checkpoint_and_resumes_once(self):
        pool = ResourcePool(1)
        target = host(pool)
        other = host(ResourcePool(1))
        started, go = Event(), Event()
        effects = []

        def run():
            with slot(target, "import", service="embed", kind="background", timeout=3) as lease:
                effects.append("first")
                started.set()
                if not go.wait(3):
                    raise TimeoutError("Missing import checkpoint signal")
                lease.checkpoint()
                effects.append("second")

        with ThreadPoolExecutor(1) as executor:
            worker = executor.submit(run)
            try:
                self.assertTrue(started.wait(3))
                pool.update_load(1)
                self.assertEqual(pool.governor.active, 1)
                go.set()
                queued(pool, "import")
                self.assertEqual(pool.governor.active, 0)
                self.assertEqual(effects, ["first"])
                with slot(other, "unaffected-other-host"):
                    self.assertEqual(effects, ["first"])
            finally:
                go.set()
                pool.update_load(0)
            worker.result(3)
        self.assertEqual(effects, ["first", "second"])
        self.assertEqual((pool.governor.active, pool.governor.pending), (0, ()))

    def test_two_services_contend_for_one_physical_device(self):
        pool = ResourcePool(1)
        target, source = host(pool), host(ResourcePool(1))
        target.configure_sharing(offer=True, receive=False)
        source.configure_sharing(offer=False, receive=True)
        with slot(target, "using-device", service="embed", source=source):
            self.assertEqual(pool.governor.active, 1)
            with self.assertRaises(TimeoutError), slot(target, "competing-service"):
                self.fail("The physical device was assigned twice")
        with slot(target, "use-after-release"):
            self.assertEqual(pool.governor.active, 1)
        self.assertEqual(pool.governor.active, 0)

    def test_admin_can_revoke_each_direction_independently_on_either_host(self):
        left, right = host(ResourcePool(1)), host(ResourcePool(1))
        with self.assertRaises(PermissionError), slot(right, "closed", source=left):
            self.fail("Sharing was enabled by default")
        for configured, other in ((left, right), (right, left)):
            for offer, receive in ((False, True), (True, False)):
                with self.subTest(offer=offer, receive=receive):
                    configured.configure_sharing(offer=offer, receive=receive)
                    other.configure_sharing(offer=True, receive=True)
                    source, target = (other, configured) if offer else (configured, other)
                    with slot(target, "allowed-" + str(id(configured)) + str(offer),
                              source=source):
                        pass
                    with self.assertRaises(PermissionError), slot(source, "denied", source=target):
                        self.fail("The revoked direction remained available")
        left.configure_sharing(offer=False, receive=False)
        right.configure_sharing(offer=False, receive=False)
        with slot(left, "local-a"), slot(right, "local-b"):
            pass

    def test_offer_pause_blocks_queued_and_new_work_and_observes_current_policy(self):
        now = [0]
        pool = ResourcePool(1)
        target, source = host(pool, clock=lambda: now[0]), host(ResourcePool(1))
        target.configure_sharing(offer=True, receive=True)
        source.configure_sharing(offer=True, receive=True)
        executions = []

        def remote():
            with slot(target, "queued-remote", source=source, timeout=3):
                executions.append("remote")

        with ThreadPoolExecutor(1) as executor:
            with slot(target, "already-local"):
                waiting = executor.submit(remote)
                queued(pool, "queued-remote")
                target.pause_offers(6)
                with self.assertRaises(PermissionError), slot(target, "new-remote", source=source):
                    self.fail("Started remote work during a pause")
            with self.assertRaises(PermissionError):
                waiting.result(3)
        with slot(target, "local-in-pause"):
            pass
        with slot(source, "other-direction-in-pause", source=target):
            pass
        target.configure_sharing(offer=False, receive=True)
        now[0] = 6
        with self.assertRaises(PermissionError), slot(target, "expired-revoked", source=source):
            self.fail("Pause expiry restored stale admin settings")
        target.configure_sharing(offer=True, receive=True)
        target.pause_offers(1)
        now[0] = 7
        with slot(target, "expired-allowed", source=source):
            pass
        self.assertEqual(executions, [])
        self.assertEqual((pool.governor.active, pool.governor.pending), (0, ()))

    def test_live_route_denial_does_not_repeat_request_admission(self):
        pool = ResourcePool(1)
        target, source = host(pool), host(ResourcePool(1))
        target.configure_sharing(offer=True, receive=False)
        source.configure_sharing(offer=False, receive=True)
        decisions = []

        def decide():
            decisions.append("admitted")
            return True

        with self.assertRaises(PermissionError):
            with slot(target, "offered-import", source=source, kind="background",
                      allowed=admission(decide)) as lease:
                lease.check()
                target.pause_offers(10)
                self.assertEqual(pool.governor.active, 1)
                lease.checkpoint()
        self.assertEqual(decisions, ["admitted"])
        self.assertEqual(pool.governor.history[-1].outcome, "denied")
        self.assertEqual(pool.governor.active, 0)

    def test_route_is_checked_before_clean_exit(self):
        pool = ResourcePool(1)
        target, source = host(pool), host(ResourcePool(1))
        target.configure_sharing(offer=True, receive=False)
        source.configure_sharing(offer=False, receive=True)
        with self.assertRaises(PermissionError), slot(target, "running", source=source):
            source.configure_sharing(offer=False, receive=False)
        self.assertEqual(pool.governor.active, 0)

    def test_route_revoked_during_request_admission_does_not_start(self):
        target, source = host(ResourcePool(1)), host(ResourcePool(1))
        target.configure_sharing(offer=True, receive=False)
        source.configure_sharing(offer=False, receive=True)

        def decide():
            source.configure_sharing(offer=False, receive=False)
            return True

        with self.assertRaises(PermissionError), slot(
            target, "revoked-at-admission", source=source, allowed=admission(decide),
        ):
            self.fail("Started after the current route was revoked")
