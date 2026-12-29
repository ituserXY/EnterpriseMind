"""Local pairwise scoring. Only rows returned by the authorized search enter this module."""

import os, re, functools, threading, logging
from pathlib import Path
import numpy as np
from .retrieval import terms

directory = Path(os.getenv("RERANK_DIR", "models/bge-reranker-base")).resolve()
limit = threading.BoundedSemaphore(1)


@functools.lru_cache(maxsize=1)
def load():
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
    tokenizer.enable_padding()
    tokenizer.enable_truncation(max_length=512)
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 3
    session = ort.InferenceSession(
        str(directory / "model_quantized.onnx"),
        opts,
        providers=["CPUExecutionProvider"],
    )
    return tokenizer, session


def available():
    return (
        os.getenv("RERANK_ENABLED", "1") == "1"
        and (directory / "model_quantized.onnx").is_file()
    )


def norm(s):
    return re.sub(r"\s+", "", s).casefold()


def rank(question, rows):
    if not rows:
        return [], "无候选"
    words = {w for w in terms(question) if len(w) > 1}
    if not words:
        words = set(terms(question))
    pairs = [
        (question, r["title"] + " " + r["heading"].strip() + "\n" + r["body"])
        for r in rows
    ]
    for r, (_, passage) in zip(rows, pairs):
        content = norm(passage)
        r["overlap"] = sum(w in content for w in words) / max(1, len(words))
        r["relevance"] = r["overlap"] * 0.65 + min(1, r["score"] * 30) * 0.35
    if available():
        try:
            with limit:
                tok, net = load()
                batch = tok.encode_batch(pairs)
                attrs = {
                    "input_ids": "ids",
                    "attention_mask": "attention_mask",
                    "token_type_ids": "type_ids",
                }
                feed = {
                    key.name: np.asarray(
                        [getattr(x, attrs[key.name]) for x in batch], dtype=np.int64
                    )
                    for key in net.get_inputs()
                }
                scores = net.run(None, feed)[0].reshape(-1)
                if len(scores) != len(rows) or not np.isfinite(scores).all():
                    raise ValueError()
            for row, logit in zip(rows, scores):
                row["neural"] = float(1 / (1 + np.exp(-np.clip(logit, -30, 30))))
                row["relevance"] = row["neural"] * 0.83 + row["overlap"] * 0.17
            return sorted(
                rows, key=lambda r: r["relevance"], reverse=True
            ), "BGE Reranker"
        except Exception:
            logging.warning("Reranker unavailable. Using lexical fusion.")
    return sorted(
        rows, key=lambda r: r["relevance"], reverse=True
    ), "词项融合（未用神经重排）"
