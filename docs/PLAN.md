# CRAFT Shared development plan

## Current state

- The library provides document extraction, page-aware text processing and policy-constrained model selection. The [README example](../README.md#try-a-phrase-across-two-lines) demonstrates phrase matching across lines and its behavior at an omitted block. The [integration guide](INTEGRATION.md) describes the library contract and local checks.
- Consumers can [adjust local capacity](INTEGRATION.md#adjust-local-worker-capacity), yield background work at completed chunks and use [SQL-backed coordination](INTEGRATION.md#coordinate-a-shared-model-pool-through-sql-server) when workers share a model pool. Consumers retain responsibility for request admission, document permissions and effects across retries.
- The [native worker probes](INTEGRATION.md#enforce-limits-on-local-worker-processes) cover a Job Object on Windows and delegated cgroup v2 on Linux. These limit a local process tree. Each consumer qualifies its own runtime and operating environment.
- Consumers can [adapt and share physical capacity](INTEGRATION.md#adapt-and-share-physical-capacity) within an owning supervisor or opt into one SQL authority across supervisors. The contract covers service aliases, directional permission, temporary offer pauses, adaptive load and one designated SQL capacity controller. Hardware and application integration need separate verification.

## Planned support for capability discovery

CRAFT Shared could provide reusable functions for exact lookup and semantic ranking over entries supplied by a caller, validation of versioned registry records, cost accounting and protocol message validation. Separate adapters could translate each integration's discovery and invocation messages into these common formats. Open interfaces and an SDK are under consideration.

The calling application would filter the candidate set before ranking, choose the capability and enforce cost, latency and delegation limits. The responsible module would retain control of its records, access decisions and approval of context for a particular audience. A registry match or a valid protocol message would confer no permission to share data or perform an action.

## Planned verification

| Area | Work to verify | Dependencies |
| --- | --- | --- |
| Document processing and model policy | Check page and OCR boundaries, evidence references, embedding profile compatibility and denial of unapproved model routes on both targets. | Synthetic PDFs, compatible OCR and local model runtimes, and a matching revision of each affected consumer. |
| Scheduling and cancellation | Record native budget, cancellation and cleanup results per platform. For shared admission, verify that background work yields and resumes once, and that stopping a worker does not make capacity available while its external operation still runs. | Supported OS resource controls, disposable SQL coordination and isolated synthetic workers. |
| Consumer compatibility | Run the [CRAFT](https://github.com/gecompat/CRAFT) synthetic application exercise with reviewed dependency revisions. Verify that request scope, delivery checks and capacity release are preserved across the integration. | A reviewed application and library revision pair, plus the synthetic pilot's prerequisites. |

Windows and Linux are required targets. Preserve portable library interfaces for future macOS use by applications at each stage, from browser and native desktop access to local installation and server operation with background services. The [contributor instructions](../AGENTS.md#platform-requirements) define how to review these constraints. macOS implementation and verification are pending.

Use issues for actionable changes and pull requests for test results. This plan records intended work and pending evidence. Implementation, deployment and acceptance require their own decisions and evidence.
