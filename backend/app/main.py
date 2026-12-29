import asyncio, json, os, secrets, threading
from collections import defaultdict, deque
from uuid_utils import uuid7
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import (
    FastAPI,
    APIRouter,
    Depends,
    Request,
    Response,
    HTTPException,
    UploadFile,
    File,
    Form,
)
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import select, delete, update, func
from sqlalchemy.exc import IntegrityError
from argon2.exceptions import VerificationError
from . import db as d, worker, retrieval
from .db import (
    users,
    sessions,
    kb,
    grants,
    docs,
    versions,
    files,
    jobs,
    chunks,
    convs,
    runs,
    cites,
    feedback,
    audit,
    calls,
    ph,
    now,
    uid,
    digest,
    engine,
    lock,
    one,
    allrows,
    by,
    edit,
    add,
    access,
    log,
)


@asynccontextmanager
async def lifespan(app):
    if not d.prod:
        with engine.begin() as c:
            d.init_schema(c)
        d.bootstrap()
    if retrieval.encoder == "bge":
        retrieval.model()
    stop = threading.Event()
    threads = worker.start(stop, os.getenv("EXTERNAL_WORKER") != "1")
    yield
    stop.set()
    for t in threads:
        t.join(1)


app = FastAPI(
    title="EnterpriseMind",
    version="2.0.0",
    lifespan=lifespan,
    docs_url=None if d.prod else "/docs",
    redoc_url=None,
)
api = APIRouter(prefix="/api/v1")


def fail(code, msg):
    raise HTTPException(code, msg)


def check(ok, msg="无权限或资源不存在", code=404):
    if not ok:
        fail(code, msg)


def error(code, msg):
    return JSONResponse(
        {
            "message": msg,
            "code": code,
            "request_id": uid(),
            "retryable": code in [429, 503, 504],
        },
        status_code=code,
    )


@app.exception_handler(HTTPException)
async def http_error(req, e):
    return error(e.status_code, e.detail)


@app.exception_handler(IntegrityError)
async def conflict(req, e):
    return error(409, "记录已存在或状态冲突")


from fastapi.exceptions import RequestValidationError


@app.exception_handler(RequestValidationError)
async def invalid(req, e):
    return error(422, "输入格式有误，请检查必填项和长度")


@app.middleware("http")
async def security(req, call_next):
    if req.method not in ["GET", "HEAD", "OPTIONS"]:
        if req.headers.get("x-em-client") != "web":
            return error(403, "无效请求来源")
        if int(req.headers.get("content-length", "0")) > 11 * 1024 * 1024:
            return error(413, "文件超过限制")
    res = await call_next(req)
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["X-Frame-Options"] = "DENY"
    res.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
    )
    if req.url.path.startswith("/api"):
        res.headers["Cache-Control"] = "no-store"
    return res


@app.get("/health/live")
def live():
    return {"ok": True}


@app.get("/health/ready")
def ready():
    with engine.connect() as c:
        check(c.scalar(select(users.c.id).limit(1)), "未初始化", 503)
    return {"ok": True, "encoder": retrieval.encoder}


def db():
    with engine.begin() as c:
        yield c


DB = Depends(db, scope="function")


def identity(c, token):
    return one(
        c,
        select(
            users.c.id,
            users.c.login,
            users.c.admin,
            users.c.department,
            sessions.c.csrf,
        )
        .join(sessions)
        .where(
            sessions.c.token == digest(token),
            sessions.c.expires > now(),
            users.c.enabled.is_(True),
        ),
    )


def auth(req: Request, c=DB):
    u = identity(c, req.cookies.get("em", ""))
    check(u, "请登录后继续", 401)
    if req.method != "GET":
        check(
            secrets.compare_digest(req.headers.get("x-csrf-token", ""), u["csrf"]),
            "会话校验失败",
            403,
        )
    return u


U = Depends(auth, scope="function")


def admin(u):
    check(u["admin"], "需要系统管理员权限", 403)


def allowed(c, u, k, manage=False):
    g = access(c, u["id"]).get(k)
    check(g and (not manage or g["manage"]))
    return g


