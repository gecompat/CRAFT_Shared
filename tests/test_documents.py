"""Synthetic unit tests. PDF rendering and OCR are isolated at their public APIs."""

import sys
import unittest
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from craft_shared.documents import contains_phrase, extract_pdf, virtual_chunks


@contextmanager
def _pdf(*layers: str, pixels: bytes = b"abc"):
    pages = []
    for layer in layers:
        page = MagicMock()
        page.get_textpage.return_value.get_text_bounded.return_value = layer
        page.get_size.return_value = (72, 72)
        image = page.render.return_value.to_pil.return_value
        image.width = image.height = 1
        image.mode = "RGB"
        image.tobytes.return_value = pixels
        pages.append(page)
    pdfium = MagicMock()
    document = pdfium.PdfDocument.return_value
    document.__len__.return_value = len(pages)
    document.__getitem__.side_effect = pages.__getitem__
    ocr = MagicMock()
    ocr.image_to_string.return_value = "Silver\nmountain\n"
    with patch.dict(sys.modules, {"pypdfium2": pdfium, "pytesseract": ocr}):
        yield pages, ocr.image_to_string, document


class DocumentTests(unittest.TestCase):
    def test_native_and_scan(self):
        cache = {}
        with _pdf("  Title  \r\n\r\nFirst line", "   ") as (pages, ocr, document):
            result = extract_pdf(b"first", cache)
            pages[0].render.assert_not_called()
            image = pages[1].render.return_value.to_pil.return_value
            ocr.assert_called_once_with(image, lang="deu", timeout=60)
            image.close.assert_called_once()
            pages[1].render.return_value.close.assert_called_once()
            document.close.assert_called_once()
            for page in pages:
                page.get_textpage.return_value.close.assert_called_once()
                page.close.assert_called_once()
        self.assertEqual([page["page"] for page in result], [1, 2])
        self.assertEqual([page["method"] for page in result], ["native", "ocr"])
        self.assertEqual(result[0]["blocks"], ["Title", "", "First line"])
        self.assertFalse(contains_phrase(result[0]["blocks"], "Title First"))
        self.assertEqual(result[1]["text"], "Silver\nmountain")
        self.assertFalse(result[1]["cache_hit"])
        self.assertIn(result[1]["digest"], cache)

    def test_ocr_reuse_and_context_invalidation(self):
        cache = {}
        with _pdf("Title", ""):
            first = virtual_chunks(extract_pdf(b"first", cache))[1]
        with _pdf("Title", "Inserted", "") as (_, ocr, _):
            pages = extract_pdf(b"second", cache)
            inserted = virtual_chunks(pages)[2]
            ocr.assert_not_called()
            self.assertTrue(pages[2]["cache_hit"])
        self.assertEqual(inserted["page"], 3)
        self.assertEqual(inserted["anchor"], first["anchor"])
        self.assertEqual(inserted["digest"], first["digest"])

        with _pdf("Changed\nSubtitle", "Inserted", "") as (_, ocr, _):
            pages = extract_pdf(b"third", cache)
            changed = virtual_chunks(pages)[2]
            ocr.assert_not_called()
        self.assertEqual(changed["anchor"], first["anchor"])
        self.assertNotEqual(changed["digest"], first["digest"])
        self.assertEqual(changed["context"], "Changed")
        self.assertEqual(changed["text"], "Changed\nSilver\nmountain")
        self.assertEqual(changed["evidence"], first["evidence"])
        self.assertFalse(contains_phrase(changed["blocks"], "Changed Silver"))
        changed["blocks"].clear()
        self.assertEqual(pages[2]["blocks"], ["Silver", "mountain"])

        with _pdf("", pixels=b"xyz") as (_, ocr, _):
            other = extract_pdf(b"fourth", cache)
            ocr.assert_called_once()
        self.assertNotEqual(other[0]["digest"], pages[2]["digest"])
        self.assertEqual(len(cache), 2)

    def test_distinct_anchors_and_blank_scans(self):
        with _pdf("Echo", "Echo", "") as (_, ocr, _):
            ocr.return_value = "\n"
            pages = extract_pdf(b"repeated", {})
        self.assertEqual(len(pages), 3)
        chunks = virtual_chunks(pages)
        self.assertEqual(chunks, virtual_chunks(pages))
        self.assertEqual(len(chunks), 2)
        self.assertNotEqual(chunks[0]["anchor"], chunks[1]["anchor"])
        self.assertEqual(chunks[0]["digest"], chunks[1]["digest"])

    def test_ocr_failure_releases_resources_without_caching(self):
        cache = {}
        with _pdf("") as (pages, ocr, document):
            ocr.side_effect = RuntimeError("OCR failed")
            with self.assertRaisesRegex(RuntimeError, "OCR failed"):
                extract_pdf(b"failed", cache)
            pages[0].render.return_value.to_pil.return_value.close.assert_called_once()
            pages[0].render.return_value.close.assert_called_once()
            pages[0].close.assert_called_once()
            document.close.assert_called_once()
        self.assertEqual(cache, {})

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            extract_pdf(b"", {})
        with self.assertRaises(TypeError):
            extract_pdf(b"data", None)
        with _pdf("") as (pages, ocr, _):
            pages[0].get_size.return_value = (10_000, 10_000)
            with self.assertRaises(ValueError):
                extract_pdf(b"oversized", {})
            pages[0].render.assert_not_called()
            ocr.assert_not_called()
        with _pdf("Title", "Content"):
            pages = extract_pdf(b"ordered", {})
        with self.assertRaises(ValueError):
            virtual_chunks(pages[::-1])
        pages[1]["text"] = "Unrelated"
        with self.assertRaises(ValueError):
            virtual_chunks(pages)

    def test_phrase_normalization_and_boundaries(self):
        blocks = ["The CAFe\u0301", " opens\u00a0early."]
        self.assertTrue(contains_phrase(blocks, "caf\u00e9 \t OPENS"))
        self.assertFalse(contains_phrase(blocks, "opens the"))
        self.assertFalse(contains_phrase(blocks, "the opens"))
        self.assertFalse(contains_phrase(blocks, "open"))
        self.assertFalse(contains_phrase(["Silver", "", "mountain"], "Silver mountain"))
        self.assertFalse(contains_phrase(["Silver"], "Silver mountain"))
        self.assertFalse(contains_phrase(["mountain"], "Silver mountain"))
        self.assertFalse(contains_phrase([], "missing"))
        with self.assertRaises(ValueError):
            contains_phrase(blocks, "\t")
        with self.assertRaises(TypeError):
            contains_phrase("single string", "string")
