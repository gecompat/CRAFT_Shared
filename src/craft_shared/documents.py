"""Local PDF extraction and reproducible, page-scoped retrieval views."""

import hashlib
import math
import re
import threading
import unicodedata
from collections import Counter
from contextlib import closing

# PDFium calls must be serialized even when documents are independent.
_PDF_LOCK = threading.Lock()
_DPI = 300
_PIXEL_LIMIT = 32_000_000


def _digest(namespace: str, data: bytes) -> str:
    return hashlib.sha256(namespace.encode("ascii") + b"\0" + data).hexdigest()


def _scan(page, cache: dict[str, str]) -> tuple[str, str, bool]:
    scale = _DPI / 72
    width, height = (math.ceil(value * scale) for value in page.get_size())
    if min(width, height) < 1 or width * height > _PIXEL_LIMIT:
        raise ValueError("Page exceeds the supported OCR raster dimensions")
    with closing(page.render(scale=scale)) as bitmap, closing(bitmap.to_pil()) as image:
        # Hash the actual OCR input, independent of file metadata and page order.
        key = _digest(
            f"ocr-v1:deu:{_DPI}:{image.mode}:{image.width}x{image.height}",
            image.tobytes(),
        )
        if key in cache:
            if not isinstance(cache[key], str):
                raise ValueError("Invalid cached OCR text")
            return cache[key], key, True

        import pytesseract

        text = pytesseract.image_to_string(image, lang="deu", timeout=60)
        cache[key] = text
        return text, key, False


def extract_pdf(data: bytes, cache: dict[str, str]) -> list[dict]:
    """Read pages in source order. The caller owns the OCR cache.

    Use a separate cache per trust domain and invalidate it on changes to
    Tesseract or its language data. A native text layer takes precedence.
    """
    if not isinstance(data, bytes) or not data:
        raise ValueError("Expected nonempty PDF bytes")
    if not isinstance(cache, dict):
        raise TypeError("Expected a dictionary for the OCR cache")

    import pypdfium2 as pdfium

    pages = []
    with _PDF_LOCK, closing(pdfium.PdfDocument(data)) as document:
        for index in range(len(document)):
            with closing(document[index]) as page:
                with closing(page.get_textpage()) as layer:
                    raw = layer.get_text_bounded()
                if raw.strip():
                    method = "native"
                    hit = False
                else:
                    method = "ocr"
                    raw, digest, hit = _scan(page, cache)

                # Preserve internal blank lines as hard evidence boundaries.
                blocks = [line.strip() for line in raw.strip().splitlines()]
                text = "\n".join(blocks)
                if method == "native":
                    digest = _digest("native-v1", text.encode("utf-8"))
                pages.append({
                    "page": index + 1,
                    "text": text,
                    "blocks": blocks,
                    "method": method,
                    "digest": digest,
                    "cache_hit": hit,
                })
    return pages


def virtual_chunks(pages: list[dict]) -> list[dict]:
    """Create one retrieval view per nonempty page, without mutating pages.

    An anchor identifies page content and its occurrence within the document.
    Page numbers remain the current locations. Only the embedding input and
    its digest include contextual text. Evidence is always local to the page.
    """
    occurrences = Counter()
    chunks = []
    heading = ""
    for number, page in enumerate(pages, start=1):
        if page["page"] != number or page["method"] not in ("native", "ocr"):
            raise ValueError("Expected consecutive extracted pages in source order")
        evidence = page["text"]
        blocks = page["blocks"]
        if not isinstance(blocks, list) or "\n".join(blocks) != evidence:
            raise ValueError("Page evidence and blocks disagree")
        if not evidence:
            continue
        if number == 1:
            heading = blocks[0]
        context = heading if number > 1 and page["method"] == "ocr" else ""
        text = f"{context}\n{evidence}" if context else evidence
        key = page["digest"]
        occurrences[key] += 1
        chunks.append({
            "page": number,
            "anchor": f"{key}:{occurrences[key]}",
            "context": context,
            "evidence": evidence,
            "blocks": list(blocks),
            "text": text,
            "digest": _digest("passage-v1", text.encode("utf-8")),
        })
    return chunks


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def contains_phrase(blocks: list[str], phrase: str) -> bool:
    """Match adjacent words across ordered lines of a single evidence page.

    Empty blocks are hard boundaries. Call separately for distinct pages.
    """
    if not isinstance(blocks, list) or not all(isinstance(b, str) for b in blocks):
        raise TypeError("Expected a list of evidence lines")
    needle = _normalize(phrase)
    if not needle:
        raise ValueError("A phrase must contain non-whitespace characters")
    pattern = re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")
    lines = [_normalize(block) for block in blocks]
    return any(pattern.search(part) for part in " ".join(lines).split("  "))
