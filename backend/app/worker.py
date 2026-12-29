import time, logging, os, threading
from sqlalchemy import select, insert, delete, update, func
from .db import (
    engine,
    lock,
    one,
    by,
    uid,
    now,
    edit,
    add,
    versions,
    files,
    jobs,
    chunks,
    cites,
    convs,
    runs,
    docs,
    access,
    allrows,
)
from . import retrieval, agent


def current(c, rid):
    return not one(
        c,
        select(cites.c.id)
        .join(chunks)
        .join(versions)
        .join(docs, docs.c.id == versions.c.doc)
        .where(
            cites.c.run == rid,
            (docs.c.active == None) | (docs.c.active != chunks.c.version),
        ),
    )


def claim(table):
    with engine.begin() as c:
        lock(c)
        expired = (table.c.state == "running") & (table.c.lease < now())
        if table is jobs:
            c.execute(
                update(jobs).where(expired, jobs.c.attempts < 3).values(state="queued")
            )
            for j in allrows(c, select(jobs).where(expired, jobs.c.attempts >= 3)):
                edit(c, jobs, j["id"], state="failed", error="处理超时")
                edit(c, versions, j["version"], status="failed")
        else:
            c.execute(
                update(runs).where(expired).values(state="failed", status="timeout")
            )
            if c.scalar(
                select(func.count()).select_from(runs).where(runs.c.state == "running")
            ) >= int(os.getenv("MAX_ACTIVE_RUNS", "2")):
                return
        r = one(
            c,
            select(table)
            .where(table.c.state == "queued")
            .order_by(table.c.created)
            .limit(1),
        )
        if not r:
            return
        worker = uid()
        fields = dict(
            worker=worker,
            state="running",
            lease=now() + (180 if table is jobs else 120),
        )
        if table is jobs:
            fields.update(attempts=r["attempts"] + 1)
        edit(c, table, r["id"], **fields)
        return r["id"], worker


def ingest(jid, worker):
    with engine.connect() as c:
        vid = by(c, jobs, jid)["version"]
        v = by(c, versions, vid)
        raw = c.scalar(select(files.c.source).where(files.c.version == vid))
    try:
        rows = retrieval.index(raw, v["fmt"])
        err = None
    except Exception:
        logging.warning("parse failed job=%s", jid)
        err = "解析失败。请检查文本、加密、页数和编码器配置。"
    with engine.begin() as c:
        lock(c)
        if (
            by(c, jobs, jid)["worker"] != worker
            or by(c, jobs, jid)["state"] != "running"
        ):
            return
        if not err:
            c.execute(delete(chunks).where(chunks.c.version == vid))
            c.execute(insert(chunks), [dict(version=vid, **row) for row in rows])
        edit(c, versions, vid, status="failed" if err else "ready")
        edit(c, jobs, jid, state="failed" if err else "done", error=err)


def answer(rid, worker):
    start = time.monotonic()
    try:
        with engine.connect() as c:
            r = by(c, runs, rid)
            conv = by(c, convs, r["conv"])
            recent = allrows(
                c,
                select(runs)
                .where(runs.c.conv == conv["id"], runs.c.state == "done")
                .order_by(runs.c.created.desc(), runs.c.id.desc())
                .limit(4),
            )
            previous = (
                recent[0]["query"] if recent and current(c, recent[0]["id"]) else ""
            )
            history = []
            for prior in recent:
                if (prior["usage"] or {}).get("mode") not in (
                    "qwen",
                    "clarify",
                ) or not current(c, prior["id"]):
                    break
                if prior["status"] == "need_clarification":
                    history.append(
                        prior["question"][:400] + " 待澄清 " + prior["answer"]
                    )
                    continue
                if prior["status"] != "answered":
                    break
                history.append(prior["query"][:400])
        res = agent.graph.invoke(
            dict(
                rid=rid,
                user=conv["owner"],
                scope=conv["scope"],
                question=r["question"],
                previous=previous,
                cloud_requested=r["status"] == "cloud_requested",
                history=list(reversed(history)),
            )
        )
        with engine.begin() as c:
            lock(c)
            r = by(c, runs, rid)
            if r["state"] != "running" or r["worker"] != worker:
                return
            allowed = access(c, conv["owner"])
            if not set(conv["scope"]) <= allowed.keys() or r["lease"] < now():
                raise agent.Interrupted()
            for i, row in enumerate(res["rows"], 1):
                if not one(c, select(docs).where(docs.c.active == row["version"])):
                    raise agent.Interrupted()
                add(c, cites, run=rid, chunk=row["id"], ordinal=i)
            edit(
                c,
                runs,
                rid,
                state="done",
                status=res["status"],
                answer=res["answer"],
                query=res["query"],
                trace=res["trace"],
                usage=res.get("usage", {}),
                ms=int((time.monotonic() - start) * 1000),
            )
        return
    except agent.Interrupted:
        status = "stale"
    except Exception:
        logging.error("run failed id=%s", rid)
        status = "internal"
    with engine.begin() as c:
        if by(c, runs, rid)["state"] == "running":
            edit(c, runs, rid, state="failed", status=status)


def tick(table):
    task = claim(table)
    if not task:
        return False
    (ingest if table is jobs else answer)(*task)
    return True


def loop(stop, table):
    while not stop.is_set():
        try:
            with engine.connect() as c:
                pending = one(
                    c,
                    select(table.c.id)
                    .where(
                        (table.c.state == "queued")
                        | ((table.c.state == "running") & (table.c.lease < now()))
                    )
                    .limit(1),
                )
            if pending and tick(table):
                continue
        except Exception:
            logging.error("worker failed table=%s", table.name)
        stop.wait(0.35)


def start(stop, include_jobs=True):
    threads = []
    for table in ([jobs] if include_jobs else []) + [runs] * int(
        os.getenv("MAX_ACTIVE_RUNS", "2")
    ):
        t = threading.Thread(target=loop, args=(stop, table), daemon=True)
        t.start()
        threads.append(t)
    return threads


if __name__ == "__main__":
    loop(threading.Event(), jobs)
