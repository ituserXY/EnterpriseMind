from pathlib import Path
import json
import os, secrets, time, uuid
import pytest
from fastapi.testclient import TestClient
from backend.app import db as d
from backend.app.main import app
from backend.app import demo, provider, worker, retrieval


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    import sqlalchemy

    root = tmp_path_factory.mktemp("workflows")
    old = os.getcwd()
    old_root = retrieval.root
    retrieval.root = old_root.resolve()
    os.chdir(root)
    backup = d.engine
    test_url = os.getenv(
        "TEST_DATABASE_URL", f"sqlite:///{root.as_posix()}/test.sqlite"
    )
    test_engine = sqlalchemy.create_engine(
        test_url,
        **(
            {
                "pool_size": 1,
                "max_overflow": 0,
                "connect_args": {"prepare_threshold": None},
            }
            if os.getenv("PGLITE_TEST")
            else {}
        ),
    )
    assert d.pg == test_url.startswith("postgresql")
    from backend.app import main, agent

    modules = [d, main, agent, provider, worker, demo]
    for mod in modules:
        mod.engine = test_engine
    os.environ["DASHSCOPE_API_KEY"] = ""
    os.environ["ADMIN_PASSWORD"] = secrets.token_urlsafe(20)
    with test_engine.connect() as c:
        if (
            c.scalar(sqlalchemy.text("SELECT 1 FROM users LIMIT 1"))
            if sqlalchemy.inspect(c).has_table("users")
            else False
        ):
            raise RuntimeError("Use an empty TEST_DATABASE_URL")
    with TestClient(app, headers={"X-EM-Client": "web"}) as a:
        demo.seed()
        signin(a, "admin", os.environ["ADMIN_PASSWORD"])
        b = TestClient(app, headers={"X-EM-Client": "web"})
        login, pwd = Path("data/demo-logins.txt").read_text().splitlines()[0].split()
        signin(b, login, pwd)
        yield a, b
        b.close()
    test_engine.dispose()
    for mod in modules:
        mod.engine = backup
    retrieval.root = old_root
    os.chdir(old)


prefix = "/api/v1"


def signin(c, l, p):
    r = c.post(prefix + "/sessions", json={"login": l, "password": p})
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = r.json()["csrf"]


def get(c, path):
    r = c.get(prefix + path)
    assert r.is_success, r.text
    return r.json()


def post(c, path, **p):
    r = c.post(prefix + path, json=p)
    assert r.is_success, r.text
    return r.json()


def wait(c, path):
    for i in range(120):
        obj = get(c, path)
        if obj["state"] not in ["running", "queued"]:
            return obj
        time.sleep(0.1)
    raise TimeoutError(path)


def conversation(c, scope=None):
    return post(
        c,
        "/conversations",
        title="test",
        kb_ids=scope or [k["id"] for k in get(c, "/knowledge-bases")],
    )["id"]


def query(c, k, q):
    params = {
        "question": q,
        "allow_cloud": True,
        "client_request_id": str(uuid.uuid4()),
    }
    path = f"/conversations/{k}/runs"
    r = post(c, path, **params)
    assert post(c, path, **params) == r
    result = wait(c, "/runs/" + r["run_id"])
    assert result["state"] == "done", result
    return result


def test_rag_and_access(env):
    a, b = env
    assert len(get(a, "/knowledge-bases")) == 3 and len(get(b, "/knowledge-bases")) == 2
    assert b.get(prefix + "/users").status_code == 403
    k = conversation(b)
    m = query(b, k, "普通员工去上海住宿多少钱")
    assert "500元" in m["answer"] and m["sources"]
    ref = "/citations/" + m["sources"][0]["id"]
    assert get(b, ref)["label"] == "V2"
    assert a.get(prefix + ref).status_code == 404
    assert "400元" in query(b, k, "那杭州呢")["answer"]
    assert query(b, conversation(b), "那杭州呢")["status"] == "need_clarification"
    assert query(b, k, "宠物托运能报销吗")["status"] == "no_evidence"
    assert "event: done" in b.get(prefix + "/runs/" + m["id"] + "/events").text
    assert a.get(prefix + "/conversations/" + k + "/messages").status_code == 404
    assert (
        b.get(
            prefix + "/runs/" + m["id"] + "/events", headers={"Last-Event-ID": "3"}
        ).text
        == ""
    )
    assert (
        b.post(
            prefix + "/conversations",
            headers={"X-CSRF-Token": "bad"},
            json={"title": "test", "kb_ids": ["1"]},
        ).status_code
        == 403
    )
    assert len(get(b, "/conversations/" + k + "/messages")) == 3


