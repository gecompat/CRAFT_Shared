# CRAFT Shared

A Python library for developers building document search. It extracts PDF text, preserves page boundaries and prepares passages for local search. It also provides tools to select a permitted model and limit concurrent work. For a search interface and a guided demonstration, start with [CRAFT](https://github.com/gecompat/CRAFT).

## Try a phrase across two lines

A line break can split a phrase on a PDF page. An omitted block must stop the match. With Python 3.10 or later, try this from the root of the checkout. This example only needs the Python standard library.

```sh
cd src
python -B -c "from craft_shared.documents import contains_phrase as match; print(match(['valve', 'closed'], 'valve closed')); print(match(['valve', '', 'closed'], 'valve closed'))"
cd ..
```

You should see `True` followed by `False`. Call the function once per page so a phrase cannot span two pages.

## Use the library

Read the [integration guide](docs/INTEGRATION.md) for installation, PDF extraction, model inputs and resource limits. The caller decides which documents can be read. The library provides no user accounts or document store.

[Public plan](docs/PLAN.md) · [Contribute](CONTRIBUTING.md) · [Report a security concern](SECURITY.md) · [Apache 2.0 license](LICENSE)
