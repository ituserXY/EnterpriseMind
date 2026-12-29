"""A bounded tool loop with independent claim verification and fail-closed fallback."""

import re, os, json, time
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from sqlalchemy import select
from . import retrieval, ranking, provider, tools
from .db import (
    engine,
    access,
    by,
    runs,
    docs,
    versions,
    chunks,
    one,
    allrows,
    convs,
    now,
)


class Interrupted(Exception):
    pass


class State(TypedDict, total=False):
    cloud_requested: bool
    rid: str
    user: str
    scope: list
    question: str
    previous: str
    history: list
    query: str
    rows: list
    trace: list
    answer: str
    usage: dict
    status: str
    turn: object
    route: str


def guard(s, cloud=False, rows=()):
    with engine.connect() as c:
        run = by(c, runs, s["rid"])
        allowed = access(c, s["user"])
        if (
            not run
            or run["state"] != "running"
            or run["lease"] < now()
            or by(c, convs, run["conv"])["deleted"]
            or not set(s["scope"]) <= allowed.keys()
        ):
            raise Interrupted()
        for row in rows:
            if not one(
                c,
                select(docs.c.id).where(
                    docs.c.active == row["version"], docs.c.kb.in_(s["scope"])
                ),
            ):
                raise Interrupted()
        if cloud and (
            any(not allowed[k]["cloud"] for k in s["scope"])
            or any(r["local_only"] for r in rows)
        ):
            raise provider.Unavailable("仅限内网")
        if cloud and one(
            c,
            select(versions.c.id)
            .join(docs, docs.c.active == versions.c.id)
            .where(docs.c.kb.in_(s["scope"]), versions.c.local_only.is_(True))
            .limit(1),
        ):
            raise provider.Unavailable("选中范围含限制外发版本")


def rewrite(q, prev):
    """Offline reference resolution. It does not infer domain-specific policies."""
    q = q.strip()
    m = re.fullmatch(r"(?:那|那么|换成|如果是)?(.{1,25}?)呢[？?。]*", q)
    if not m:
        return q
    if not prev:
        return ""
    import jieba.posseg as pos

    replacement = m[1]
    target = next(
        (w.flag for w in pos.cut(replacement) if w.flag in ("ns", "nr", "nt", "eng")),
        None,
    )
    if target:
        for w in pos.cut(prev):
            if w.flag == target:
                return prev.replace(w.word, replacement)[:600]
    return (replacement + " " + prev)[:600]


def distinct(rows):
    return list({r["id"]: r for r in rows}.values())


def local_conflict(q, rows):
    # Compare like-for-like numeric clauses in different documents, not arbitrary figures.
    facts = {}
    tokens = set(retrieval.terms(q))
    for row in rows:
        for part in re.split("[，,。；\\n]", row["body"]):
            m = re.fullmatch(r"([^\d]{2,50})(\d+(?:\.\d+)?)([^\d]{1,8})", part.strip())
            if not m or not tokens.intersection(retrieval.terms(part)):
                continue
            key = (
                frozenset(
                    tokens.intersection(retrieval.terms(row["heading"] + " " + part))
                ),
                m[1][-2:],
                m[3],
            )
            if (
                key in facts
                and facts[key][0] != row["version"]
                and facts[key][1] != m[2]
            ):
                return True
            facts[key] = (row["version"], m[2])
    return False


