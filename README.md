# CRAFT_Shared

Shared Python components for PDF processing, local retrieval and resource management. The first milestone is an isolated, synthetic pilot.

Licensed under the Apache License, Version 2.0. No third-party model weights are distributed here.

## Local checks

Use a fresh Python 3.10+ environment. Install this checkout with `python -m pip install .`, then run `python -B -m unittest discover -s tests`. No database, Internet connection or model download is needed by these unit tests.

## Integration boundary

- `documents.extract_pdf` takes PDF bytes and a caller-owned OCR cache. Native text takes precedence. Raster-only pages use Tesseract 5 with German language data. Keep caches isolated by trust domain and invalidate them when the OCR engine or language files change. The pilot treats one page as the evidence unit and the first line of the document as optional scan context.
- `embeddings.Embedder` uses CPU inference from a supplied local directory. It expects the ONNX export and tokenizer of multilingual-e5-small. The caller verifies the artifact hashes. Inputs are limited to 512 tokens. The short pilot fixtures fit within that limit. Split longer evidence before use. Profile B is a coordinate permutation for compatibility testing, not a second model family.
- `policy` resolves individual configured steps within all applicable restrictions. The credential adapter is an in-memory test fixture. It is not a secrets manager.
- `governor.Governor` queues local work with cooperative cancellation and admission checks. Use a single shared instance within a process. A separate authority must enforce capacity across processes.

The [companion application](https://github.com/gecompat/CRAFT) contains the SQL coordination adapter, client probes and the end-to-end synthetic exercise. Use matching reviewed revisions and verify both dependency sets before integration.