def test_feedback(env):
    a, b = env
    m = query(b, conversation(b), "怎么申请VPN")
    f = post(b, "/feedback/drafts", run_id=m["id"], note="请补充申请链接")
    p = "/feedback/drafts/" + f["id"] + "/confirm"
    assert a.post(prefix + p).status_code == 404
    assert post(b, p) == post(b, p)
    assert len(get(a, "/feedback")) == 1
    assert a.patch(
        prefix + "/feedback/" + f["id"], json={"resolution": "已处理"}
    ).is_success
    assert get(b, "/feedback")[0]["status"] == "resolved"


def test_upload_publish(env):
    a, b = env
    lib = get(b, "/knowledge-bases")[0]["id"]
    key = post(
        a, "/knowledge-bases/" + lib + "/documents", code="TEST", title="停车办法"
    )["id"]
    path = prefix + "/documents/" + key + "/versions"

    def upload(label, body):
        r = a.post(
            path, data={"label": label}, files={"file": ("test.md", body.encode())}
        )
        assert r.status_code == 202, r.text
        j = r.json()
        return j["version_id"], wait(a, "/jobs/" + j["job_id"])["state"]

    v, s = upload("v1", "# 停车\n停车费用每天30元。")
    assert s == "done"
    assert get(a, "/documents/" + key + "/versions")[0]["count"] == 1
    assert "停车" in get(a, "/versions/" + v + "/preview")[0]["body"]
    post(a, "/versions/" + v + "/publish", expected_active_id=None, reason="first")
    k = conversation(b, [lib])
    r = query(b, k, "停车费用")
    assert "30元" in r["answer"]
    _, s = upload("v2", "  ")
    assert s == "failed"
    assert "30元" in query(b, k, "停车费用")["answer"]
    v3, _ = upload("v3", "停车费用每天40元。")
    p = "/versions/" + v3 + "/publish"
    assert (
        a.post(prefix + p, json={"expected_active_id": None, "reason": "x"}).status_code
        == 409
    )
    post(a, p, expected_active_id=v, reason="replace")
    assert get(b, "/runs/" + r["id"])["status"] == "stale"
    assert "40元" in query(b, k, "停车费用")["answer"]
    post(a, "/versions/" + v3 + "/withdraw", expected_active_id=v3, reason="withdraw")
    assert query(b, k, "停车费用")["status"] == "no_evidence"


def tool_message(name, **payload):
    return {
        "tool_calls": [
            {
                "id": "sample",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(payload, ensure_ascii=False),
                },
            }
        ]
    }


