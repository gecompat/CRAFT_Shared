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
- `governor.Governor` queues local work with cooperative cancellation and admission checks. Use a single shared instance within a process. `distributed.DistributedGovernor` combines queues across processes through one SQL Server authority.
- `resources.ResourceHost` routes services through the physical pools owned by one supervisor and checks the caller's independent sharing decisions for each direction.
- `workers.WorkerGroup` applies a native CPU and memory budget to a module's approved local worker commands.

The [companion application](https://github.com/gecompat/CRAFT) contains the SQL coordination adapter, client probes and the end-to-end synthetic exercise. Use matching reviewed revisions and verify both dependency sets before integration.

## Project subtitle playback intervals

`craft_shared.media.subtitle_timeline(media, packets)` consumes the format and stream metadata plus the packet list from a caller-owned ffprobe run. It returns exact rational millisecond intervals with the original stream index, in packet order. The format start time is the shared playback origin for every track. Stream-specific offsets therefore remain visible. Packets from other registered tracks are ignored. Subtitle tracks with an unusable time base are reported in `unavailable_streams`. `omitted_packets` counts unidentifiable packets and selected subtitle packets with invalid or negative playback timing. The function raises `SubtitleTimelineError` when the container origin or the identity of the streams cannot be established. Use its category and opaque reference in the caller's approved diagnostics.

The function reads no files and starts no subprocesses. Supply metadata and packets from the same authorized source revision and apply the caller's input and execution limits before probing. Bind any resulting evidence to that revision and check current source and segment grants before delivering it or reopening it. These intervals describe subtitle packets. They do not establish the spoken words or certify subtitle content.

## Project visible spreadsheet literals

`craft_shared.xlsx.project_visible_literals(source)` accepts already authorized, immutable XLSX bytes. It returns a `LiteralProjection` with `workbook` and `cells`. Each `LiteralCell` has the original `sheet_name`, numeric `sheet_id` and A1 `address`. An empty result has `workbook is None` and no coordinates. Keep the original identity and revision in the caller's request context, and recheck authorization at delivery and on reopening. Handle `XlsxProjectionError` using its safe message and reference. The caller can record that same reference with the component, operation and category in its authorized diagnostics.

The supported subset is Transitional XLSX with workbook and worksheet parts in their standard locations. The projector preserves visible inline text, referenced shared strings with plain text or unformatted text runs, numbers and booleans. It rebuilds the workbook from those values at their original coordinates. It omits hidden or unclear sheets, rows and column spans, and discards formulas, formula caches and unsupported cell types such as errors and explicit dates. If a stylesheet is present, only a recognized neutral default style is eligible. Rows, columns, cells and text runs with other styles are omitted. An unsupported default style yields an empty projection. A formula with a range, applied filtering, merged cells or conditional formatting in a visible sheet causes rejection because its result or visibility can span multiple cells. The output omits source styles, comments and print settings.

The reader rejects external relationships, macros, unsupported package parts and ambiguous sheet, row or column structures. It limits the input archive and result to 8 MiB each, expanded parts to 24 MiB overall and 8 MiB per part, and accepts at most 128 members, 64 worksheets and 100,000 inspected cells. The projector uses the standard library and keeps its input and result in memory. Its output uses fixed package metadata and uncompressed ZIP members for stable bytes from the same input. Rendering and the lifetime of the projected bytes remain caller responsibilities. Run the synthetic cases with `python -B -m unittest discover -s tests -p test_xlsx.py`.

## Prepare a static spreadsheet print view

`craft_shared.xlsx.project_formula_print(source, missing_label="Formula value missing")` accepts the same authorized XLSX bytes and uses the same visibility and structural limits. `FormulaPrintProjection.workbook` contains the new print workbook. `literals` contains its original literal cell coordinates. Each entry in `formulas` contains the original `position` and a `stored` flag. The flag distinguishes a stored numeric result, including zero, from a missing result. Supply a printable, nonblank label of at most 32 characters in the display language. If there are no eligible cells, `workbook` is `None` and both coordinate lists are empty.

The supported formulas have at most 128 characters and use unsigned integer operands with `+`, `-`, `*` or `/`. Their formula elements have no attributes. Stored numeric results are copied exactly as values. Empty or absent results use the supplied text label. Formulas with references, shared formulas, explicit formula attributes, nonnumeric results and ambiguous structures remain subject to the exclusion or rejection rules above. The print workbook contains static cells. A sheet with a missing-value label widens the affected columns and fits the print layout to one page across.

Bind print evidence to the original document ID, revision, print profile and page position. Check authorization again before delivery and after reopening. Give this layout its own profile so existing page anchors continue to use their original projection. Use the existing literal projector for literal search and indexing. Treat the missing-value labels as presentation text. For `XlsxProjectionError`, the operation is `project_formula_print`.

## Adjust local worker capacity

Share one `Governor` across the worker threads that compete for the same resources. Configure the initial capacity and the inclusive bounds when creating the governor. By default, the minimum is one and the maximum is the initial capacity. To allow admission to pause, explicitly set the minimum to zero.

```python
from craft_shared.governor import Governor

governor = Governor(2, min_capacity=0, max_capacity=4)
governor.set_capacity(0)  # Pause new slot grants while active leases finish.
governor.set_capacity(2)  # Wake queued workers.
assert governor.capacity == 2
```

Call `set_capacity` from trusted application code after applying the operator's policy. Values outside the configured bounds raise `ValueError` and leave the current limit in effect. After a decrease, `active` may temporarily exceed `capacity`. The governor makes no new grants until active leases fall below the limit. Increasing the limit wakes queued workers and applies the usual FIFO and bounded interactive priority. Queued work keeps its original timeout and cancellation and admission checks. Callers must choose a timeout appropriate for each kind of work. An attempt that has timed out requires an explicit new attempt with a fresh ID.

## Yield a local background slot

Opt in with `lease.checkpoint()` between complete chunks of background work. At each checkpoint the worker must be able to stop using the shared resource and wait safely. Finish any in-flight call and release locks or transactions needed by other workers before calling it.

```python
with governor.slot(attempt_id, kind="background", allowed=scope.guard(live_route)) as lease:
    for chunk in chunks:
        lease.checkpoint()
        process(chunk)
```

The local governor yields a slot when releasing it allows a queued interactive grant under the existing priority rules. The paused attempt joins the end of the background queue and resumes in the same worker, on the same lease, once capacity is available. The next chunk runs once. The checkpoint otherwise checks the lease and returns immediately. Capacity at zero pauses queued grants, including resumption. A reduction that leaves more active workers than capacity still allows those workers to finish.

The slot timeout bounds the initial wait. Once paused at a checkpoint, work waits for capacity, cancellation, or the end of its request scope. The caller can cancel work that should no longer wait. The live guard runs again before work resumes. The attempt has one history row, with the resumption wait counted in `queue_seconds` and excluded from `run_seconds`.

Cooperative yielding applies to the process-local `Governor` itself. On interactive leases and on local governor subclasses, including CRAFT's legacy `SqlGovernor`, the checkpoint only checks the lease.

## Coordinate a shared model pool through SQL Server

Use the [pool schema](resource_pool.sql) in one authorized SQL Server database. The operator provisions one row per physical pool with the capacity bounds and an empty queue. The following example permits pausing admission and increasing capacity to two.

```sql
INSERT INTO dbo.craft_resource_pool (pool_id, state)
VALUES ('model', N'{"attempts":{},"burst":0,"capacity":1,"max":2,"min":0,"next":0,"version":1}');
```

```python
from craft_shared.distributed import DistributedGovernor, SqlPool

governor = DistributedGovernor(SqlPool(connect_authority, "model", verify=verify_authority))
with governor.slot(attempt_id, kind="background", allowed=scope.guard(live_route)) as lease:
    for chunk in chunks:
        lease.checkpoint()
        process(chunk)
```

Provide a factory returning fresh transactional `pymssql` connections with finite login and query timeouts. The optional verification callback receives the cursor and checks the authority identity. Each state transition uses a transaction-owned application lock scoped to the selected pool in that database. All participants must use the same authority and pool ID for that physical capacity. Limit direct table changes to approved provisioning and maintenance, and grant routine workers only the permissions their coordination calls need. Keep attempt IDs opaque, ASCII and globally unique within a pool. They are reserved in an indexed table, while only live claims are stored in the scheduling state. Use a planned maintenance window to rotate an obsolete pool after draining or fencing all its workers and retiring its ID. Reusing the ID resets the duplicate-attempt guard.

A background checkpoint yields to waiting eligible searches when they need capacity. A background grant is eligible after at most three priority grants while it is waiting. The same worker resumes with the same lease and its current route guard is checked before work continues. Keep checkpoints outside in-flight work, transactions and locks other workers need. The application owns the durability of chunk effects and idempotence of any separate retries. A live guard can also deny delivery after an external route policy change. The admission decision for an already admitted request remains pinned according to the request contract below.

`cancel(attempt_id)` updates the shared authority. Queued work observes the cancellation on its next poll. Running work observes it at `lease.check()`, `lease.checkpoint()` or when it exits. A running claim remains occupied until the worker has ended physical use. `set_capacity()` changes the shared admission limit. A decrease stops grants until capacity is available and lets background workers yield excess claims at a checkpoint. Stale waiting claims expire after 30 seconds without a heartbeat. There is no expiry for running claims. After a lost worker or an unconfirmed release, the operator must establish that the specific worker and the external operation it started can no longer use capacity. Only then call `reconcile_stopped(attempt_id, confirm_stopped=...)` from trusted code. The scheduler does not restart abandoned work.

The local cross-process test uses an isolated SQLite fixture and starts independent worker processes. For a SQL Server check, run the same suite with `CRAFT_TEST_SQL_POOL=1` after applying the schema to a disposable database. Supply `CRAFT_TEST_SQL_SERVER`, `CRAFT_TEST_SQL_DATABASE`, `CRAFT_TEST_SQL_USER` and `CRAFT_TEST_SQL_PASSWORD` through the test environment.

```sh
python -B -m unittest discover -s tests -p test_distributed.py
```

For the two-host check, use a unique synthetic pool ID and the same SQL test database on both hosts. Run setup and background on the first host. When the background reports it has acquired capacity, run foreground on the second host. The foreground must observe a paused import and the import must resume after the foreground exits. Each worker reports queue and running times by class. After both exit, run cleanup against the same authority. Each command also accepts `--factory module:factory` for a test connection factory provided outside the repository.

```sh
python -B tests/resource_pool_hosts.py setup test_example
python -B tests/resource_pool_hosts.py background test_example
python -B tests/resource_pool_hosts.py foreground test_example
python -B tests/resource_pool_hosts.py cleanup test_example
```

## Adapt and share physical capacity

Map every service that uses a physical resource to the same pool. For an exclusive device, configure one slot even when several services can use it. A broker can choose a destination. The authority that owns the physical pool admits and releases the actual lease. The default `ResourcePool` uses memory within one supervisor. Use a shared authority when separate supervisors compete for the same resource.

```python
from craft_shared.resources import ResourceHost, ResourcePool

device = ResourcePool(1)
serving = ResourceHost({"device": device}, {"search": "device", "embed": "device"})
client = ResourceHost({}, {})
serving.configure_sharing(offer=True, receive=False)
client.configure_sharing(offer=False, receive=True)

with serving.slot("embed", "example", kind="interactive", source=client,
                  allowed=lambda: True):
    print(device.governor.active)  # 1
print(device.governor.active)      # 0
```

The application authenticates the source authority, authorizes the operation and evaluates any delegated pause duration before calling Shared. A remote request needs the source's receive permission and the destination's offer permission. Both default to disabled. A temporary `pause_offers()` affects the destination's offers. Local work and that host's ability to receive remain available subject to their own limits. After the pause, the current permission applies. Check the lease at safe boundaries. Shared checks the route at admission, at lease checks, and before returning normally from the slot. The original request admission decision follows its usual lifetime.

Feed each pool with the caller's current estimate of foreign load in slot equivalents. `update_load()` subtracts foreign load and the configured reserve from the physical capacity, with a floor of zero. It immediately lowers the admission limit. A running background attempt can then give up capacity at its next completed chunk and resume under the same lease when capacity returns. The caller owns chunk effects. Existing indivisible work holds its lease until a safe transition or release.

The optional native callback receives the adjusted slot limit. It must return only after applying the corresponding control to owned resources, and report unavailability with `WorkerLimitsUnavailable` or `OSError`. Internal admission stays in force in either case. The returned decision reports whether the native control applied, and the next update tries it again. Keep workloads that require a native limit disabled while that control is unavailable. Use [native worker groups](#enforce-limits-on-local-worker-processes) for applicable process-tree limits. A one-slot pool coordinates admitted use of a device and requires callers to hold the lease for the full execution. Hardware access controls, broker transport and device identity verification belong to the caller.

Run the resource tests through `python -B -m unittest discover -s tests -p test_resources.py` from the environment used for the local checks. The native worker probe accepts `-k native_resource_budget` to verify native startup, simulated loss of the optional control, internal admission and recovery on the current platform.

### Use SQL admission for an adaptive pool

Opt in with `ResourcePool(..., distributed=governor)`. Provision the pool through the [existing SQL schema](resource_pool.sql). In the row's version 1 JSON, set `min` to zero, `max` to the configured slots less the reserve, and `capacity_controller` to the designated controller ID.

```sql
INSERT INTO dbo.craft_resource_pool (pool_id, state)
VALUES ('adaptive_model', N'{"attempts":{},"burst":0,"capacity":1,"capacity_controller":"controller-1","max":2,"min":0,"next":0,"version":1}');
```

```python
from craft_shared.distributed import DistributedGovernor, SqlPool
from craft_shared.resources import ResourcePool

authority = SqlPool(connect_authority, "adaptive_model", verify=verify_authority)
worker_pool = ResourcePool(2, distributed=DistributedGovernor(authority))

# In the designated controller process, use the same authority and pool ID.
controller = DistributedGovernor(authority, capacity_controller="controller-1")
controller_pool = ResourcePool(2, distributed=controller)
controller_pool.update_load(foreign_slots=1)
```

Give the controller assignment to one active controller through trusted caller configuration. Both `update_load()` and `set_capacity()` check the assignment at the SQL write. The ID is a readable coordination value and supplies no authentication. The caller authenticates participants and restricts direct database writes. Keep older capacity writers out of controlled pools. Existing rows without the assignment keep their previous direct `set_capacity()` behavior. The adaptive interface requires an assignment.

For distributed offers, supply `ResourceHost.slot(..., source=source, live_route=check_route)`. That callback must read a current sharing decision visible to all supervisors and fail closed when it is unavailable. Shared checks it while waiting, at admission, at worker checkpoints and before normal exit. The caller continues to own request admission and delivery. A SQL failure propagates through the adaptive interface. Running claims stay occupied until release is confirmed or an operator fences the worker and any external work. Apply any required native process limits separately in each worker.

Use the Shared governor shown above. Application adapters that override `slot()` must support the live route callback and preserve their existing resource guards when they adopt this interface.

The [distributed tests](../tests/test_distributed.py) cover the adaptive path with independent processes. The default SQLite fixture exercises scheduling and fault handling. Enable the SQL Server test mode above to verify the SQL authority as well.

## Enforce limits on local worker processes

Keep one open `WorkerGroup` per module that shares a budget. Share the governor across modules that compete for the same execution capacity. Start every associated worker through that group's `run()` method with a granted lease. A lease permits one live worker command at a time. Different leases can run concurrently in the same group under its aggregate limits. The caller owns module identity, routing, command approval and any policy for child execution.

```python
import sys

from craft_shared.governor import Governor
from craft_shared.workers import WorkerGroup, WorkerLimits

governor = Governor()
# Set linux_root to the dedicated cgroup directory supplied by the caller on Linux.
linux_root = None  # Windows uses a Job Object.
with WorkerGroup(WorkerLimits(cpu_millicores=500, memory_bytes=128 * 1024**2),
                 linux_root=linux_root) as module:
    with governor.slot("example", kind="interactive", allowed=lambda: True) as lease:
        status = module.run(lease, [sys.executable, "-IBS", "-c", "assert 2 + 2 == 4"])
        if status:
            raise RuntimeError(f"Local worker exited with status {status}")
    print(module.usage)
```

The command starts only after the native limits are configured and the lease is checked. The supervisor checks the lease during execution and stops the owned process tree on cancellation, live denial or timeout. When the main worker exits, the supervisor also stops its remaining descendants before returning. Check exit status before publishing a result. Call `lease.checkpoint()` between completed background chunks to let interactive work use the slot. Apply and record chunk effects in the caller. Close the group after its calls have returned.

- **Windows:** Nested Job Objects apply a hard CPU cycle cap and an aggregate memory commit limit. Windows expresses CPU rate as a share of the logical processors, rounded down to the supported precision. `usage` reports cumulative process CPU time and the OS peak job memory counter. The peak counter can include an allocation attempt that the OS rejected. Use the allocation result and process commit measurements to interpret that case.
- **Linux:** Supply a dedicated, writable cgroup v2 subtree with CPU and memory enabled in its `cgroup.subtree_control` and delegation that permits moving the supervisor's children into it. The library creates its own cgroups, sets `cpu.max` and `memory.max`, disables swap in the module cgroup and uses `cgroup.kill` to stop process trees. `usage` reports cumulative CPU time and, where supported, peak charged memory. The owner of the delegated subtree must clean up its workers if the supervisor itself is lost.

Failure to configure or attach the worker raises `WorkerLimitsUnavailable`. Keep the affected operation disabled until the required controls work. These budgets apply to trusted CPU workers and their descendants. Filesystem, network, GPU memory, external services and code running under other supervisors require their own controls. Keep workloads that require those controls disabled until the caller can enforce them.

Run the bounded, synthetic native probe on Windows with a fresh run ID. Its local nearest-neighbor classifier uses synthetic examples and requires no model download or server access.

```powershell
python -B tests/worker_limits_probe.py example01
```

On Linux with a systemd user manager, run it in a temporary delegated scope without administrator rights. The probe verifies it is the only process in that scope before enabling controllers. After the probe, the scope's load state should be `not-found`.

```sh
run=example02
systemd-run --user --scope --quiet --collect --unit="craft-workers-${run}.scope" \
  -p Delegate=yes python3 -B tests/worker_limits_probe.py "$run"
systemctl --user show --property=LoadState --value "craft-workers-${run}.scope"
```

## One authorization decision per request

The application establishes identity, session, purpose, action, destination and the exact allowed revisions from one consistent data-store decision when work starts. Keep those inputs fixed through internal pauses and delivery. Later grants, expiry and revocation apply to the next independent request. A new search, retrieval of a previous result, retry after failure or restart needs fresh admission. A session, cache entry or queue position cannot stand in for admission.

For **new work waiting for capacity**, import `admission` from `craft_shared.request` and pass `allowed=admission(decide)` to `Governor.slot`. The governor calls `decide` once when a slot becomes available. The caller must obtain and retain the approved inputs then. A successful admission requires exactly `True`. Further `lease.check()` calls check cancellation and lease lifetime without calling the authority again. An ordinary unmarked callback remains a live technical check.

For **an internal step of already admitted work**, create one `craft_shared.request.RequestScope` after the application has fixed the inputs. Share that object only with trusted steps of this request. Use it as a context manager or close it in `finally`, after the last output. The scope carries no data permissions and cannot be copied, serialized or resumed in another process.

Pass `allowed=scope.guard(live_route)` directly to each internal slot. The returned guard checks that the request remains active and that the delivery route is still permitted. Keep the approved provider, model, purpose and token limits as upper bounds. Use `Policy.resolve` with both the original and the current processing limits before transmission. Changes must never widen the approved route or silently enable a fallback. Call `lease.check()` at interruptible boundaries and before sending data. Outside a slot, call `scope.check()` before returning results.

Calling `scope.cancel()` or cancelling a bound attempt invalidates the whole request and wakes queued internal steps. An active worker releases capacity when it exits. A queue timeout does not grant capacity. Close an abandoned request even if it never resumed. Each operation of the synthetic credential adapter also checks admission once. Rotation still requires successful validation and an unchanged credential version.

On Windows and Linux, verify that queued new work sees changed permissions and an admitted request retains its original decision. Check that route denial stops delivery, cancellation releases capacity and a completed scope or lease cannot be reused. Run the tests in `test_request.py`, `test_governor.py` and `test_policy.py` with the local checks above.

## TCP endpoint plans

Use `craft_shared.network.validate(config)` for a static check. It returns a fresh dictionary with normalized IP addresses and URL, preserving omitted fields. The caller must reject duplicate JSON keys before building the dictionary. No DNS lookup or connection is needed.

- Set `schema` to the integer `1`. The `services` list must contain exactly one service named `portal`. Declare other TCP listeners only when needed. The optional `modules` list can contain `knowledge` and `archive` once each. Neither creates a listener.
- Each service needs a unique `name`, a literal IP address in `bind` and an integer `port` from 1 to 65535. Service and network names start with a lowercase ASCII letter and use up to 63 lowercase letters, digits, underscores or hyphens in total. Unknown fields, nulls, wildcard addresses, scoped addresses and IPv4-mapped IPv6 addresses are rejected.
- An omitted `network` means `host`. Host services default to loopback. A portal with an explicit access mode may also bind to a private IPv4 address (RFC 1918) or unique local IPv6 address.
- Any other network name denotes a separate private namespace. Its services can use loopback, private IPv4 or unique local IPv6 addresses. A service may declare `publish` with its own `bind` and `port` on host loopback. Only a direct portal using native TLS or acknowledged LAN HTTP can also publish on private IPv4 or unique local IPv6. Publications compete with all other host bindings. The same internal endpoint can be reused across separate namespaces. The caller must ensure these namespaces really are separate and verify each internal binding in its target namespace.

Omit all access settings for the default plan. Otherwise provide a top-level `external_url` and exactly one of these top-level settings.

- For an HTTPS reverse proxy, set `trusted_proxy` to a single direct IP peer. For a host portal, match the address family and loopback scope and use a distinct peer outside loopback. The application must verify the actual peer before trusting forwarded headers. The HTTPS URL may include a base path of unreserved characters.
- For native HTTPS, set `tls` to an object containing exactly `certfile` and `keyfile`. Both must be nonblank printable path strings. Validation copies the paths without opening files. The application must load the certificate and key, enforce TLS and ignore forwarded headers.
- For unencrypted HTTP, set `lan_http_acknowledged` to the boolean `true`. Use this only on loopback or a trusted private LAN. The application must ignore forwarded headers. Operators must verify DNS and routing and prevent Internet access through firewalls, port forwarding and proxies. Static validation cannot establish network isolation.

Use an ASCII host and an optional port. Relative segments, escapes, credentials, query strings and fragments are rejected. The default scheme port and trailing slash are removed. Direct URLs must use the published endpoint when present, otherwise the service endpoint. Match its port and omit base paths. An IP literal must equal the endpoint address. Use `localhost` only for loopback. Other DNS names are accepted for HTTPS and for LAN HTTP on a private non-loopback address. The caller must verify that the name reaches the intended endpoint.

Call `preflight(config)` to validate and briefly bind all host endpoints together. Success returns `None`. No socket stays open. A `NetworkError` gives a safe diagnostic and may suggest another port. The suggestion is unreserved and requires an explicit choice and a fresh check. Preflight cannot identify the owner of an existing socket, reserve an endpoint or prove that a later start will succeed.

For startup, call `configure_socket(sock)` on a fresh TCP socket before binding. This selects exclusive address use on Windows, address reuse on Linux and IPv6-only mode for IPv6 sockets. Handle both bind and listen failures without silently changing ports. Revalidate restored settings before use.

On Windows and Linux, run the network tests with local loopback available. They check validation, collisions and cleanup. The additional Linux wildcard and dual-stack test requires a disposable, isolated network namespace with IPv6 loopback and no external network interfaces. Only there, set `CRAFT_TEST_ISOLATED_NETWORK=1` for the test process. Report skipped checks separately.
