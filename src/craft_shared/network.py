"""Validate TCP endpoint plans without resolving names or changing the host."""

import errno
import ipaddress
import re
import socket
from contextlib import ExitStack


class NetworkError(ValueError):
    """Safe diagnostic. Never include untrusted names, URLs or socket messages."""


_PRIVATE = tuple(ipaddress.ip_network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,62}")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_URL = re.compile(
    r"(https?)://(\[[0-9a-f:]+\]|[a-z0-9.-]{1,253})(?::([1-9][0-9]{0,4}))?"
    r"((?:/[a-z0-9._~-]+)*/?)", re.ASCII | re.IGNORECASE,
)


def _fields(value, required, optional=(), label="configuration"):
    if (type(value) is not dict or not value.keys() >= set(required)
            or value.keys() - set(required) - set(optional)):
        raise NetworkError(f"{label}: invalid fields. Supply only the required and optional fields.")


def _name(value):
    return type(value) is str and _NAME.fullmatch(value)


def _ip(value, label):
    message = f"{label}: invalid address. Choose a specific unicast IP."
    if type(value) is not str or "%" in value:
        raise NetworkError(message)
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        raise NetworkError(message) from None
    if ip.version == 6 and (ip.ipv4_mapped is not None or ip.is_site_local):
        raise NetworkError(message)
    if ip.is_loopback:
        return ip
    if ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved:
        raise NetworkError(message)
    if ip.version == 4 and ip.packed[0] == 0:
        raise NetworkError(message)
    return ip


def _external(value, scheme="https", endpoint=None):
    match = _URL.fullmatch(value) if type(value) is str else None
    if not match or match[1].lower() != scheme:
        raise NetworkError(f"portal: invalid URL. Use an {scheme.upper()} URL for this mode.")
    _, host, port, path = match.groups()
    address = None
    host = host.lower()
    if host.startswith("["):
        address = _ip(host[1:-1], "portal")
        host = f"[{address}]"
    elif re.fullmatch(r"[0-9]+|0x[0-9a-f]+", host.rsplit(".", 1)[-1]):
        address = _ip(host, "portal")
        host = str(address)
    elif not all(_LABEL.fullmatch(part) for part in host.split(".")):
        raise NetworkError("portal: invalid host. Use a DNS name or unicast IP.")
    if port and int(port) > 65535:
        raise NetworkError("portal: invalid external port. Choose a port from 1 to 65535.")
    if any(part in (".", "..") for part in path.split("/")):
        raise NetworkError("portal: unsafe path. Remove relative path segments.")
    default = "443" if scheme == "https" else "80"
    if endpoint is not None:
        bind = ipaddress.ip_address(endpoint["bind"])
        if int(port or default) != endpoint["port"] or path.strip("/"):
            raise NetworkError("portal: use the direct endpoint port without a base path.")
        if address is not None:
            valid = address == bind
        elif host == "localhost":
            valid = bind.is_loopback
        else:
            valid = scheme == "https" or not bind.is_loopback
        if not valid:
            raise NetworkError("portal: incompatible host. Use the direct endpoint address.")
    suffix = f":{port}" if port and port != default else ""
    return f"{scheme}://{host}{suffix}{path.rstrip('/')}"


def _label(index, service):
    return "portal" if service["name"] == "portal" else f"service #{index}"


