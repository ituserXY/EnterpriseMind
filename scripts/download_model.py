"""Fetch the pinned Xenova conversion of BGE-small-zh-v1.5, verify before loading."""

import os, hashlib, urllib.request, shutil
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
root = Path(os.getenv("EMBEDDING_DIR", "models/bge-small-zh-v1.5"))
root.mkdir(parents=True, exist_ok=True)
revision = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
for name, sha in [
    (
        "tokenizer.json",
        "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    ),
    (
        "onnx/model_quantized.onnx",
        "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    ),
]:
    target = root / Path(name).name
    if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() != sha:
        tmp = target.with_suffix(".part")
        with (
            urllib.request.urlopen(
                f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{revision}/{name}",
                timeout=120,
            ) as src,
            tmp.open("wb") as out,
        ):
            shutil.copyfileobj(src, out)
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != sha:
            raise ValueError("Unexpected file checksum")
        tmp.replace(target)
    print("Verified", name)
