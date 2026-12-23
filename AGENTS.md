# Working on CRAFT Shared

Keep the library reusable across applications. The caller owns authorization, document storage and cross-process coordination.

## Documentation

- Write public documentation in English. German user and installation guides may follow separately. Keep translations consistent with the English instructions.
- Keep the [README](README.md) focused on the intended reader, what works today and a first useful step with an observable result. Distinguish proposals from working features. Document the calling contract and integration examples in the [integration guide](docs/INTEGRATION.md).
- Put actionable work in issues, change rationale and verification in pull requests, and durable checks with the feature. Keep approval records, internal plans and run logs out of the README. Use only material cleared for public release.
- Keep the [public plan](docs/PLAN.md) current with supported library functions, planned work, dependencies and pending verification.
- Verify every changed link and example. When behavior changes, update the affected instructions in the same change.

## Technical work

- Respect the caller's processing limits. Do not select an unapproved provider or add an implicit network fallback. Keep credentials and policy decisions outside reusable text processing.
- Keep OCR caches isolated across trust boundaries. Preserve reading order, page references and evidence boundaries. Never compare vectors from incompatible profiles.
- Avoid dependencies on an application or optional module. Document changes to public interfaces and update the caller tests.

## Error reporting

- For new or changed behavior, give callers a safe error category, the affected library component and operation, and a message they can present to users. Use the same opaque reference in the user-facing message and the diagnostic record available to authorized operators. Record the cause when established and mark it as unknown when evidence is insufficient.
- Explain what failed, what succeeded if work was partially completed, and what the user can safely do next. Keep public responses identical for hidden and missing objects. Keep credentials, user data, private paths, raw exceptions, and hints about inaccessible objects out of messages and diagnostics.
- Test failure responses and diagnostic sink failures. Preserve a safe response when diagnostics are unavailable, and keep the original failure distinguishable. Use existing authorization and diagnostic facilities within their current permissions.

## Platform requirements

Windows and Linux are equally required targets.

- Avoid unnecessary operating system dependencies. Isolate platform-specific functions behind portable interfaces. Review library dependencies for all four stages of future macOS support in consuming applications. The stages are browser access to an existing installation, a native desktop client for an existing installation, a full local installation including optional modules, and server operation with background services. Keep application interfaces portable across these stages. Defer macOS implementation and testing until separately approved.
- Define acceptance criteria for both targets and run the relevant tests on each. For affected library functions, verify PDF and OCR page boundaries, model runtime compatibility, policy enforcement, queue cancellation and resource release through the public interfaces.
- Record the checks and results separately for each target in the pull request. Explain any deviation, its impact and the follow-up needed. Mark skipped or blocked checks explicitly. A pass on one target does not establish a pass on the other.

## Starting work and using Git

- Confirm the task, permitted changes and publication scope. Verify the target GitHub repository ID and visibility, current branch, worktree and index, and compare the local base with the directly queried remote default branch. Preserve existing changes and use a separate worktree when another task occupies the checkout.
- For authorized public changes, start from the verified remote base on a `codex/` task branch. Review the staged diff and public metadata before committing. Use the confirmed GitHub noreply identity for both author and committer fields. Push the task branch normally, open a draft pull request, and obtain review and required checks before merging. Respect branch protection. After pushing, verify the remote branch tip directly. After merging, verify the result on remote `main` and recheck the worktree and index.

## Before submitting

Use the [local checks](docs/INTEGRATION.md#local-checks) for code changes. Check edge cases and compatibility with affected consumers. Test queues for cancellation and resource release when changing scheduling. Record what ran and what could not be verified. Use synthetic examples only. Keep credentials, private paths, real documents and local settings out of commits, logs and examples.

- Before testing, assign a unique run ID, record the starting inventory, and associate new resources with that run. Remove disposable resources owned by the run after success, failure or interruption. Compare the final inventory with the baseline and record any unresolved residue. After integration, remove only your own unneeded worktrees and merged task branches with the appropriate permission. Preserve shared resources and other contributors' work.
- Record implementation and integration status, actual checks, cleanup and formal acceptance separately. Report the result to the coordinator through the approved channel when authorized. Identify any pending checks, acceptance or delivery.
