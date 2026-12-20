# Contributing to CRAFT Shared

Start with the [phrase example](README.md#try-a-phrase-across-two-lines). For a text extraction change, give the smallest synthetic input that shows the problem, the expected page boundary and the output you observed.

Run the [library checks](docs/INTEGRATION.md#local-checks) for code changes. If a calling contract changes, describe the effect on callers and check an affected integration. Keep application-specific decisions out of this library.

## Propose a change

1. Check [existing issues](https://github.com/gecompat/CRAFT_Shared/issues) for related work. Use a public issue for ordinary questions or proposals. Follow [SECURITY.md](SECURITY.md) for anything sensitive.
2. Read the [technical and documentation rules](AGENTS.md). Use a focused branch, write in English and use fictional data. Keep credentials, private paths, raw logs and real documents out of the entire submission, including commit metadata.
3. Review the diff, follow the changed links and try any runnable examples. Open a pull request describing the user-visible effect, checks performed and remaining limitations.

Only submit material you have the right to contribute under the [Apache License 2.0](LICENSE). Identify third-party sources and their terms before proposing their inclusion.
