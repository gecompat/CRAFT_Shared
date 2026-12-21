"""Static plans, simulated failures and short-lived loopback bindings only."""

import errno
import os
import re
import socket
import sys
import unittest
from copy import deepcopy
from unittest.mock import patch

from craft_shared.network import NetworkError, configure_socket, preflight, validate


def _service(name="portal", bind="127.0.0.1", port=1, **options):
    return dict(name=name, bind=bind, port=port, **options)


def _plan(*services, **options):
    return dict(schema=1, services=list(services), **options)


class PlanTests(unittest.TestCase):
    def test_optional_modules_need_no_endpoints_or_defaults(self):
        for options in ({}, {"modules": []}, {"modules": ["knowledge", "archive"]}):
            plan = _plan(_service(), **options)
            self.assertEqual(validate(plan), plan)

    def test_copy_and_normalization(self):
        plan = _plan(_service(network="host"),
                     _service("index", "fd00:0::a", network="inside",
                              publish={"bind": "0:0:0::1", "port": 1}),
                     modules=["archive"], trusted_proxy="127.0.0.1",
                     external_url="HTTPS://[2001:DB8::A]:65535/Lab/")
        original = deepcopy(plan)
        result = validate(plan)
        self.assertEqual(result["external_url"], "https://[2001:db8::a]:65535/Lab")
        self.assertEqual(result["services"][1]["bind"], "fd00::a")
        self.assertEqual(result["services"][1]["publish"]["bind"], "::1")
        self.assertEqual(validate(result), result)
        result["modules"].append("knowledge")
        result["services"][1]["publish"].clear()
        result["services"][0].clear()
        self.assertEqual(plan, original)

    def test_exact_schema(self):
        for bad in (None, [], {}, {"schema": 1}, {"schema": True, "services": [_service()]},
                    {"schema": 1.0, "services": [_service()]}, {"schema": 1, "services": {}},
                    _plan(), _plan(None), _plan({}), _plan(_service(), extra=True),
                    _plan(_service(), modules=None), _plan(_service(), modules="knowledge"),
                    _plan(_service(), modules=[{}]), _plan(_service(), modules=["other"]),
                    _plan(_service(), modules=["knowledge", "knowledge"]),
                    _plan(_service("other")), _plan(_service(), _service(port=2)),
                    _plan(_service(network=None)), _plan(_service(network="Host")),
                    _plan(_service(public=True)), _plan(_service(publish={})),
                    _plan(_service(network="private", publish=None)),
                    _plan(_service(network="private", publish={"port": 1})),
                    _plan(_service(network="private", publish=_service()))):
            self.assertRaises(NetworkError, validate, bad)

    def test_firm_port_bounds_apply_to_both_endpoints(self):
        for port in (None, "", "1", True, False, 1.0, 0, -1, 65536, [], {}):
            self.assertRaises(NetworkError, validate, _plan(_service(port=port)))
            endpoint = {"bind": "::1", "port": port}
            self.assertRaises(NetworkError, validate, _plan(_service(network="a", publish=endpoint)))
        for port in (1, 65535):
            self.assertEqual(validate(_plan(_service(port=port)))["services"][0]["port"], port)

    def test_reject_unsafe_addresses(self):
        for address in ("", None, 1, "*", "localhost", "::", "0.0.0.0", "224.0.0.1",
                        "::ffff:127.0.0.1", "::1%zone", "fe80::a", "127.1", "192.0.2.1",
                        "10.1.1.1", "fd01::1"):
            self.assertRaises(NetworkError, validate, _plan(_service(bind=address)))
        self.assertRaises(NetworkError, validate, _plan(_service(), _service("index", "10.1.1.1")))
        self.assertRaises(NetworkError, validate, _plan(_service(
            network="inside", publish={"bind": "10.1.1.1", "port": 1})))

    def test_private_contexts_and_host_publications(self):
        worker = _service("worker", "10.0.0.2", network="one")
        other = _service("index", "10.0.0.2", network="two")
        self.assertTrue(validate(_plan(_service(), worker, other)))
        self.assertRaises(NetworkError, validate, _plan(_service(), worker, dict(other, network="one")))
        worker["publish"] = {"bind": "127.0.0.1", "port": 1}
        self.assertRaises(NetworkError, validate, _plan(worker, _service(), other))
        other["publish"] = worker["publish"].copy()
        self.assertRaises(NetworkError, validate, _plan(_service(port=2), worker, other))
        self.assertRaises(NetworkError, validate, _plan(_service(bind="::1"),
                                                        _service("index", "0:0::1")))

    def test_native_tls_and_lan_http(self):
        tls = {"certfile": "demo.cert", "keyfile": "demo.key"}
        plan = _plan(_service(bind="fd00::1", port=443), tls=tls,
                     external_url="HTTPS://[fd00:0::1]:443/")
        result = validate(plan)
        self.assertEqual(result["external_url"], "https://[fd00::1]")
        self.assertEqual(validate(result), result)
        result["tls"].clear()
        self.assertEqual(len(tls), 2)
        for bind, host in (("::1", "localhost"), ("127.0.0.1", "127.0.0.1"),
                           ("fd00::1", "[fd00::1]"), ("10.0.0.1", "portal.example")):
            plan = _plan(_service(bind=bind, port=80), lan_http_acknowledged=True,
                         external_url=f"HTTP://{host}:80/")
            with patch("craft_shared.network.socket.getaddrinfo") as resolve:
                self.assertEqual(validate(plan)["external_url"], f"http://{host}")
                resolve.assert_not_called()

    def test_direct_publication_matches_host_endpoint(self):
        internal = _service(bind="10.0.0.1", network="inside", port=8000)
        publication = dict(internal, publish={"bind": "10.0.0.2", "port": 9000})
        for scheme, options in (("https", {"tls": {"certfile": "a", "keyfile": "b"}}),
                                ("http", {"lan_http_acknowledged": True})):
            for service, host in ((internal, "10.0.0.1:8000"), (publication, "10.0.0.2:9000")):
                plan = _plan(service, external_url=f"{scheme}://{host}", **options)
                self.assertEqual(validate(plan), plan)
            for host in ("10.0.0.2:8000", "10.0.0.1:9000", "localhost:9000",
                         "10.0.0.2:9000/path", "10.0.0.2", "192.0.2.1:9000"):
                self.assertRaises(NetworkError, validate, dict(plan, external_url=f"{scheme}://{host}"))
            for bind in ("192.0.2.1", "0.0.0.0", "2001:db8::1"):
                bad = dict(internal, publish={"bind": bind, "port": 9000})
                for item in (bad, _service(bind=bind, port=9000)):
                    self.assertRaises(NetworkError, validate, _plan(
                        item, external_url=f"{scheme}://portal.example:9000", **options))

    def test_direct_modes_are_explicit_and_exclusive(self):
        tls = {"certfile": "marker", "keyfile": "demo.key"}
        http = _plan(_service(port=80), external_url="http://localhost", lan_http_acknowledged=True)
        secure = _plan(_service(port=443), external_url="https://localhost", tls=tls)
        for plan in (http, secure):
            self.assertRaises(NetworkError, validate, dict(plan, trusted_proxy="127.0.0.1"))
            self.assertRaises(NetworkError, validate, dict(plan, tls=tls, lan_http_acknowledged=True))
            self.assertRaises(NetworkError, validate, {k: v for k, v in plan.items() if k != "external_url"})
        for value in (False, None, 1, "true", []):
            self.assertRaises(NetworkError, validate, dict(http, lan_http_acknowledged=value))
        for bad in (None, {}, {"certfile": "marker"}, dict(tls, password="marker"),
                    dict(tls, keyfile=False), dict(tls, keyfile=" "), dict(tls, certfile="marker\0")):
            with self.assertRaises(NetworkError) as error:
                validate(dict(secure, tls=bad))
            self.assertNotIn("marker", str(error.exception))
        self.assertRaises(NetworkError, validate, dict(http, external_url="https://localhost:80"))
        self.assertRaises(NetworkError, validate, dict(secure, external_url="http://localhost:443"))

    def test_direct_proxy_pair(self):
        for bind, peer in (("::1", "::1"), ("10.0.0.1", "10.0.0.2"), ("fd00::1", "fd00::2")):
            plan = _plan(_service(bind=bind), trusted_proxy=peer,
                         external_url="https://Demo.example:443/")
            self.assertEqual(validate(plan)["external_url"], "https://demo.example")
            self.assertEqual(validate(plan)["services"][0]["port"], 1)
        plan = _plan(_service(bind="10.0.0.1"))
        self.assertRaises(NetworkError, validate, dict(plan, trusted_proxy="10.0.0.2"))
        plan["external_url"] = "https://demo.example"
        self.assertRaises(NetworkError, validate, plan)
        for peer in (None, [], "proxy", "10.0.0.2/32", "10.0.0.2,10.0.0.3", "0.0.0.0",
                     "::", "224.0.0.1", "10.0.0.1", "127.0.0.1", "fd00::2"):
            self.assertRaises(NetworkError, validate, dict(plan, trusted_proxy=peer))

    def test_untrusted_url_and_name_are_never_echoed(self):
        for url in (None, 42, "http://marker.example", "https://marker@example.org",
                    "https://marker.example?x", "https://marker.example#", "https://marker:0",
                    "https://marker:65536", "https://marker:", "https://[::]", "https://127.1",
                    "https://marker/a/../b", "https://marker/.", "https://marker//x",
                    "https://marker/%2f", "https://marker\\x", "https://marker\n",
                    "https://-marker.example", "https://marker..example"):
            with self.assertRaises(NetworkError) as error:
                validate(_plan(_service(), trusted_proxy="127.0.0.1", external_url=url))
            self.assertNotIn("marker", str(error.exception))
        for name in ("marker\n", "marker", "marker/path"):
            with self.assertRaises(NetworkError) as error:
                validate(_plan(_service(), _service(name)))
            self.assertNotIn("marker", str(error.exception))