def _endpoint(data, label, network, occupied, allow_private):
    port = data["port"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise NetworkError(f"{label}: invalid port. Choose an integer from 1 to 65535.")
    ip = _ip(data["bind"], label)
    detail = f"{label} IPv{ip.version} port {port}"
    if not ip.is_loopback and not (allow_private and any(ip in net for net in _PRIVATE)):
        raise NetworkError(f"{detail}: unsafe binding. Choose a loopback address.")
    key = network, ip, port
    if key in occupied:
        raise NetworkError(f"{detail}: duplicate endpoint. Choose another port.")
    occupied.add(key)
    return ip


def validate(config: dict) -> dict:
    """Return a fresh normalized plan with exactly the supplied schema keys."""
    _fields(config, ("schema", "services"),
            ("external_url", "trusted_proxy", "modules", "tls", "lan_http_acknowledged"))
    if type(config["schema"]) is not int or config["schema"] != 1:
        raise NetworkError("configuration: unsupported schema. Use version 1.")
    if type(config["services"]) is not list:
        raise NetworkError("configuration: invalid services. Supply a list with one portal.")
    result = {"schema": 1, "services": []}
    if "modules" in config:
        modules = config["modules"]
        if (type(modules) is not list
                or any(type(m) is not str or m not in ("knowledge", "archive") for m in modules)
                or len(set(modules)) != len(modules)):
            raise NetworkError("configuration: invalid modules. List supported modules once each.")
        result["modules"] = list(modules)

    proxy = None
    modes = config.keys() & {"trusted_proxy", "tls", "lan_http_acknowledged"}
    if len(modes) != int("external_url" in config):
        raise NetworkError("portal: supply the URL and exactly one access mode together.")
    direct = "tls" in modes or "lan_http_acknowledged" in modes
    if "tls" in modes:
        tls = config["tls"]
        _fields(tls, ("certfile", "keyfile"), label="portal TLS")
        if any(type(path) is not str or not path.strip() or not path.isprintable()
               for path in tls.values()):
            raise NetworkError("portal: supply certificate and key file paths.")
        result["tls"] = dict(tls)
    elif "lan_http_acknowledged" in modes:
        if config["lan_http_acknowledged"] is not True:
            raise NetworkError("portal: explicit acknowledgement is required for LAN HTTP.")
        result["lan_http_acknowledged"] = True
    elif "trusted_proxy" in modes:
        result["external_url"] = _external(config["external_url"])
        proxy = _ip(config["trusted_proxy"], "portal")
        result["trusted_proxy"] = str(proxy)

    names, occupied = set(), set()
    for index, item in enumerate(config["services"], 1):
        _fields(item, ("name", "bind", "port"), ("network", "publish"), f"service #{index}")
        network = item.get("network", "host")
        if not _name(item["name"]) or not _name(network) or item["name"] in names:
            raise NetworkError(f"service #{index}: invalid identifiers. Use unique service names "
                               "and valid network names.")
        names.add(item["name"])
        label = _label(index, item)
        portal = item["name"] == "portal"
        isolated = network != "host"
        ip = _endpoint(item, label, network, occupied, isolated or (portal and bool(modes)))
        if portal and proxy is not None and not isolated:
            if (proxy.version != ip.version or proxy.is_loopback != ip.is_loopback
                    or (proxy == ip and not ip.is_loopback)):
                raise NetworkError("portal: incompatible proxy. Choose a reachable direct peer "
                                   "in the same address family and scope.")
        service = dict(item, bind=str(ip))
        if "publish" in item:
            if not isolated:
                raise NetworkError(f"{label}: host service. Remove the publication.")
            publish = item["publish"]
            _fields(publish, ("bind", "port"), label=label)
            address = _endpoint(publish, label, "host", occupied, portal and direct)
            service["publish"] = dict(publish, bind=str(address))
        if portal and direct:
            scheme = "https" if "tls" in modes else "http"
            result["external_url"] = _external(config["external_url"], scheme,
                                               service.get("publish", service))
        result["services"].append(service)
    if "portal" not in names:
        raise NetworkError("configuration: missing portal. Define one portal service.")
    return result


def configure_socket(sock: socket.socket) -> None:
    """Apply the same binding policy to a fresh TCP socket before bind()."""
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if sock.family == socket.AF_INET6:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)


def _host_endpoints(plan):
    for index, service in enumerate(plan["services"], 1):
        endpoint = service if service.get("network", "host") == "host" else service.get("publish")
        if endpoint is not None:
            yield _label(index, service), ipaddress.ip_address(endpoint["bind"]), endpoint["port"]


def _alternative(family, ip, endpoints):
    """Return a suggestion only. The caller must explicitly choose and recheck it."""
    try:
        with socket.socket(family, socket.SOCK_STREAM) as candidate:
            configure_socket(candidate)
            candidate.bind((str(ip), 0))
            port = candidate.getsockname()[1]
            if all((peer, number) != (ip, port) for _, peer, number in endpoints):
                return f" Consider port {port} and recheck availability."
    except OSError:
        pass
    return " Choose another port."


def preflight(config: dict) -> None:
    """Probe host bindings together. Private namespaces need checks at their own startup."""
    endpoints = list(_host_endpoints(validate(config)))
    with ExitStack() as stack:
        for label, ip, port in endpoints:
            family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
            detail = f"{label} IPv{ip.version} port {port}"
            try:
                probe = stack.enter_context(socket.socket(family, socket.SOCK_STREAM))
                configure_socket(probe)
                probe.bind((str(ip), port))
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE:
                    reason = "port in use." + _alternative(family, ip, endpoints)
                elif exc.errno in (errno.EACCES, getattr(errno, "WSAEACCES", errno.EACCES)):
                    # Windows also reports access denied for an exclusive socket collision.
                    reason = ("binding denied. Check permissions and exclusive bindings."
                              + _alternative(family, ip, endpoints))
                else:
                    reason = "binding unavailable. Check the local address and IP support."
                raise NetworkError(f"{detail}: {reason}") from None