def document(c, u, key, manage=True):
    r = by(c, docs, key)
    check(r)
    allowed(c, u, r["kb"], manage)
    return r


def version(c, u, key):
    v = by(c, versions, key)
    check(v)
    return v, document(c, u, v["doc"])


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Login(Payload):
    login: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class Account(Login):
    department: str = Field(default="", max_length=80)


class Enabled(Payload):
    enabled: bool


attempts = defaultdict(deque)
gate = threading.Lock()
dummy = ph.hash(secrets.token_urlsafe())


@api.post("/sessions")
def login(payload: Login, req: Request, res: Response, c=DB):
    addr = req.client.host if req.client else "-"
    if d.prod:
        addr = req.headers.get("x-real-ip", addr)
    with gate:
        q = attempts[addr]
        while q and q[0] < now() - 60:
            q.popleft()
        check(len(q) < 12, "登录过于频繁，请稍后再试", 429)
        q.append(now())
    u = one(c, select(users).where(users.c.login == payload.login))
    try:
        ph.verify(u["password"] if u else dummy, payload.password)
    except VerificationError:
        fail(401, "账号或密码错误")
    check(u and u["enabled"], "账号不可用", 401)
    with gate:
        attempts.pop(addr, None)
    token = secrets.token_urlsafe(36)
    c.execute(delete(sessions).where(sessions.c.expires <= now()))
    add(
        c,
        sessions,
        owner=u["id"],
        token=digest(token),
        csrf=secrets.token_urlsafe(32),
        expires=now() + 28800,
    )
    res.set_cookie(
        "em", token, httponly=True, samesite="strict", secure=d.prod, max_age=28800
    )
    log(c, u["id"], "login")
    return identity(c, token)


@api.delete("/sessions/current", status_code=204)
def logout(req: Request, res: Response, c=DB, u=U):
    c.execute(delete(sessions).where(sessions.c.token == digest(req.cookies["em"])))
    res.delete_cookie("em")


class Rotation(Payload):
    current: str = Field(min_length=1, max_length=256)
    replacement: str = Field(min_length=12, max_length=256)


@api.post("/me/password", status_code=204)
def change_password(p: Rotation, res: Response, c=DB, u=U):
    user = by(c, users, u["id"])
    try:
        ph.verify(user["password"], p.current)
    except VerificationError:
        fail(403, "原密码错误")
    check(p.current != p.replacement, "新密码需要与原密码不同", 422)
    edit(c, users, u["id"], password=ph.hash(p.replacement))
    c.execute(delete(sessions).where(sessions.c.owner == u["id"]))
    log(c, u["id"], "password.rotate", u["id"])
    res.delete_cookie("em")


@api.get("/me")
def me(u=U):
    return dict(
        u, encoder=retrieval.encoder, configured=bool(os.getenv("DASHSCOPE_API_KEY"))
    )


@api.get("/users")
def people(c=DB, u=U):
    admin(u)
    return allrows(
        c,
        select(
            users.c.id,
            users.c.login,
            users.c.admin,
            users.c.department,
            users.c.enabled,
        ),
    )


@api.post("/users", status_code=201)
def create_account(p: Account, c=DB, u=U):
    admin(u)
    check(len(p.password) >= 12, "密码至少 12 位", 422)
    k = d.create_user(c, p.login, p.password, False, p.department)
    log(c, u["id"], "user.create", k)
    return {"id": k}


@api.patch("/users/{key}")
def disable(key: str, p: Enabled, c=DB, u=U):
    admin(u)
    check(key != u["id"] and by(c, users, key))
    lock(c)
    edit(c, users, key, enabled=p.enabled)
    c.execute(delete(sessions).where(sessions.c.owner == key))
    log(c, u["id"], "user.enable" if p.enabled else "user.disable", key)
    return {"ok": True}


class Lib(Payload):
    name: str = Field(min_length=1, max_length=100)


class GrantChange(Payload):
    revision: int
    members: dict[str, bool]


