# Working on CRAFT Shared

Keep the library reusable across applications. The caller owns authorization, document storage and cross-process coordination.

## Documentation

- Write public documentation in English. German user and installation guides may follow separately. Keep translations consistent with the English instructions.
- Keep the [README](README.md) focused on the intended reader, what works today and a first useful step with an observable result. Distinguish proposals from working features. Document the calling contract and integration examples in the [integration guide](docs/INTEGRATION.md).
- Put actionable work in issues, change rationale and verification in pull requests, and durable checks with the feature. Keep approval records, internal plans and run logs out of the README. Use only material cleared for public release.
- Verify every changed link and example. When behavior changes, update the affected instructions in the same change.

## Technical work

- Respect the caller's processing limits. Do not select an unapproved provider or add an implicit network fallback. Keep credentials and policy decisions outside reusable text processing.
- Keep OCR caches isolated across trust boundaries. Preserve reading order, page references and evidence boundaries. Never compare vectors from incompatible profiles.
- Avoid dependencies on an application or optional module. Document changes to public interfaces and update the caller tests. Evaluate Windows and Linux paths by required functionality.

## Before submitting

Use the [local checks](docs/INTEGRATION.md#local-checks) for code changes. Check edge cases and compatibility with affected consumers. Test queues for cancellation and resource release when changing scheduling. Record what ran and what could not be verified. Use synthetic examples only. Keep credentials, private paths, real documents and local settings out of commits, logs and examples.

Review the staged diff and respect branch protections. Remove your disposable test data, environments and services after use, including on failure. After integration, remove only your own unneeded worktrees and merged task branches with the appropriate permission. Preserve shared resources and other contributors' work.
