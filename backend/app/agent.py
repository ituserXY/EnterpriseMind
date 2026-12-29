"""Bounded retrieval graph. Model output never authorizes actions."""

import re
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from . import retrieval, provider
from .db import engine, access, by, runs, docs, one, select, convs


class Interrupted(Exception):
    pass


class State(TypedDict, total=False):
    cloud_requested: bool
    prior_cloud: bool
    rid: str
    user: str
    scope: list
    question: str
    previous: str
    query: str
    steps: list
    rows: list
    trace: list
    answer: str
    usage: dict
    status: str


def guard(s, cloud=False):
    with engine.connect() as c:
        run = by(c, runs, s["rid"])
        allowed = access(c, s["user"])
        if (
            not run
            or run["state"] != "running"
            or by(c, convs, run["conv"])["deleted"]
            or not set(s["scope"]) <= allowed.keys()
        ):
            raise Interrupted()
        for row in s.get("rows", []):
            if not one(
                c,
                select(docs.c.id).where(
                    docs.c.active == row["version"], docs.c.kb.in_(s["scope"])
                ),
            ):
                raise Interrupted()
        if cloud and (
            any(not allowed[k]["cloud"] for k in s["scope"])
            or any(r["local_only"] for r in s["rows"])
        ):
            raise provider.Unavailable("仅限内网")


def rewrite(q, prev):
    q = q.strip()
    if re.fullmatch(
        r"(那|换成|如果是)?(杭州|上海|北京|广州|深圳)(呢|的话)?[？?。]*", q
    ):
        if not prev or not re.search("住宿|出差|酒店", prev):
            return ""
        city = re.search("杭州|上海|北京|广州|深圳", q)[0]
        return re.sub("杭州|上海|北京|广州|深圳", "", prev)[:400] + " " + city
    if q.strip("。？！?") in ["普通员工", "部门负责人", "主管", "普通员工呢"]:
        return (prev + " " + q)[:600] if prev else ""
    if "酒店" in q:
        q += " 住宿"
    return q


def plan(s):
    guard(s)
    query = rewrite(s["question"], s["previous"])
    steps = [query] if query else []
    if re.search("材料|清单", query) and "住宿" in query:
        steps.append("差旅报销材料清单")
    if (
        "超标" in query
        and "住宿" in query
        and re.search("上海|杭州|北京|广州|深圳|材料|上限|费用", query)
    ):
        steps.append("超标住宿审批流程")
    return {
        "query": query,
        "steps": steps,
        "trace": [f"分析问题 · {len(steps)} 项查询"],
    }


def retrieve(s):
    seen = {}
    trace = s["trace"].copy()
    for q in s["steps"]:
        guard(s)
        with engine.connect() as c:
            rows = retrieval.search(c, s["scope"], q)
        hits = filter_hits(rows, q)
        if not hits and not any("补检" in x for x in trace):
            with engine.connect() as c:
                hits = filter_hits(retrieval.search(c, s["scope"], q, "keyword"), q)
            trace.append("关键词补检")
        trace.append(f"检索 · {len(hits)} 条匹配")
        for r in hits[:2]:
            seen[r["id"]] = r
    return {"rows": list(seen.values())[:5], "trace": trace}


def filter_hits(rows, q):
    tokens = {w for w in retrieval.terms(q) if len(w) > 1}
    anchors = set(
        re.findall(
            r"上海|杭州|广州|深圳|北京|宠物|托运|VPN|住宿|年假|婚假|密码|打印机|键盘|报销|发票|病假|工资|门禁|邮箱|停车|餐补|调休|补卡|福利|机票|高铁|团建|租房|加班|培训|排障|故障|申请|超标|材料",
            q,
            re.I,
        )
    )

    def relevance(r):
        txt = (r["heading"] + " " + r["body"]).lower()
        hits = sum(w.lower() in txt for w in anchors)
        key = sum(w in txt for w in tokens)
        if anchors and not hits:
            return 0
        if not anchors and key < max(1, len(tokens) * 0.4):
            return 0
        if any(
            w in q and w not in txt
            for w in ("上海", "杭州", "北京", "深圳", "广州", "宠物", "托运")
        ):
            return 0
        return 4 * hits + key + float(r["score"])

    ranked = sorted([r for r in rows if relevance(r) > 0], key=relevance, reverse=True)
    if not ranked:
        return []
    threshold = relevance(ranked[0]) * 0.65
    return [r for r in ranked if relevance(r) >= threshold]


def respond(s):
    guard(s)
    q = s["query"]
    rows = s["rows"]
    trace = s["trace"].copy()
    if not q:
        return dict(
            answer="请补充想查询的事项，例如住宿上限或报销材料。",
            status="need_clarification",
        )
    if not rows:
        return dict(
            answer="在当前可查的资料中未找到依据。请调整问题或提交资料补充建议。",
            status="no_evidence",
        )
    source = "\n".join(r["body"] for r in rows)
    text = "\n\n".join(f"{r['body']} [{i}]" for i, r in enumerate(rows, 1))
    if (
        "住宿" in q
        and not ("超标" in q and not re.search("上海|杭州|北京|广州|深圳|上限|费用", q))
        and "普通员工" in source
        and "部门负责人" in source
        and not re.search("普通员工|部门负责人", q)
    ):
        return dict(
            answer="请问是普通员工还是部门负责人？", status="need_clarification"
        )
    if "住宿" in q:
        amounts = set()
        for row in rows:
            for who in ["普通员工", "部门负责人"]:
                if who in q:
                    amounts.update(
                        re.findall(who + r"[^。；\n\d]{0,20}(\d+)元", row["body"])
                    )
        if len(amounts) > 1:
            return dict(
                answer="现行规定存在冲突，请联系制度负责人核实。\n\n" + text,
                status="conflict",
            )
    missing = [
        k for k in ["材料", "超标", "申请", "故障"] if k in q and k not in source
    ]
    if missing:
        return dict(
            answer="未找到以下部分的依据："
            + "、".join(missing)
            + "。已查到的原文如下。\n\n"
            + text,
            status="partial",
        )
    try:
        if not s.get("cloud_requested") or (
            s["previous"] and q != s["question"] and not s.get("prior_cloud")
        ):
            raise provider.Unavailable("仅限内网")
        guard(s, True)
        content, usage = provider.generate(q, rows, s["rid"], lambda: guard(s, True))
        guard(s, True)
        if provider.verified(content, rows):
            return dict(
                answer=content,
                status="answered",
                usage=usage,
                trace=trace + ["千问生成 · 引用已检查"],
            )
        reason = "生成引用未通过校验"
    except provider.Unavailable as e:
        reason = str(e)
    return dict(
        answer=text, status="extract", trace=trace + [reason + " · 展示授权原文"]
    )


builder = StateGraph(State)
for name, fn in [("plan", plan), ("retrieve", retrieve), ("respond", respond)]:
    builder.add_node(name, fn)
builder.add_edge(START, "plan")
builder.add_edge("plan", "retrieve")
builder.add_edge("retrieve", "respond")
builder.add_edge("respond", END)
graph = builder.compile()