class Policy(Payload):
    revision: int
    cloud_allowed: bool
    reason: str = Field(min_length=3, max_length=200)


@api.get("/knowledge-bases")
def libraries(c=DB, u=U):
    libs=access(c,u['id'])
    restricted=set(c.scalars(select(docs.c.kb).join(versions,docs.c.active==versions.c.id).where(docs.c.kb.in_(list(libs)),versions.c.local_only.is_(True))))
    return [dict(g,restricted=g['id'] in restricted) for g in libs.values()]


@api.get("/admin/libraries")
def list_libs(c=DB, u=U):
    admin(u)
    libs = allrows(c, select(kb))
    for k in libs:
        k["members"] = {
            r.user: r.manage
            for r in c.execute(select(grants).where(grants.c.kb == k["id"]))
        }
    return libs


@api.post("/knowledge-bases", status_code=201)
def new_lib(p: Lib, c=DB, u=U):
    admin(u)
    key = add(c, kb, name=p.name)
    log(c, u["id"], "library.create", key)
    return {"id": key}


def revision(c, k, rev):
    lock(c)
    check(
        c.execute(
            update(kb)
            .where(kb.c.id == k, kb.c.revision == rev)
            .values(revision=rev + 1)
        ).rowcount,
        "权限配置已变更，请刷新",
        409,
    )


@api.put("/knowledge-bases/{k}/grants")
def grant(k: str, p: GrantChange, c=DB, u=U):
    admin(u)
    revision(c, k, p.revision)
    c.execute(delete(grants).where(grants.c.kb == k))
    for user, manage in p.members.items():
        add(c, grants, kb=k, user=user, manage=manage)
    log(c, u["id"], "grant.change", k, json.dumps(p.members))
    return {"revision": p.revision + 1}


@api.patch("/knowledge-bases/{k}/cloud-policy")
def policy(k: str, p: Policy, c=DB, u=U):
    admin(u)
    revision(c, k, p.revision)
    edit(c, kb, k, cloud=p.cloud_allowed)
    log(c, u["id"], "cloud.enable" if p.cloud_allowed else "cloud.disable", k, p.reason)
    return {"revision": p.revision + 1}


class Doc(Payload):
    code: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=150)


@api.post("/knowledge-bases/{k}/documents", status_code=201)
def new_doc(k: str, p: Doc, c=DB, u=U):
    allowed(c, u, k, True)
    key = add(c, docs, kb=k, **p.model_dump())
    log(c, u["id"], "document.create", key)
    return {"id": key}


@api.get("/knowledge-bases/{k}/documents")
def documents(k: str, c=DB, u=U):
    allowed(c, u, k, True)
    return allrows(
        c, select(docs).where(docs.c.kb == k).order_by(docs.c.created.desc())
    )


@api.post("/documents/{key}/versions", status_code=202)
def upload(
    key: str,
    file: UploadFile = File(),
    label: str = Form(min_length=1, max_length=64),
    local_only: bool = Form(True),
    c=DB,
    u=U,
):
    document(c, u, key)
    fmt = Path(file.filename or "").suffix.lower().strip(".")
    check(
        fmt in ["pdf", "md"] and label.strip(),
        "仅支持 .md 和 .pdf，版本号不能为空",
        422,
    )
    raw = file.file.read(10485761)
    check(raw, "文件为空", 422)
    check(len(raw) <= 10485760, "单文件不能超过 10 MiB", 413)
    check((fmt == "pdf") == raw.startswith(b"%PDF-"), "文件内容与格式不匹配", 422)
    sha = digest(raw)
    prior = one(
        c,
        select(versions).where(
            versions.c.doc == key, versions.c.label == label.strip()
        ),
    )
    if prior:
        check(
            prior["sha"] == sha and prior["local_only"] == local_only,
            "该版本号已存在",
            409,
        )
        return {
            "version_id": prior["id"],
            "job_id": c.scalar(select(jobs.c.id).where(jobs.c.version == prior["id"])),
        }
    v = add(
        c,
        versions,
        doc=key,
        label=label.strip(),
        local_only=local_only,
        sha=sha,
        fmt=fmt,
        status="processing",
    )
    add(c, files, version=v, source=raw)
    job = add(c, jobs, version=v, state="queued")
    log(c, u["id"], "version.upload", v)
    return {"version_id": v, "job_id": job}