def compact(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def indexed(items):
    return list(enumerate(items, 1))


class Turn:
    def __init__(self, s):
        self.s = s
        self.query = rewrite(s["question"], s.get("previous", ""))
        self.rows = []
        self.events = []
        self.lookups = []
        self.actions = []
        self.intent = ""
        self.draft = None
        self.reviewed = 0
        self.reason = ""
        self.context_read = False
        self.exhausted = False
        self.fallback = ""
        self.session = provider.Session(s["rid"], lambda: guard(s, True, self.rows))
        self.session.timings = self.events

    def output(self, status, answer, rows, check="未生成", mode="system"):
        guard(self.s, False, rows)
        usage = dict(
            self.session.usage,
            version="2.0",
            mode=mode,
            verification=check,
            fallback=self.fallback,
            intent=self.intent,
            tools=self.actions,
            reranker=self.ranker if hasattr(self, "ranker") else "",
        )
        if not usage["calls"]:
            usage["model"] = None
        return dict(
            status=status,
            answer=answer,
            rows=rows,
            query=self.query,
            usage=usage,
            trace=self.events + [check],
            route="end",
        )

    def record(self, name, start, count):
        ms = int((time.monotonic() - start) * 1000)
        self.actions.append(dict(name=name, ms=ms, count=count))
        self.events.append(f"{name} · {count} 条 · {ms} ms")

    def search(self, q):
        guard(self.s)
        with engine.connect() as c:
            rows = retrieval.search(c, self.s["scope"], q, limit=10)
        ranked, self.ranker = ranking.rank(q, rows)
        self.events.append(f"{self.ranker} · {len(ranked)} 个候选")
        return ranked

    def lookup(self, queries):
        start = time.monotonic()
        batch = []
        for q in queries:
            if q in self.lookups or len(self.lookups) >= 4:
                continue
            self.lookups.append(q)
            hits = self.search(q)
            batch.append(
                [r for r in hits if r["relevance"] >= 0.16 or r["overlap"] >= 0.5][:3]
            )
        if not batch:
            self.exhausted = True
            return
        pooled = [rr[j] for j in range(3) for rr in batch if j < len(rr)]
        old = len(self.rows)
        self.rows = distinct(self.rows + pooled)[:12]
        self.record("search_knowledge", start, len(self.rows) - old)
        if len(self.actions) > 1 and len(self.rows) == old:
            self.exhausted = True

    def neighbors(self, n):
        start = time.monotonic()
        if n > len(self.rows) or self.context_read:
            raise provider.Unavailable("引用越界或上下文读取超限")
        self.context_read = True
        r = self.rows[n - 1]
        guard(self.s, True, self.rows)
        with engine.connect() as c:
            nearby = allrows(
                c,
                select(
                    chunks.c.id,
                    chunks.c.body,
                    chunks.c.heading,
                    chunks.c.seq,
                    chunks.c.page,
                ).where(
                    chunks.c.version == r["version"],
                    chunks.c.seq.in_([r["seq"] - 1, r["seq"] + 1]),
                ),
            )
        old = len(self.rows)
        self.rows = distinct(self.rows + [{**r, **item} for item in nearby])[:12]
        self.record("read_context", start, len(self.rows) - old)

    def evidence(self):
        return [
            dict(
                id=i,
                heading=provider.scrub(r["heading"].strip()),
                body=provider.scrub(r["body"]),
            )
            for i, r in indexed(self.rows)
        ]

    def messages(self):
        return [
            {"role": "system", "content": tools.SYSTEM},
            {
                "role": "user",
                "content": compact(
                    {
                        "question": provider.scrub(self.s["question"]),
                        "recent_approved_queries": [
                            provider.scrub(q) for q in self.s.get("history", [])
                        ],
                        "searched": self.lookups,
                        "evidence": self.evidence(),
                        "revision": self.reason,
                        "instruction": "已完成补查，禁止再搜索。只调用submit_answer，无直接依据返回no_evidence和空claims。"
                        if self.exhausted
                        else "请评估是否需要更多依据。",
                    }
                ),
            },
        ]

    def decide(self):
        if not self.lookups:
            names = ["search_knowledge", "clarify"]
        else:
            names = ["submit_answer", "clarify"]
            if len(self.actions) < 3 and len(self.rows) < 12:
                if len(self.lookups) < 4:
                    names += ["search_knowledge"]
                if self.rows and not self.context_read:
                    names += ["read_context"]
        if self.exhausted:
            names = ["submit_answer"]
        msg = self.session.request(
            "意图与规划" if not self.lookups else "证据评估",
            self.messages(),
            tools.specifications(names),
        )
        try:
            name, args = tools.parse(msg, names)
        except provider.Unavailable:
            if not self.exhausted:
                raise
            return self.output(
                "no_evidence",
                "补充检索后仍未获得可以核实的结论。",
                [],
                "未通过证据检查",
            )
        if name == "clarify":
            if re.search(
                r"\d|https?:|[\[\]]", args.question
            ) or not args.question.endswith(("？", "?")):
                raise provider.Unavailable("澄清格式异常")
            self.events.append("clarify · 需补充条件")
            return self.output(
                "need_clarification", args.question, [], "等待补充条件", "clarify"
            )
        if name == "search_knowledge":
            if not self.intent:
                self.intent = args.intent
                self.query = provider.scrub(args.standalone)
                self.events.append("识别意图 · " + args.intent)
            self.lookup([provider.scrub(q.strip()) for q in args.queries])
            return dict(route="decide")
        if name == "read_context":
            self.neighbors(args.source)
            return dict(route="decide")
        self.events.append(f"submit_answer · {len(args.claims)} 项")
        self.draft = args
        if args.status == "no_evidence" or not args.claims:
            if (
                not self.exhausted
                and len(self.actions) < 2
                and self.query not in self.lookups
                and len(self.lookups) < 4
            ):
                self.lookup([self.query])
                return dict(route="decide")
            return self.output(
                "no_evidence",
                "当前授权资料不足以回答这个问题。可以换个问法或提交反馈。",
                [],
                "未找到充分依据",
            )
        return dict(route="verify")

    def retry(self, reason, query=""):
        if self.reviewed >= 2 or self.session.usage["calls"] > 4:
            raise provider.Unavailable(reason)
        self.events.append("重新检查 · " + reason)
        self.reason = reason + "。请只提交可核实的结论，引用正文连续原句。"
        if (
            query
            and query not in self.lookups
            and len(self.lookups) < 4
            and len(self.actions) < 3
        ):
            self.lookup([provider.scrub(query)])
        return dict(route="decide")

    def verify(self):
        self.reviewed += 1
        claims = self.draft.claims
        evidence = self.evidence()
        for claim in claims:
            if claim.source > len(evidence) or re.search(
                r"\[\d+\]|https?://", claim.text
            ):
                return self.retry("证据编号不合法")
            row = evidence[claim.source - 1]
            if ranking.norm(claim.quote) not in ranking.norm(
                row["body"]
            ) or ranking.norm(claim.quote) not in ranking.norm(
                self.rows[claim.source - 1]["body"]
            ):
                return self.retry("引文没有逐字匹配")
            if not provider.verified(
                re.sub("[。！？]", "", claim.text) + "[1]", [{"body": claim.quote}]
            ):
                return self.retry("数值或单位缺少依据")
        msg = self.session.request(
            "逐条复核",
            [
                {"role": "system", "content": tools.AUDIT},
                {
                    "role": "user",
                    "content": compact(
                        {
                            "question": provider.scrub(self.s["question"]),
                            "standalone": self.query,
                            "claims": [
                                {
                                    "text": provider.scrub(a.text),
                                    "source": a.source,
                                    "quote": provider.scrub(a.quote),
                                }
                                for a in claims
                            ],
                            "evidence": evidence,
                        }
                    ),
                },
            ],
        )
        try:
            review = tools.Review.model_validate_json(msg.get("content", ""))
        except (ValueError, TypeError) as e:
            raise provider.Unavailable("复核格式异常") from e
        status = self.draft.status
        if len(review.verdicts) != len(claims) or not all(review.verdicts):
            return self.retry("存在无依据结论", review.missing_query)
        if review.conflict != (status == "conflict") or (
            review.conflict and len({a.source for a in claims}) < 2
        ):
            return self.retry("冲突证据未完整列出", review.missing_query)
        if not review.complete and status == "answered":
            if self.reviewed < 2 and self.session.usage["calls"] <= 4:
                return self.retry("回答覆盖不全", review.missing_query)
            status = "partial"
        refs = list(dict.fromkeys(a.source for a in claims))
        rows = [self.rows[i - 1] for i in refs]
        prefix = {
            "partial": "仅找到下列部分依据，其余条件待确认。\n",
            "conflict": "现行资料存在冲突，请核实以下条款。\n",
        }.get(status, "")
        answer = prefix + "\n".join(
            f"{a.text.rstrip('。')} [{refs.index(a.source) + 1}]。" for a in claims
        )
        return self.output(
            status, answer, rows, f"{len(claims)} 项通过引文与模型复核", "qwen"
        )

    def local(self):
        q = self.query
        if not q:
            return self.output(
                "need_clarification",
                "请补充具体对象和需要查询的事项。",
                [],
                "等待补充条件",
            )
        ranked = self.search(q)
        if (
            not ranked
            or ranked[0]["relevance"] < 0.28
            or (ranked[0]["overlap"] < 0.4 and ranked[0]["relevance"] < 0.6)
        ):
            return self.output(
                "no_evidence",
                "在当前可查资料中没有找到充分依据，请补充问题或提交反馈。",
                [],
                "本地未命中",
            )
        rows = [
            r
            for r in ranked
            if r["relevance"] >= 0.24
            and (r["overlap"] >= 0.26 or r["relevance"] >= 0.48)
        ][:4]
        exact = [r for r in rows if r["overlap"] == 1]
        if exact and not re.search("和|与|及|、|，|,|同时|还有|以及", q):
            rows = exact
        if not rows:
            return self.output(
                "no_evidence", "当前没有可核实的依据。", [], "本地未命中"
            )
        conflict = local_conflict(q, rows)
        text = ("可能有冲突，建议核对下列原文。\n" if conflict else "") + "\n\n".join(
            f"{r['body']} [{i}]" for i, r in indexed(rows)
        )
        return self.output(
            "conflict" if conflict else "extract",
            text,
            rows,
            "展示授权原文，未使用生成结论",
            "extract",
        )


def begin(s):
    guard(s)
    t = Turn(s)
    return dict(
        turn=t,
        route="decide"
        if s.get("cloud_requested") and os.getenv("DASHSCOPE_API_KEY")
        else "local",
    )


def execute(method):
    def node(s):
        t = s["turn"]
        try:
            return getattr(t, method)()
        except provider.Unavailable as exc:
            t.fallback = str(exc)
            t.events.append(str(exc) + " · 转本地")
            t.query = rewrite(s["question"], s.get("previous", ""))
            return dict(route="local")

    return node


builder = StateGraph(State)
builder.add_node("start", begin)
builder.add_edge(START, "start")
for name in ["decide", "verify", "local"]:
    builder.add_node(name, execute(name))
for src in ["start", "decide", "verify", "local"]:
    builder.add_conditional_edges(
        src,
        lambda s: s["route"],
        {"decide": "decide", "verify": "verify", "local": "local", "end": END},
    )
graph = builder.compile()