class PreflightTests(unittest.TestCase):
    def _conflict(self, family, address):
        with socket.socket(family) as owner:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                configure_socket(owner)
            owner.bind((address, 0))
            port = owner.getsockname()[1]
            plan = _plan(_service(bind=address, port=port))
            with self.assertRaises(NetworkError) as error:
                preflight(plan)
            self.assertIn(f"port {port}", str(error.exception))
            self.assertNotIn(address, str(error.exception))
            self.assertEqual(owner.getsockname()[1], port)
            suggestion = re.search(r"Consider port (\d+)", str(error.exception))
            self.assertIsNotNone(suggestion)
            alternative = int(suggestion.group(1))
            self.assertNotEqual(alternative, port)
            self.assertEqual(plan["services"][0]["port"], port)
            with socket.socket(family) as check:
                check.bind((address, alternative))
        self.assertIsNone(preflight(plan))
        # A later owner can still take the endpoint. Never fall back to another port.
        with socket.socket(family) as later:
            later.bind((address, port))
            self.assertRaises(NetworkError, preflight, plan)

    def test_ipv4_collision_and_release(self):
        self._conflict(socket.AF_INET, "127.0.0.1")

    @unittest.skipUnless(socket.has_ipv6, "IPv6 unavailable")
    def test_ipv6_collision_and_release(self):
        self._conflict(socket.AF_INET6, "::1")

    @unittest.skipUnless(sys.platform == "linux" and os.getenv("CRAFT_TEST_ISOLATED_NETWORK") == "1",
                         "requires explicit opt-in inside an isolated Linux network namespace")
    def test_isolated_wildcard_collisions(self):
        for family, wildcard, address in ((socket.AF_INET, "0.0.0.0", "127.0.0.1"),
                                          (socket.AF_INET6, "::", "::1"),
                                          (socket.AF_INET6, "::", "127.0.0.1")):
            with self.subTest(wildcard=wildcard, address=address), socket.socket(family) as owner:
                if family == socket.AF_INET6:
                    owner.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, int(address == "::1"))
                owner.bind((wildcard, 0))
                port = owner.getsockname()[1]
                with self.assertRaisesRegex(NetworkError, "port in use"):
                    preflight(_plan(_service(bind=address, port=port)))
                self.assertEqual(owner.getsockname()[1], port)

    def test_partial_failure_closes_earlier_bindings(self):
        with socket.socket() as owner, socket.socket() as probe:
            owner.bind(("127.0.0.1", 0))
            probe.bind(("127.0.0.1", 0))
            free = probe.getsockname()
            probe.close()
            service = _service("worker", "10.0.0.2", network="inside", publish={
                "bind": "127.0.0.1", "port": owner.getsockname()[1]})
            plan = _plan(_service(port=free[1]), service)
            self.assertRaises(NetworkError, preflight, plan)
            with socket.socket() as again:
                again.bind(free)
        self.assertIsNone(preflight(plan))

    def test_skip_private_namespaces_and_reject_before_binding(self):
        with patch("craft_shared.network.socket.socket") as new:
            preflight(_plan(_service(network="inside", bind="10.0.0.2")))
            self.assertRaises(NetworkError, preflight, _plan(_service(), _service("worker")))
            new.assert_not_called()

    def test_simulated_dual_stack_conflict_and_os_failures(self):
        for address, code in (("127.0.0.1", errno.EADDRINUSE), ("::1", errno.EADDRINUSE),
                              ("::1", errno.EACCES), ("127.0.0.1", errno.EADDRNOTAVAIL)):
            with patch("craft_shared.network.socket.socket") as new:
                probe = new.return_value
                probe.__enter__.return_value = probe
                probe.bind.side_effect = OSError(code, "marker")
                with self.assertRaises(NetworkError) as error:
                    preflight(_plan(_service(bind=address)))
                self.assertNotIn("marker", str(error.exception))
                count = 2 if code in (errno.EADDRINUSE, errno.EACCES) else 1
                self.assertEqual(probe.bind.call_count, count)
                self.assertEqual(probe.__exit__.call_count, count)
                if count == 2:
                    probe.bind.assert_called_with((address, 0))

    def test_denial_keeps_permission_advice_and_suggests_only(self):
        plan = _plan(_service())
        with patch("craft_shared.network.socket.socket") as new:
            probe = new.return_value
            probe.__enter__.return_value = probe
            probe.bind.side_effect = [PermissionError(errno.EACCES, "marker"), None]
            probe.getsockname.return_value = ("127.0.0.1", 2)
            with self.assertRaises(NetworkError) as error:
                preflight(plan)
            probe.bind.assert_called_with(("127.0.0.1", 0))
            self.assertEqual(probe.__exit__.call_count, 2)
        self.assertIn("Check permissions", str(error.exception))
        self.assertIn("Consider port 2 ", str(error.exception))
        self.assertNotIn("marker", str(error.exception))
        self.assertEqual(plan, _plan(_service()))

    @unittest.skipUnless(socket.has_ipv6, "IPv6 unavailable")
    def test_ipv6_policy_keeps_families_separate(self):
        with socket.socket(socket.AF_INET6) as probe:
            configure_socket(probe)
            self.assertTrue(probe.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY))
            option = getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR)
            self.assertTrue(probe.getsockopt(socket.SOL_SOCKET, option))