@api.get("/documents/{key}/versions")
def versions_for(key: str, c=DB, u=U):
    document(c, u, key)
    count = (
        select(func.count())
        .select_from(chunks)
        .where(chunks.c.version == versions.c.id)
        .scalar_subquery()
    )
    return allrows(
        c,
        select(versions, jobs.c.id.label("job"), jobs.c.error, count.label("count"))
        .select_from(versions.join(jobs))
        .where(versions.c.doc == key)
        .order_by(versions.c.created.desc()),
    )


@api.get("/jobs/{key}")
def get_job(key: str, c=DB, u=U):
    j = by(c, jobs, key)
    check(j)
    version(c, u, j["version"])
    return j


@api.post("/jobs/{key}/retry", status_code=202)
def retry(key: str, c=DB, u=U):
    lock(c)
    j = get_job(key, c, u)
    check(j["state"] == "failed", "当前状态不可重试", 409)
    edit(c, jobs, key, state="queued", attempts=0, error=None)
    edit(c, versions, j["version"], status="processing")
    log(c, u["id"], "job.retry", key)
    return {"id": key}


@api.get("/versions/{key}/preview")
def preview(key: str, c=DB, u=U):
    version(c, u, key)
    return allrows(
        c,
        select(chunks.c.seq, chunks.c.heading, chunks.c.page, chunks.c.body)
        .where(chunks.c.version == key)
        .order_by(chunks.c.seq),
    )


class Release(Payload):
    expected_active_id: str | None
    reason: str = Field(min_length=1, max_length=200)


@api.post("/versions/{key}/publish")
@api.post("/versions/{key}/withdraw")
def release(key: str, p: Release, req: Request, c=DB, u=U):
    lock(c)
    v, doc = version(c, u, key)
    publish = req.url.path.endswith("publish")
    old = doc["active"]
    check(old == p.expected_active_id, "其他管理员已变更版本，请刷新", 409)
    check(
        (publish and v["status"] in ["ready", "withdrawn"])
        or (not publish and old == key),
        "版本状态不允许此操作",
        409,
    )
    if publish:
        check(
            c.scalar(select(chunks.c.id).where(chunks.c.version == key).limit(1)),
            "缺少索引",
            409,
        )
    if old:
        edit(c, versions, old, status="withdrawn")
    if publish:
        edit(c, versions, key, status="published", published=now())
    edit(c, docs, doc["id"], active=key if publish else None)
    edit(c, kb, doc["kb"], revision=kb.c.revision + 1)
    log(c, u["id"], "publish" if publish else "withdraw", key, p.reason)
    return {"active": key if publish else None}


class Conversation(Payload):
    title: str = Field(min_length=1, max_length=120)
    kb_ids: list[str] = Field(min_length=1, max_length=32)


class Ask(Payload):
    allow_cloud: bool = False
    question: str = Field(min_length=1, max_length=600)
    client_request_id: str = Field(min_length=8, max_length=80)
    kb_ids: list[str] | None = None


def conversation(c, u, key):
    a = by(c, convs, key)
    check(
        a
        and not a["deleted"]
        and a["owner"] == u["id"]
        and set(a["scope"]) <= access(c, u["id"]).keys()
    )
    return a


def own(c, u, key):
    r = by(c, runs, key)
    check(r)
    conversation(c, u, r["conv"])
    return r