def test_policy_revocation_and_cloud(env, monkeypatch):
    a, b = env
    getlib = lambda: next(
        k for k in get(a, "/admin/libraries") if k["name"] == "差旅报销"
    )
    lib = getlib()
    k = conversation(b, [lib["id"]])
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-only")
    calls = []

    def fake(url, **args):
        calls.append(args["json"])
        if len(calls) == 1:
            msg = tool_message(
                "search_knowledge",
                intent="lookup",
                standalone="上海普通员工住宿",
                queries=["上海普通员工住宿"],
            )
        elif len(calls) == 2:
            msg = tool_message(
                "submit_answer",
                status="answered",
                claims=[
                    dict(
                        source=1,
                        text="上海住宿上限500元",
                        quote="普通员工每人每晚500元",
                    )
                ],
            )
        else:
            msg = {
                "content": json.dumps(
                    dict(
                        verdicts=[True], complete=True, conflict=False, missing_query=""
                    )
                )
            }
        return provider.httpx.Response(
            200,
            json={
                "id": "test-id",
                "choices": [{"message": msg}],
                "usage": {"total_tokens": 55},
            },
        )

    monkeypatch.setattr(provider.httpx, "post", fake)
    q = "上海普通员工住宿多少钱，联系13812345678"
    assert query(b, k, q)["status"] == "extract" and not calls
    assert a.patch(
        prefix + "/knowledge-bases/" + lib["id"] + "/cloud-policy",
        json=dict(revision=lib["revision"], cloud_allowed=True, reason="合成测试"),
    ).is_success
    result = query(b, k, q)
    assert result["status"] == "answered" and "13812345678" not in str(calls)
    assert get(a, "/admin/metrics")["tokens"] == 165
    monkeypatch.setenv("DAILY_CALL_LIMIT", "1")
    assert query(b, k, q)["status"] == "extract" and len(calls) == 3
    old = getlib()
    members = old["members"].copy()
    del members[get(b, "/me")["id"]]
    assert a.put(
        prefix + "/knowledge-bases/" + lib["id"] + "/grants",
        json=dict(revision=old["revision"], members=members),
    ).is_success
    assert b.get(prefix + "/runs/" + result["id"]).status_code == 404
    assert b.get(prefix + "/citations/" + result["sources"][0]["id"]).status_code == 404
    assert a.put(
        prefix + "/knowledge-bases/" + lib["id"] + "/grants",
        json=dict(revision=getlib()["revision"], members=old["members"]),
    ).is_success


def test_citation_checks():
    rows = [{"body": "每人每晚500元"}]
    assert not provider.verified("允许报销900元[1]", rows)
    assert not provider.verified("允许报销500元[2]", rows)
    assert provider.verified("上限500元[1]", rows)
    with pytest.raises(provider.Unavailable):
        provider.scrub("密码：示例")


def test_cancel_and_revoke_during_generation(env, monkeypatch):
    import threading

    a, b = env
    lib = next(k for k in get(a, "/admin/libraries") if k["name"] == "差旅报销")
    if not lib["cloud"]:
        a.patch(
            prefix + "/knowledge-bases/" + lib["id"] + "/cloud-policy",
            json=dict(revision=lib["revision"], cloud_allowed=True, reason="模拟调用"),
        )
    started = threading.Event()
    resume = threading.Event()

    def block(*args, **kw):
        started.set()
        resume.wait(6)
        return provider.httpx.Response(
            200, json={"choices": [{"message": {"content": "每晚500元[1]。"}}]}
        )

    monkeypatch.setenv("DASHSCOPE_API_KEY", "test")
    monkeypatch.setattr(provider.httpx, "post", block)
    k = conversation(b, [lib["id"]])

    def begin():
        rid = post(
            b,
            f"/conversations/{k}/runs",
            question="上海普通员工住宿多少钱",
            client_request_id=str(uuid.uuid4()),
            allow_cloud=True,
        )["run_id"]
        assert started.wait(8)
        return rid

    rid = begin()
    post(b, "/runs/" + rid + "/cancel")
    resume.set()
    assert get(b, "/runs/" + rid)["state"] == "cancelled"
    time.sleep(0.3)
    started.clear()
    resume.clear()
    rid = begin()
    lib = next(k for k in get(a, "/admin/libraries") if k["name"] == "差旅报销")
    assert a.patch(
        prefix + "/knowledge-bases/" + lib["id"] + "/cloud-policy",
        json=dict(revision=lib["revision"], cloud_allowed=False, reason="撤回审批"),
    ).is_success
    resume.set()
    result = wait(b, "/runs/" + rid)
    assert result["status"] == "extract" and "仅限内网" in str(result["trace"])


@pytest.mark.parametrize(
    "status,expected", [(401, 1), (403, 1), (429, 2), (503, 1), (504, 1)]
)
def test_provider_errors(env, monkeypatch, status, expected):
    a, b = env
    m = query(b, conversation(b), "申请VPN")
    requests = []

    def fail(*args, **kwargs):
        requests.append(1)
        return provider.httpx.Response(status, headers={"retry-after": "0"})

    monkeypatch.setenv("DASHSCOPE_API_KEY", "mock-secret")
    monkeypatch.setattr(provider.httpx, "post", fail)
    with pytest.raises(provider.Unavailable) as err:
        provider.generate("问题", [], m["id"], lambda: None)
    assert len(requests) == expected and "mock-secret" not in str(err.value)


