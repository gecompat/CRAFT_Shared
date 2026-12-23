# CRAFT Shared

A Python library for developers building document search and model-assisted applications. Shared supplies the document processing, model policy and resource controls used by the base application in [CRAFT Universe](https://github.com/gecompat/CRAFT#readme). In the PDF pilot, Shared extracts text and prepares passages. CRAFT decides which passages a reader can see, ranks eligible hits and opens the cited page through the portal or MCP.

## What you can use today

- **Prepare searchable evidence.** Extract native PDF text or use OCR for raster-only pages. Preserve page references and keep phrase matches within a page and across consecutive lines only where the source text permits it.
- **Control model use.** Check configured model routes against the caller's processing limits. Generate embeddings on the CPU with a compatible ONNX model and tokenizer supplied by the caller.
- **Share scarce capacity.** Queue interactive requests and background work, let background work yield at a safe checkpoint, and limit concurrent use of a shared resource. Separate processes can opt into one provisioned SQL Server pool. Local workers can use native CPU and memory limits on supported Windows and Linux setups.

The calling application owns user access, document storage, model artifacts and credentials, and the configuration of any shared pool. The [public plan](docs/PLAN.md) tracks proposed work and verification still needed.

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
