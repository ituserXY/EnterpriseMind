"""Local document parsing, embedding and reciprocal rank fusion."""

from __future__ import annotations
import re, os, io, functools, collections, logging
from pathlib import Path
import jieba
import numpy as np
from sqlalchemy import select, func, literal_column
from .db import chunks, docs, versions, allrows, pg, prod

jieba.setLogLevel(logging.ERROR)
root = Path(os.getenv("EMBEDDING_DIR", "models/bge-small-zh-v1.5"))
encoder = os.getenv(
    "ENCODER", "bge" if prod or (root / "model_quantized.onnx").exists() else "lexical"
)
if encoder not in {"bge", "lexical"}:
    raise RuntimeError("Invalid encoder")


@functools.lru_cache(maxsize=1)
def model():
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(str(root / "tokenizer.json"))
    tok.enable_padding()
    tok.enable_truncation(max_length=512)
    opt = ort.SessionOptions()
    opt.intra_op_num_threads = 2
    return tok, ort.InferenceSession(
        str(root / "model_quantized.onnx"), opt, providers=["CPUExecutionProvider"]
    )


def encode(texts, query=False):
    if encoder == "lexical":
        return [None] * len(texts)
    tok, net = model()
    rows = []
    for i in range(0, len(texts), 8):
        batch = tok.encode_batch(
            [
                ("为这个句子生成表示以用于检索相关文章：" if query else "") + t
                for t in texts[i : i + 8]
            ]
        )
        cols = {
            "input_ids": "ids",
            "attention_mask": "attention_mask",
            "token_type_ids": "type_ids",
        }
        inputs = {
            k.name: np.array([getattr(b, cols[k.name]) for b in batch], dtype=np.int64)
            for k in net.get_inputs()
        }
        out = net.run(None, inputs)[0]
        if out.ndim == 3:
            out = out[:, 0, :]
        assert out.shape[1] == 512
        rows.extend(
            (
                out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-8)
            ).tolist()
        )
    return rows


def terms(s):
    return [
        w
        for w in jieba.cut_for_search(s.lower())
        if re.fullmatch(r"[\w]+", w)
        and w
        not in {
            "怎么",
            "什么",
            "多少",
            "是否",
            "的",
            "了",
            "请问",
            "哪些",
            "我",
            "吗",
            "呢",
            "要",
            "能",
            "可以",
            "如何",
            "需要",
            "公司",
            "一下",
            "查询",
            "标准",
            "是",
            "去",
            "有",
            "那",
            "在",
            "和",
            "帮",
            "请",
            "为",
            "与",
            "都",
            "上限",
            "员工",
            "人",
            "元",
            "报",
            "每",
            "及",
            "后",
            "用",
        }
    ]


def pages(raw, fmt):
    if fmt == "pdf":
        from pypdf import PdfReader

        if not raw.startswith(b"%PDF-"):
            raise ValueError("PDF 格式不符")
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted or len(reader.pages) > 200:
            raise ValueError("PDF 已加密或超过 200 页")
        for i, p in enumerate(reader.pages, 1):
            yield i, p.extract_text()
    else:
        s = raw.decode("utf-8-sig")
        if "\0" in s or raw.startswith(b"%PDF-"):
            raise ValueError("需要 UTF-8 Markdown")
        yield 1, s


def split(raw, fmt):
    result = []
    for page, body in pages(raw, fmt):
        heading = "正文"
        for section in re.split(r"(?m)(?=^#{1,6}\s)", body):
            if section.startswith("#"):
                heading, _, section = section.partition("\n")
                heading = heading.strip("# ")[:80]
            for para in re.split(r"\n\s*\n", section):
                para = para.strip()
                if not para:
                    continue
                offset = 0
                while offset < len(para):
                    end = min(offset + 320, len(para))
                    if end < len(para):
                        boundary = max(
                            para.rfind(mark, offset + 180, end) for mark in "。；\n"
                        )
                        if boundary >= 0:
                            end = boundary + 1
                    value = para[offset:end].strip()
                    if value:
                        result.append(
                            dict(
                                page=page,
                                heading=heading,
                                body=value,
                                seq=len(result),
                                terms=" ".join(terms(heading + " " + value)),
                                encoder=encoder,
                            )
                        )
                    if len(result) > 2000:
                        raise ValueError("超过片段上限")
                    if end == len(para):
                        break
                    offset = end - 48
    if not result:
        raise ValueError("无可检索正文，请使用文本 PDF 或 Markdown")
    return result


def index(raw, fmt):
    rows = split(raw, fmt)
    for row, vec in zip(
        rows, encode([r["heading"] + "\n" + r["body"] for r in rows]), strict=True
    ):
        row["embedding"] = vec
    return rows


def search(c, scope, question, mode="hybrid", limit=5):
    words = set(terms(question))
    if not words:
        return []
    vec = encode([question], True)[0] if mode != "keyword" else None
    fields = [
        chunks.c.id,
        chunks.c.seq,
        chunks.c.heading,
        chunks.c.page,
        chunks.c.body,
        chunks.c.terms,
        chunks.c.version,
        docs.c.title,
        docs.c.kb,
        versions.c.label,
        versions.c.local_only,
    ]
    base = (
        select(*fields)
        .select_from(
            chunks.join(versions, chunks.c.version == versions.c.id).join(
                docs, docs.c.active == versions.c.id
            )
        )
        .where(docs.c.kb.in_(scope), versions.c.status == "published")
    )

    def score(row):
        counts = collections.Counter(row["terms"].split())
        return sum(min(2, counts[w]) * max(1, len(w)) for w in words) + sum(
            2 for w in words if w in row["heading"]
        )

    if pg:
        cfg = literal_column("'simple'")
        ts = func.to_tsvector(cfg, chunks.c.terms)
        query = func.to_tsquery(cfg, " | ".join(sorted(words)))
        kw = allrows(
            c,
            base.where(ts.op("@@")(query))
            .order_by(func.ts_rank_cd(ts, query).desc())
            .limit(20),
        )
        semantic = (
            allrows(
                c,
                base.where(chunks.c.encoder == encoder, chunks.c.embedding.is_not(None))
                .order_by(chunks.c.embedding.cosine_distance(vec))
                .limit(20),
            )
            if vec
            else []
        )
    else:
        pool = allrows(c, base.add_columns(chunks.c.embedding))
        kw = sorted((r for r in pool if score(r)), key=score, reverse=True)[:20]
        semantic = (
            sorted(
                (r for r in pool if r["embedding"]),
                key=lambda r: np.dot(r["embedding"], vec),
                reverse=True,
            )[:20]
            if vec
            else []
        )
    ranked = {}
    for channel in (kw if mode != "vector" else [], semantic):
        for rank, r in enumerate(channel, 1):
            item = ranked.setdefault(
                r["id"], {k: v for k, v in r.items() if k != "embedding"}
            )
            item["score"] = item.get("score", 0) + 1 / (60 + rank)
    return sorted(ranked.values(), key=lambda r: (r["score"], score(r)), reverse=True)[
        :limit
    ]
