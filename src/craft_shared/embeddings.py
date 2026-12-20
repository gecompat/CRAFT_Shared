"""CPU-only inference for a local multilingual E5 small ONNX export."""

from pathlib import Path

import numpy as np


def _pool(hidden: np.ndarray, mask: np.ndarray, dimension: int) -> np.ndarray:
    """Mean-pool active tokens and normalize each result to unit length."""
    if mask.ndim != 2 or hidden.shape != (*mask.shape, dimension):
        raise ValueError("Unexpected token embedding or attention mask shape")
    counts = mask.sum(axis=1, keepdims=True)
    if np.any(counts <= 0):
        raise ValueError("Each sequence must contain an active token")
    active = np.where(mask[:, :, None].astype(bool), hidden, 0)
    means = active.sum(axis=1, dtype=np.float64) / counts
    norms = np.linalg.norm(means, axis=1, keepdims=True)
    if not np.all(np.isfinite(norms)) or np.any(norms == 0):
        raise ValueError("The model returned an invalid embedding")
    return means / norms


class Embedder:
    """Load a trusted, immutable model directory with no network fallback.

    Profile B reverses the coordinate order of profile A for compatibility
    testing. Query and passage vectors must use the same profile.
    """

    dimension = 384

    def __init__(self, directory: str | Path):
        root = Path(directory)
        model = root / "model.onnx"
        tokenizer = root / "tokenizer.json"
        for path in (model, tokenizer):
            if not path.is_file():
                raise FileNotFoundError(path)

        import onnxruntime as ort
        from tokenizers import Tokenizer

        self._tokenizer = Tokenizer.from_file(str(tokenizer))
        for pad in ("<pad>", "[PAD]"):
            pad_id = self._tokenizer.token_to_id(pad)
            if pad_id is not None:
                break
        else:
            raise ValueError("The tokenizer has no supported padding token")
        self._tokenizer.enable_padding(pad_id=pad_id, pad_token=pad)
        self._tokenizer.enable_truncation(max_length=512)

        self._session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        self._inputs = {item.name for item in self._session.get_inputs()}
        required = {"input_ids", "attention_mask"}
        if not required <= self._inputs <= required | {"token_type_ids"}:
            raise ValueError("Unexpected E5 model inputs")
        outputs = [item.name for item in self._session.get_outputs() if len(item.shape) == 3]
        if "last_hidden_state" in outputs:
            self._output = "last_hidden_state"
        elif len(outputs) == 1:
            self._output = outputs[0]
        else:
            raise ValueError("Expected an unambiguous token embedding output")

    def encode(self, texts: list[str], profile: str, *, query: bool = False) -> list[list[float]]:
        """Return normalized 384-dimensional vectors in input order."""
        if profile not in ("A", "B"):
            raise ValueError("Unknown embedding profile")
        if not isinstance(query, bool):
            raise TypeError("query must be a boolean")
        if not isinstance(texts, list) or not all(isinstance(s, str) and s.strip() for s in texts):
            raise ValueError("Expected a list of nonempty texts")

        prefix = "query: " if query else "passage: "
        vectors = []
        batch_size = 8
        for start in range(0, len(texts), batch_size):
            batch = [prefix + text for text in texts[start:start + batch_size]]
            encoded = self._tokenizer.encode_batch(batch)
            feed = {
                "input_ids": np.asarray([row.ids for row in encoded], dtype=np.int64),
                "attention_mask": np.asarray(
                    [row.attention_mask for row in encoded], dtype=np.int64
                ),
            }
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.asarray([row.type_ids for row in encoded], dtype=np.int64)
            hidden, = self._session.run([self._output], feed)
            pooled = _pool(hidden, feed["attention_mask"], self.dimension)
            if profile == "B":
                pooled = pooled[:, ::-1]
            vectors.extend(pooled.tolist())
        return vectors
