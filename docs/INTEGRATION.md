# Integrate CRAFT Shared

Use [the line break example](../README.md#try-a-phrase-across-two-lines) to check the simplest case before installing optional tools. This library supplies no model weights.

## Local checks

Activate a fresh Python 3.10+ environment. From the repository root, run the following commands. Installing dependencies may require network access. The tests use local fixtures and require no database or model download.

```sh
python -m pip install .
python -m pip check
python -B -m unittest discover -s tests
```

The test run should end with `OK`. When installing both repositories, follow the [application setup](https://github.com/gecompat/CRAFT/blob/main/docs/PILOT.md) to use the matching local checkout.

## Integration boundary

- `craft_shared.documents.extract_pdf` takes PDF bytes and a caller-owned OCR cache. Native text takes precedence. Raster-only pages use Tesseract 5 with German language data. Keep caches isolated by trust domain and invalidate them when the OCR engine or language files change. The pilot treats one page as the evidence unit and the first line of the document as optional scan context.
- `craft_shared.embeddings.Embedder` uses CPU inference from a supplied local directory. It expects the ONNX export and tokenizer of multilingual-e5-small. The caller verifies the artifact hashes. Inputs are limited to 512 tokens. The short pilot fixtures fit within that limit. Split longer evidence before use. Profile B is a coordinate permutation for compatibility testing, not a second model family.
- `policy` resolves individual configured steps within all applicable restrictions. The credential adapter is an in-memory test fixture. It is not a secrets manager.
- `governor.Governor` queues local work with cooperative cancellation and admission checks. Use a single shared instance within a process. A separate authority must enforce capacity across processes.

The [companion application](https://github.com/gecompat/CRAFT) contains the SQL coordination adapter, client probes and the end-to-end synthetic exercise. Use matching reviewed revisions and verify both dependency sets before integration.

## TCP endpoint plans

Use `craft_shared.network.validate(config)` for a static check. It returns a fresh dictionary with normalized IP addresses and URL, preserving omitted fields. The caller must reject duplicate JSON keys before building the dictionary. No DNS lookup or connection is needed.

- Set `schema` to the integer `1`. The `services` list must contain exactly one service named `portal`. Declare other TCP listeners only when needed. The optional `modules` list can contain `knowledge` and `archive` once each. Neither creates a listener.
- Each service needs a unique `name`, a literal IP address in `bind` and an integer `port` from 1 to 65535. Service and network names start with a lowercase ASCII letter and use up to 63 lowercase letters, digits, underscores or hyphens in total. Unknown fields, nulls, wildcard addresses, scoped addresses and IPv4-mapped IPv6 addresses are rejected.
- An omitted `network` means `host`. Use loopback on the host. A portal behind a configured proxy may also bind to a private IPv4 or unique local IPv6 address. Supply `external_url` and `trusted_proxy` together. The former is an HTTPS URL with an ASCII host, optional port and optional base path of unreserved characters. Relative segments, escapes, credentials, query strings and fragments are rejected. The default HTTPS port and trailing slash are removed. The proxy must be a single direct IP peer. For a host portal, match the address family and loopback scope and use a distinct peer outside loopback. The application must verify the actual peer before trusting forwarded headers.
- Any other network name denotes a separate private namespace. Its services can use loopback, private IPv4 or unique local IPv6 addresses. A service may declare `publish` with its own `bind` and `port` on host loopback only. Publications compete with all other host bindings. The same internal endpoint can be reused across separate namespaces. The caller must ensure these namespaces really are separate and verify each internal binding in its target namespace.

Call `preflight(config)` to validate and briefly bind all host endpoints together. Success returns `None`. No socket stays open. A `NetworkError` gives a safe diagnostic and may suggest another port. The suggestion is unreserved and requires an explicit choice and a fresh check. Preflight cannot identify the owner of an existing socket, reserve an endpoint or prove that a later start will succeed.

For startup, call `configure_socket(sock)` on a fresh TCP socket before binding. This selects exclusive address use on Windows, address reuse on Linux and IPv6-only mode for IPv6 sockets. Handle both bind and listen failures without silently changing ports. Revalidate restored settings before use.

On Windows and Linux, run the network tests with local loopback available. They check validation, collisions and cleanup. The additional Linux wildcard and dual-stack test requires a disposable, isolated network namespace with IPv6 loopback and no external network interfaces. Only there, set `CRAFT_TEST_ISOLATED_NETWORK=1` for the test process. Report skipped checks separately.
