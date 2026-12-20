"""Synthetic tensor and adapter checks without model downloads."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from craft_shared.embeddings import Embedder, _pool


class EmbeddingTests(unittest.TestCase):
    def test_masked_pooling_and_normalization(self):
        tokens = np.array([[[3, 0], [0, 4], [99, 99]], [[0, 1], [1, 0], [0, 0]]])
        mask = np.array([[1, 1, 0], [1, 0, 0]])
        result = _pool(tokens, mask, 2)
        np.testing.assert_allclose(result, [[0.6, 0.8], [0, 1]])
        np.testing.assert_allclose(np.linalg.norm(result, axis=1), [1, 1])

    def test_invalid_model_results(self):
        shape = (1, 2, 384)
        mask = np.ones((1, 2))
        for hidden, attention in [
            (np.ones(shape), np.zeros_like(mask)),
            (np.ones((1, 2, 128)), mask),
            (np.ones((2, 1, 384)), mask),
            (np.zeros(shape), mask),
            (np.full(shape, np.nan), mask),
            (np.full(shape, np.inf), mask),
        ]:
            with self.subTest(shape=hidden.shape), self.assertRaises(ValueError):
                _pool(hidden, attention, 384)

    def test_missing_local_file(self):
        with patch.object(Path, "is_file", side_effect=[True, False]):
            with self.assertRaises(FileNotFoundError):
                Embedder("local")

    def test_local_adapter(self):
        runtime, tokenizers = MagicMock(), MagicMock()
        tokenizer = tokenizers.Tokenizer.from_file.return_value
        tokenizer.token_to_id.return_value = 1
        tokenizer.encode_batch.side_effect = lambda texts: [
            SimpleNamespace(ids=[5, 1], attention_mask=[1, 0], type_ids=[0, 0])
            for _ in texts
        ]
        session = runtime.InferenceSession.return_value
        session.get_inputs.return_value = [
            SimpleNamespace(name=name) for name in ("input_ids", "attention_mask", "token_type_ids")
        ]
        session.get_outputs.return_value = [
            SimpleNamespace(name="last_hidden_state", shape=[None, None, 384])
        ]

        def infer(outputs, feed):
            self.assertEqual(outputs, ["last_hidden_state"])
            self.assertEqual(set(feed), {"input_ids", "attention_mask", "token_type_ids"})
            for value in feed.values():
                self.assertEqual(value.dtype, np.int64)
            hidden = np.zeros((*feed["input_ids"].shape, 384), dtype=np.float32)
            hidden[:, 0, 0] = 2
            hidden[:, 1, 1] = 10
            return [hidden]

        session.run.side_effect = infer
        with patch.dict(sys.modules, {"onnxruntime": runtime, "tokenizers": tokenizers}):
            with patch.object(Path, "is_file", return_value=True):
                embedder = Embedder("local")
        runtime.InferenceSession.assert_called_once_with(
            str(Path("local") / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        tokenizers.Tokenizer.from_file.assert_called_once_with(str(Path("local") / "tokenizer.json"))
        tokenizer.enable_truncation.assert_called_once_with(max_length=512)
        tokenizer.enable_padding.assert_called_once_with(pad_id=1, pad_token="<pad>")
        self.assertEqual(embedder.encode([], "A"), [])
        for texts, profile in [([" "], "A"), ("string", "A"), (["a"], "C")]:
            with self.assertRaises(ValueError):
                embedder.encode(texts, profile)
        with self.assertRaises(TypeError):
            embedder.encode(["test"], "A", query="yes")
        session.run.assert_not_called()

        a = embedder.encode(["sample"] * 9, "A")
        self.assertEqual(len(a), 9)
        self.assertEqual(session.run.call_count, 2)
        tokenizer.encode_batch.assert_called_with(["passage: sample"])
        b = embedder.encode(["sample"], "B", query=True)
        tokenizer.encode_batch.assert_called_with(["query: sample"])
        self.assertEqual(a[0], [1.0] + [0.0] * 383)
        self.assertEqual(b[0], a[0][::-1])
