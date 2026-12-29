"""Evaluate a disposable SQLite instance using the same graph and real embeddings."""

import os, tempfile, time, json, statistics
from pathlib import Path

root = Path.cwd()
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(
    DATABASE_URL="sqlite:///" + Path(tmp.name).as_posix() + "/eval.sqlite",
    APP_ENV="evaluation",
    DASHSCOPE_API_KEY="",
    ADMIN_PASSWORD="synthetic-only-" + os.urandom(8).hex(),
    EMBEDDING_DIR=str(root / "models/bge-small-zh-v1.5"),
)
from backend.app import db as d, demo, worker, retrieval
from sqlalchemy import select

os.chdir(tmp.name)
with d.engine.begin() as c:
    d.init_schema(c)
d.bootstrap()
demo.seed()
cases = (root / "evals/cases.tsv").read_text(encoding="utf8").splitlines()
assert len(cases) == 50
results = []
latencies = []
with d.engine.connect() as c:
    user = c.scalar(select(d.users.c.id).where(d.users.c.login == "employee"))
    scope = list(d.access(c, user))
for line in cases:
    kind, q, sources, expect = line.split("\t")
    wanted = set(sources.split("|"))
    with d.engine.begin() as c:
        conv = d.add(c, d.convs, owner=user, title="eval", scope=scope)
    for question in q.split(">"):
        with d.engine.begin() as c:
            rid = d.add(
                c, d.runs, conv=conv, question=question, request=d.uid(), state="queued"
            )
        start = time.perf_counter()
        worker.tick(d.runs)
        elapsed = round((time.perf_counter() - start) * 1000, 1)
    latencies.append(elapsed)
    with d.engine.connect() as c:
        run = d.by(c, d.runs, rid)
        refs = c.execute(
            select(d.chunks.c.heading, d.versions.c.label)
            .select_from(d.cites.join(d.chunks).join(d.versions))
            .where(d.cites.c.run == rid)
        ).all()
        hit = set(x[0] for x in refs)
        ok = run["state"] == "done" and (
            (run["status"] == expect and not refs)
            if sources == "-"
            else wanted <= hit and all(w in run["answer"] for w in expect.split("|"))
        )
        if kind == "version":
            ok = ok and all(x[1] == "V2" for x in refs)
        record = {
            "category": kind,
            "question": q,
            "passed": ok,
            "sources": sorted(hit),
            "ms": elapsed,
        }
        if kind in ["single", "multi"]:
            from backend.app import ranking
            for mode in ['keyword','vector','hybrid','rerank']:
                got = {
                    r["heading"] for r in (ranking.rank(run['query'],retrieval.search(c,scope,run['query'],limit=10))[0][:5] if mode=='rerank' else retrieval.search(c,scope,run['query'],mode))
                }
                record[mode] = {"hit": bool(wanted & got), "complete": wanted <= got}
        results.append(record)
report = {
    "encoder": retrieval.encoder,
    "total": len(results),
    "passed": sum(r["passed"] for r in results),
    "p50_ms": statistics.median(latencies),
    "p95_ms": sorted(latencies)[47],
}
for mode in ['keyword','vector','hybrid','rerank']:
    report[mode] = {
        "hit_at_5_of_28": sum(r[mode]["hit"] for r in results if mode in r),
        "complete_of_8": sum(
            r[mode]["complete"] for r in results if r["category"] == "multi"
        ),
    }
print(report)
print([r["question"] for r in results if not r["passed"]])
os.chdir(root)
Path("evals/v2-report.json").write_text(
    json.dumps({"summary": report, "cases": results}, ensure_ascii=False, indent=2)
    + "\n",
    encoding="utf8",
)
d.engine.dispose()
tmp.cleanup()