def test_conflicting_policies(env):
    a, b = env
    lib = next(k["id"] for k in get(b, "/knowledge-bases") if k["name"] == "差旅报销")
    doc = post(
        a, f"/knowledge-bases/{lib}/documents", code="CONFLICT", title="另一份制度"
    )["id"]
    v = a.post(
        prefix + "/documents/" + doc + "/versions",
        data={"label": "v1"},
        files={
            "file": (
                "conflict.md",
                "# 上海住宿\n上海普通员工住宿每人每晚599元。".encode(),
            )
        },
    ).json()
    assert wait(a, "/jobs/" + v["job_id"])["state"] == "done"
    path = "/versions/" + v["version_id"]
    post(a, path + "/publish", expected_active_id=None, reason="测试冲突")
    m = query(b, conversation(b, [lib]), "上海普通员工住宿多少钱")
    assert m["status"] == "conflict" and len(m["sources"]) >= 2
    post(a, path + "/withdraw", expected_active_id=v["version_id"], reason="清理")


def test_pdf_and_invalid_input():
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    import io

    pdf = PdfWriter()
    page = pdf.add_blank_page(width=600, height=600)

    def obj(**values):
        return DictionaryObject({NameObject("/" + k): v for k, v in values.items()})

    font = obj(
        Type=NameObject("/Font"),
        Subtype=NameObject("/Type1"),
        BaseFont=NameObject("/Helvetica"),
    )
    page[NameObject("/Resources")] = obj(Font=obj(F1=font))
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 14 Tf 50 400 Td (Travel policy) Tj ET")
    page[NameObject("/Contents")] = stream
    buf = io.BytesIO()
    pdf.write(buf)
    result = retrieval.split(buf.getvalue(), "pdf")
    assert result[0]["page"] == 1 and "Travel policy" in result[0]["body"]
    with pytest.raises(ValueError):
        retrieval.split(b"\0\0", "md")


def test_bounds_and_numbers():
    from backend.app import tools

    for msg in [
        tool_message("delete_document", source=1),
        tool_message("read_context", source=0),
        tool_message("read_context", source=1, kb="other"),
        tool_message(
            "search_knowledge", intent="lookup", standalone="Q", queries=["a" * 181]
        ),
    ]:
        with pytest.raises(provider.Unavailable):
            tools.parse(msg, ["read_context", "search_knowledge"])
    for v in ["1.5元", "-1元", "11元"]:
        assert not provider.verified("共1元[1]", [{"body": v}])
    assert provider.verified("共1元[1]", [{"body": "共1 元"}])


def test_review_rejects_wrong_subject(env, monkeypatch):
    a, b = env
    lib = next(k for k in get(a, "/admin/libraries") if k["name"] == "差旅报销")
    k = conversation(b, [lib["id"]])
    assert a.patch(
        prefix + "/knowledge-bases/" + lib["id"] + "/cloud-policy",
        json=dict(revision=lib["revision"], cloud_allowed=True, reason="合成测试"),
    ).is_success
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-only")
    draft = tool_message(
        "submit_answer",
        status="answered",
        claims=[dict(source=1, text="船票上限500元", quote="普通员工每人每晚500元")],
    )
    reject = {
        "content": json.dumps(
            dict(verdicts=[False], complete=False, conflict=False, missing_query="")
        )
    }
    msgs = iter(
        [
            tool_message(
                "search_knowledge",
                intent="lookup",
                standalone="上海普通员工住宿",
                queries=["上海普通员工住宿"],
            ),
            tool_message("read_context", source=1),
            draft,
            reject,
            draft,
            reject,
        ]
    )

    def fake(url, **args):
        return provider.httpx.Response(
            200,
            json={"choices": [{"message": next(msgs)}], "usage": {"total_tokens": 8}},
        )

    monkeypatch.setattr(provider.httpx, "post", fake)
    r = query(b, k, "上海普通员工住宿多少钱")
    assert r["status"] == "extract" and "船票" not in r["answer"]
    assert r["usage"]["calls"] == 6 and r["usage"]["fallback"] == "存在无依据结论"
    assert r["usage"]["tools"][1]["name"] == "read_context"
