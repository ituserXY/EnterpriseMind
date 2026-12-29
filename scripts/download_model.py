"""Fetch pinned Xenova BGE encoder and reranker files, verify before loading."""

import os, hashlib, urllib.request, shutil
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
root = Path(os.getenv("EMBEDDING_DIR", "models/bge-small-zh-v1.5"))
root.mkdir(parents=True, exist_ok=True)
revision = "75c43b069aac4d136ba6bc1122f995fedcfd2781"


def install(root, repo, revision, files):
    root.mkdir(parents=True, exist_ok=True)
    for name, sha in files:
        target = root / Path(name).name

        def verified(f):
            with f.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest() == sha

        if not target.exists() or not verified(target):
            tmp = target.with_suffix(".part")
            with (
                urllib.request.urlopen(
                    f"https://huggingface.co/Xenova/{repo}/resolve/{revision}/{name}",
                    timeout=240,
                ) as src,
                tmp.open("wb") as out,
            ):
                shutil.copyfileobj(src, out)
            if not verified(tmp):
                raise ValueError("Unexpected file checksum")
            tmp.replace(target)
        print("Verified", repo, name)


install(
    root,
    "bge-small-zh-v1.5",
    revision,
    [
        (
            "tokenizer.json",
            "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
        ),
        (
            "onnx/model_quantized.onnx",
            "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
        ),
    ],
)
if os.getenv("RERANK_ENABLED", "1") == "1":
    install(
        Path(os.getenv("RERANK_DIR", "models/bge-reranker-base")),
        "bge-reranker-base",
        "280bcc27a84e0b898c251e06fddb25171bd9b101",
        [
            (
                "tokenizer.json",
                "48564c5c7d3fa64d85d95e65414a542385f88b0f128fd8d4163fd7a57f2be05c",
            ),
            (
                "onnx/model_quantized.onnx",
                "dd98f3e67837d23210a6b7550c08cced4f61845b940ac45be3565840a10f3244",
            ),
        ],
    )
