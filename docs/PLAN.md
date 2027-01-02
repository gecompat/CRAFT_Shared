# CRAFT Shared development plan

## Current state

- The library provides document extraction, page-aware text processing and policy-constrained model selection. The [README example](../README.md#try-a-phrase-across-two-lines) demonstrates phrase matching across lines and its behavior at an omitted block. The [integration guide](INTEGRATION.md) describes the library contract and local checks.
- The [XLSX literal projector](INTEGRATION.md#project-visible-spreadsheet-literals) retains original coordinates and rebuilds a workbook from visible literal values in a bounded subset. Authorization, rendering and application integration remain consumer responsibilities.
- The [static XLSX print projector](INTEGRATION.md#prepare-a-static-spreadsheet-print-view) preserves stored numeric results for supported dependency-free formulas and labels missing results. Consumers bind print pages to a separate projection profile and retain the original workbook for authorized access.
- The [subtitle timeline projector](INTEGRATION.md#project-subtitle-playback-intervals) preserves track offsets against the shared playback origin. Consumers own tool execution, source bindings, segment grants and evidence delivery.
- Consumers can [adjust local capacity](INTEGRATION.md#adjust-local-worker-capacity), yield background work at completed chunks and use [SQL-backed coordination](INTEGRATION.md#coordinate-a-shared-model-pool-through-sql-server) when workers share a model pool. Consumers retain responsibility for request admission, document permissions and effects across retries.
- The [native worker probes](INTEGRATION.md#enforce-limits-on-local-worker-processes) cover a Job Object on Windows and delegated cgroup v2 on Linux. These limit a local process tree. Each consumer qualifies its own runtime and operating environment.
- Consumers can [adapt and share physical capacity](INTEGRATION.md#adapt-and-share-physical-capacity) within an owning supervisor or opt into one SQL authority across supervisors. The contract covers service aliases, directional permission, temporary offer pauses, adaptive load and one designated SQL capacity controller. Hardware and application integration need separate verification.

## Planned support for capability discovery

CRAFT Shared could provide reusable interfaces and validation for versioned capability, provider and runtime instance records. A capability describes the task and its contract. A provider identifies an implementation or adapter, and an instance describes its operating form and availability. Possible library functions include lookup and ranking over caller-supplied entries, protocol message validation, cost accounting and reusable compatibility checks for adapters. Open interfaces and an SDK are under consideration.

The CRAFT base application owns integration policy, discovery scope, provider selection, authorization and execution decisions. Callers filter the candidate set before ranking, apply cost, latency and delegation limits, and authorize data transfer and actions in each direction. The responsible module retains control of its records, access decisions and approval of context for a particular audience. A registry match or a valid message confers no rights.

For shared execution and resource planning, reuse the existing [coordination contracts](INTEGRATION.md#integration-boundary) for admission, cancellation, capacity and release where suitable. Shared can supply compatible contracts and verification helpers within those boundaries. Operators and consuming applications retain ownership of policy, service lifecycles and coordination authority. Each physical pool uses its designated authority, including when several supervisors share capacity.

## Planned verification

| Area | Work to verify | Dependencies |
| --- | --- | --- |
| Document processing and model policy | Check page and OCR boundaries, evidence references, embedding profile compatibility and denial of unapproved model routes on both targets. | Synthetic PDFs, compatible OCR and local model runtimes, and a matching revision of each affected consumer. |
| Scheduling and cancellation | Record native budget, cancellation and cleanup results per platform. For shared admission, verify that background work yields and resumes once, and that stopping a worker does not make capacity available while its external operation still runs. | Supported OS resource controls, disposable SQL coordination and isolated synthetic workers. |
| Consumer compatibility | Run the [CRAFT](https://github.com/gecompat/CRAFT) synthetic application exercise with reviewed dependency revisions. Verify that request scope, delivery checks and capacity release are preserved across the integration. | A reviewed application and library revision pair, plus the synthetic pilot's prerequisites. |

Windows and Linux are required targets. Preserve portable library interfaces for future macOS use by applications at each stage, from browser and native desktop access to local installation and server operation with background services. The [contributor instructions](../AGENTS.md#platform-requirements) define how to review these constraints. macOS implementation and verification are pending.

Use issues for actionable changes and pull requests for test results. This plan records intended work and pending evidence. Implementation, deployment and acceptance require their own decisions and evidence.
