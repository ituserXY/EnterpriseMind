"""EnterpriseMind persistence. SQLite for local use, PostgreSQL for deployment."""

import hashlib, os, time, uuid, secrets
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import (
    Table,
    Column as C,
    String as S,
    Text,
    Integer as I,
    Boolean as B,
    JSON,
    ForeignKey,
    UniqueConstraint as Unique,
    LargeBinary,
    MetaData,
    create_engine,
    select,
    update,
    insert,
    event,
    text,
    Index,
)
from pgvector.sqlalchemy import Vector
from argon2 import PasswordHasher

load_dotenv(override=False)
prod = os.getenv("APP_ENV") == "production"
url = os.getenv("DATABASE_URL", "sqlite:///data/enterprise.sqlite")
if prod and not url.startswith("postgresql+psycopg://"):
    raise RuntimeError("Production needs PostgreSQL")
pg = url.startswith("postgresql")
if not pg:
    Path("data").mkdir(exist_ok=True)
engine = create_engine(
    url,
    pool_pre_ping=True,
    hide_parameters=True,
    **({} if pg else dict(connect_args={"check_same_thread": False, "timeout": 20})),
)
if not pg:

    @event.listens_for(engine, "connect")
    def sqlite_settings(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")


m = MetaData()
ph = PasswordHasher()


def now():
    return int(time.time())


def uid():
    return str(uuid.uuid4())


def digest(s):
    return hashlib.sha256(s if isinstance(s, bytes) else s.encode()).hexdigest()


def tbl(name, *cols):
    return Table(
        name,
        m,
        C("id", S(36), primary_key=True, default=uid),
        C("created", I, nullable=False, default=now),
        *cols,
    )


def ref(key, table, nullable=False):
    return C(key, S(36), ForeignKey(table + ".id"), nullable=nullable, index=True)


users = tbl(
    "users",
    C("login", S(64), unique=True),
    C("password", Text),
    C("admin", B, default=False),
    C("enabled", B, default=True),
    C("department", S(80)),
)
sessions = tbl(
    "sessions",
    ref("owner", "users"),
    C("token", S(64), unique=True),
    C("csrf", S(96)),
    C("expires", I),
)
kb = tbl(
    "knowledge_bases",
    C("name", S(100), unique=True),
    C("revision", I, default=1),
    C("cloud", B, default=False),
)
grants = tbl(
    "grants",
    ref("kb", "knowledge_bases"),
    ref("user", "users"),
    C("manage", B, default=False),
    Unique("kb", "user"),
)
docs = tbl(
    "documents",
    ref("kb", "knowledge_bases"),
    C("code", S(64)),
    C("title", S(150)),
    C("active", S(36)),
    Unique("kb", "code"),
)
versions = tbl(
    "versions",
    ref("doc", "documents"),
    C("label", S(64)),
    C("local_only", B, default=True),
    C("sha", S(64)),
    C("fmt", S(10)),
    C("status", S(20)),
    C("published", I),
    Unique("doc", "label"),
)
files = tbl(
    "originals", ref("version", "versions"), C("source", LargeBinary), Unique("version")
)
jobs = tbl(
    "jobs",
    ref("version", "versions"),
    C("state", S(24)),
    C("attempts", I, default=0),
    C("lease", I, default=0),
    C("worker", S(36)),
    C("error", S(128)),
    Unique("version"),
)
chunks = tbl(
    "chunks",
    ref("version", "versions"),
    C("seq", I),
    C("heading", Text),
    C("page", I),
    C("body", Text),
    C("terms", Text),
    C("encoder", S(64)),
    C("embedding", Vector(512).with_variant(JSON, "sqlite")),
    Unique("version", "seq"),
)
convs = tbl(
    "conversations",
    ref("owner", "users"),
    C("title", S(120)),
    C("scope", JSON),
    C("deleted", B, default=False),
)
runs = tbl(
    "runs",
    ref("conv", "conversations"),
    C("request", S(80)),
    C("question", Text),
    C("query", Text),
    C("state", S(24)),
    C("status", S(32)),
    C("answer", Text),
    C("trace", JSON),
    C("usage", JSON),
    C("ms", I),
    C("worker", S(36)),
    C("lease", I, default=0),
    Unique("conv", "request"),
)
cites = tbl(
    "citations",
    ref("run", "runs"),
    ref("chunk", "chunks"),
    C("ordinal", I),
    Unique("run", "ordinal"),
)
feedback = tbl(
    "feedback",
    ref("run", "runs"),
    ref("owner", "users"),
    C("note", Text),
    C("status", S(20)),
    C("resolution", Text),
    C("expires", I),
)
audit = tbl(
    "audit_events",
    C("actor", S(64)),
    C("action", S(64)),
    C("target", S(128)),
    C("detail", Text),
)
calls = tbl(
    "model_calls",
    ref("run", "runs"),
    C("model", S(80)),
    C("status", S(40)),
    C("usage", JSON),
    C("provider_id", S(150)),
)
locks = tbl("queue_locks", C("name", S(32), unique=True))
Index("run_queue", runs.c.state, runs.c.created)
Index("job_queue", jobs.c.state, jobs.c.lease)
Index("audit_time", audit.c.created)


def one(c, q):
    return c.execute(q).mappings().first()


def allrows(c, q):
    return [dict(r) for r in c.execute(q).mappings()]


def by(c, t, id):
    return one(c, select(t).where(t.c.id == id))


def add(c, t, **kw):
    k = kw.pop("id", uid())
    c.execute(insert(t).values(id=k, **kw))
    return k


def edit(c, t, k, **kw):
    return c.execute(update(t).where(t.c.id == k).values(**kw))


def log(c, actor, action, target="", detail=""):
    add(c, audit, actor=actor, action=action, target=target, detail=detail)


def lock(c, name="queue"):
    c.execute(update(locks).where(locks.c.name == name).values(name=name))


def access(c, user):
    return {
        x["id"]: x
        for x in allrows(
            c,
            select(kb, grants.c.manage)
            .select_from(kb.join(grants).join(users))
            .where(grants.c.user == user, users.c.enabled.is_(True)),
        )
    }


def init_schema(c):
    if pg:
        c.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    m.create_all(c)
    if pg:
        c.execute(
            text(
                "CREATE INDEX IF NOT EXISTS chunk_words ON chunks USING gin(to_tsvector('simple',terms))"
            )
        )
    for name in ("queue", "budget"):
        if not one(c, select(locks).where(locks.c.name == name)):
            add(c, locks, name=name)


def create_user(c, login, password, admin=False, department=""):
    if len(password) < 12:
        raise ValueError("密码至少 12 位")
    return add(
        c,
        users,
        login=login,
        password=ph.hash(password),
        admin=admin,
        department=department,
    )


def bootstrap():
    with engine.begin() as c:
        if not one(c, select(users)):
            password = os.getenv("ADMIN_PASSWORD")
            if not password:
                if prod:
                    raise RuntimeError("Set ADMIN_PASSWORD before initialization")
                password = secrets.token_urlsafe(16)
                Path("data/first-login.txt").write_text(
                    "admin\n" + password, encoding="utf8"
                )
            create_user(c, "admin", password, True, "管理")
