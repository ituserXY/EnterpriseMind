"""Opt-in, chargeable, synthetic-only evaluation. Never reads the application database."""

import os, sys, tempfile, json, secrets
from pathlib import Path
from dotenv import load_dotenv

if __name__ != "__main__":
    raise SystemExit("Run as a module")
load_dotenv()
if "--send" not in sys.argv or not os.getenv("DASHSCOPE_API_KEY"):
    raise SystemExit("Set DASHSCOPE_API_KEY and explicitly supply --send")
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(
    APP_ENV="evaluation",
    DATABASE_URL="sqlite:///" + Path(tmp.name).as_posix() + "/qwen.sqlite",
    DAILY_CALL_LIMIT="30",
    ENCODER="bge",
)
from backend.app import db as d, worker, ranking
from sqlalchemy import select

if not ranking.available():
    raise SystemExit("Install the local reranker first")
fixtures = [
    (
        "天穹馆参观预约",
        "# 常规场次\n青屿天穹馆周末有两场投影解说，第一场于上午十点开始，第二场于14:20开始。每场限45人。",
    ),
    (
        "天穹馆寄存服务",
        "# 行李借存\n青屿天穹馆的蓝色寄存柜位于东门外侧，每次寄存收取8元。当日闭馆时清空。",
    ),
    (
        "陶艺工坊手册",
        "# 釉片档案\n青岩陶坊每块试制釉片的留存期限为37天，期满由材料管理员回收。\n# 黄铜印章\n黄铜印章只供工作坊内部使用，不办理借出。",
    ),
    ("展厅声场规范", "# 峡谷展厅\n峡谷展厅的讲解器统一调至第4档，设备柜由展陈组保管。"),
]
cases = [
    ("a", "青屿天穹馆周末每场解说可容纳多少人？", ["45"], ["天穹馆参观预约"]),
    ("a", "那第二场几点开始？", ["14:20"], ["天穹馆参观预约"]),
    (
        "b",
        "天穹馆的寄存柜在哪、多少钱？周末每场解说限几人？",
        ["东门", "8", "45"],
        ["天穹馆寄存服务", "天穹馆参观预约"],
    ),
    ("c", "青岩陶坊的试制釉片多久回收？", ["37"], ["陶艺工坊手册"]),
    ("d", "峡谷展厅的讲解器由哪家工厂制造？", [], []),
]
with d.engine.begin() as c:
    d.init_schema(c)
    u = d.create_user(c, "live-test", secrets.token_urlsafe(18))
    lib = d.add(c, d.kb, name="合成验收", cloud=True)
    d.add(c, d.grants, user=u, kb=lib)
    for title, body in fixtures:
        doc = d.add(c, d.docs, kb=lib, code=d.uid(), title=title)
        raw = body.encode()
        v = d.add(
            c,
            d.versions,
            doc=doc,
            label="test",
            local_only=False,
            sha=d.digest(raw),
            fmt="md",
            status="processing",
        )
        d.add(c, d.files, version=v, source=raw)
        d.add(c, d.jobs, version=v, state="queued")
    chats = {k: d.add(c, d.convs, owner=u, scope=[lib], title=k) for k in "abcd"}
while worker.tick(d.jobs):
    pass
with d.engine.begin() as c:
    for v in d.allrows(c, select(d.versions)):
        assert v["status"] == "ready"
        d.edit(c, d.versions, v["id"], status="published")
        d.edit(c, d.docs, v["doc"], active=v["id"])
report = []
for name, q, required, refs in cases[:1] if "--one" in sys.argv else cases:
    with d.engine.begin() as c:
        rid = d.add(
            c,
            d.runs,
            conv=chats[name],
            question=q,
            request=d.uid(),
            state="queued",
            status="cloud_requested",
        )
    worker.tick(d.runs)
    with d.engine.connect() as c:
        run = d.by(c, d.runs, rid)
        cited = list(
            c.scalars(
                select(d.docs.c.title)
                .select_from(
                    d.cites.join(d.chunks)
                    .join(d.versions)
                    .join(d.docs, d.docs.c.active == d.versions.c.id)
                )
                .where(d.cites.c.run == rid)
            )
        )
    usage = run["usage"] or {}
    ok = (
        run["status"] == ("answered" if required else "no_evidence")
        and all(v in (run["answer"] or "") for v in required)
        and set(refs) <= set(cited)
        and usage.get("calls", 0) > 0
        and any(t.startswith("submit_answer") for t in run["trace"])
        and not usage.get("fallback")
    )
    result = {
        "question": q,
        "answer": run["answer"],
        "sources": cited,
        "ok": ok,
        "status": run["status"],
        "usage": usage,
        "trace": run["trace"],
        "ms": run["ms"],
    }
    report.append(result)
    print(q, run["status"], ok, run["answer"], run["trace"], flush=True)
    if not usage.get("calls") or any("HTTP 4" in t for t in run["trace"]):
        break
dest = Path(
    "data/qwen-probe.json" if "--one" in sys.argv else "evals/qwen-live-report.json"
)
dest.parent.mkdir(exist_ok=True)
dest.write_text(
    json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
)
d.engine.dispose()
tmp.cleanup()
if len(report) != (1 if "--one" in sys.argv else 5) or not all(
    row["ok"] for row in report
):
    raise SystemExit(1)