def view(c, r):
    if not worker.current(c, r["id"]):
        return dict(
            id=r["id"],
            question=r["question"],
            status="stale",
            state="done",
            answer="原文已更新或停用，请重新提问。",
            sources=[],
        )
    sources = allrows(
        c,
        select(
            cites.c.id,
            cites.c.ordinal,
            chunks.c.heading,
            chunks.c.page,
            versions.c.label,
            docs.c.title,
        )
        .select_from(
            cites.join(chunks).join(versions).join(docs, docs.c.active == versions.c.id)
        )
        .where(cites.c.run == r["id"])
        .order_by(cites.c.ordinal),
    )
    return {
        **{
            k: r[k]
            for k in [
                "id",
                "question",
                "answer",
                "state",
                "status",
                "trace",
                "ms",
                "usage",
                "created",
            ]
        },
        "sources": sources,
    }


@api.get("/conversations")
def conversations(c=DB, u=U):
    libs = access(c, u["id"])
    return [
        a
        for a in allrows(
            c,
            select(convs)
            .where(convs.c.owner == u["id"], convs.c.deleted == False)
            .order_by(convs.c.created.desc()),
        )
        if set(a["scope"]) <= libs.keys()
    ]


@api.post("/conversations", status_code=201)
def start_chat(p: Conversation, c=DB, u=U):
    check(set(p.kb_ids) <= access(c, u["id"]).keys())
    return {"id": add(c, convs, title=p.title, owner=u["id"], scope=p.kb_ids)}


@api.delete("/conversations/{key}", status_code=204)
def remove(key: str, c=DB, u=U):
    lock(c)
    conversation(c, u, key)
    edit(c, convs, key, deleted=True, title="已删除")
    c.execute(
        update(runs)
        .where(runs.c.conv == key)
        .values(state="cancelled", question="", query=None, answer=None, trace=None)
    )
    c.execute(
        update(feedback)
        .where(feedback.c.run.in_(select(runs.c.id).where(runs.c.conv == key)))
        .values(note="", resolution="", status="removed")
    )


@api.get("/conversations/{key}/messages")
def history(key: str, c=DB, u=U):
    conversation(c, u, key)
    return [
        view(c, r)
        for r in allrows(
            c,
            select(runs).where(runs.c.conv == key).order_by(runs.c.created, runs.c.id),
        )
    ]


@api.post("/conversations/{key}/runs", status_code=202)
def ask(key: str, p: Ask, c=DB, u=U):
    lock(c)
    chat = conversation(c, u, key)
    check(
        p.kb_ids is None or set(p.kb_ids) == set(chat["scope"]),
        "切换知识库请新建会话",
        409,
    )
    old = one(
        c, select(runs).where(runs.c.conv == key, runs.c.request == p.client_request_id)
    )
    if old:
        check(old["question"] == p.question, "请求标识冲突", 409)
        rid = old["id"]
    else:
        busy = runs.c.state.in_(["queued", "running"])
        check(
            not one(c, select(runs.c.id).where(busy, runs.c.conv == key)),
            "请等待本轮结束",
            409,
        )
        check(
            c.scalar(
                select(func.count()).select_from(runs).where(runs.c.state == "queued")
            )
            < int(os.getenv("MAX_QUEUE", "8")),
            "队列已满",
            429,
        )
        rid = add(
            c,
            runs,
            id=str(uuid7()),
            conv=key,
            status="cloud_requested" if p.allow_cloud else "local_requested",
            question=p.question,
            request=p.client_request_id,
            state="queued",
        )
    return {"run_id": rid, "events": f"/api/v1/runs/{rid}/events"}


@api.get("/runs/{key}")
def run_view(key: str, c=DB, u=U):
    return view(c, own(c, u, key))


@api.post("/runs/{key}/cancel", status_code=202)
def cancel(key: str, c=DB, u=U):
    lock(c)
    r = own(c, u, key)
    if r["state"] in ["queued", "running"]:
        edit(c, runs, key, state="cancelled")
    return {"id": key}


@api.get("/runs/{key}/events")
async def events(key: str, req: Request, u=U):
    token = req.cookies["em"]
    last = req.headers.get("last-event-id", "0")
    pos = int(last) if last.isdigit() and len(last) < 6 else 0

    def read():
        with engine.connect() as c:
            who = identity(c, token)
            check(who)
            return view(c, own(c, who, key))

    async def feed():
        seen = pos
        for _ in range(600):
            try:
                r = await asyncio.to_thread(read)
            except HTTPException:
                yield "event: denied\ndata: {}\n\n"
                return
            state = r["state"]
            n = {"queued": 1, "running": 2}.get(state, 3)
            if n > seen:
                yield f"id: {n}\nevent: {state}\ndata: {json.dumps(r, ensure_ascii=False)}\n\n"
                seen = n
            if n == 3 or await req.is_disconnected():
                return
            await asyncio.sleep(0.4)

    return StreamingResponse(
        feed(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )


@api.get("/citations/{key}")
def cite(key: str, c=DB, u=U):
    item = by(c, cites, key)
    check(item)
    own(c, u, item["run"])
    check(worker.current(c, item["run"]), "原文已更新", 409)
    return one(
        c,
        select(
            chunks.c.heading,
            chunks.c.page,
            chunks.c.body,
            docs.c.title,
            versions.c.label,
        )
        .select_from(chunks.join(versions).join(docs, docs.c.active == versions.c.id))
        .where(chunks.c.id == item["chunk"]),
    )


class Note(Payload):
    run_id: str
    note: str = Field(min_length=1, max_length=600)


class Resolution(Payload):
    resolution: str = Field(min_length=1, max_length=500)


@api.post("/feedback/drafts", status_code=201)
def draft(p: Note, c=DB, u=U):
    check(own(c, u, p.run_id)["state"] == "done")
    return {
        "id": add(
            c,
            feedback,
            run=p.run_id,
            owner=u["id"],
            note=p.note,
            status="draft",
            expires=now() + 600,
        )
    }


@api.post("/feedback/drafts/{key}/confirm", status_code=201)
def confirm(key: str, c=DB, u=U):
    lock(c)
    f = by(c, feedback, key)
    check(f and f["owner"] == u["id"])
    own(c, u, f["run"])
    if f["status"] == "draft":
        check(f["expires"] > now(), "草稿已过期", 409)
        edit(c, feedback, key, status="open")
        log(c, u["id"], "feedback.create", key)
    return {"id": key}


@api.get("/feedback")
def listing(c=DB, u=U):
    a = access(c, u["id"])
    items = allrows(
        c,
        select(feedback, convs.c.scope, runs.c.question, runs.c.answer)
        .select_from(feedback.join(runs).join(convs))
        .where(feedback.c.status.in_(["open", "resolved"]))
        .order_by(feedback.c.created.desc()),
    )
    out = []
    for item in items:
        if not set(item["scope"]) <= a.keys():
            continue
        item["manage"] = all(a[k]["manage"] for k in item["scope"])
        if not worker.current(c, item["run"]):
            item["answer"] = "依据已更新"
        if item["manage"] or item["owner"] == u["id"]:
            out.append(item)
    return out


@api.patch("/feedback/{key}")
def resolve(key: str, p: Resolution, c=DB, u=U):
    check(any(f["manage"] and f["id"] == key for f in listing(c, u)))
    edit(c, feedback, key, status="resolved", resolution=p.resolution)
    log(c, u["id"], "feedback.resolve", key)
    return {"ok": True}


@api.get("/admin/audit")
def audits(c=DB, u=U):
    admin(u)
    return allrows(c, select(audit).order_by(audit.c.created.desc()).limit(150))


@api.get("/admin/metrics")
def metrics(c=DB, u=U):
    admin(u)
    use = allrows(
        c,
        select(calls.c.usage, calls.c.status).where(
            calls.c.created >= now() // 86400 * 86400
        ),
    )
    return dict(
        calls=len(use),
        tokens=sum((r["usage"] or {}).get("total_tokens", 0) for r in use),
        errors=sum(r["status"] != "200" for r in use),
        avg_ms=c.scalar(select(func.avg(runs.c.ms))) or 0,
        limit=int(os.getenv("DAILY_CALL_LIMIT", "100")),
    )


app.include_router(api)
if Path("frontend/dist/index.html").exists():
    app.mount("/", StaticFiles(directory="frontend/dist", html=True), name="ui")
