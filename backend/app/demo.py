"""Explicit opt-in synthetic records, no shared password."""

from .db import (
    engine,
    users,
    one,
    select,
    create_user,
    add,
    grants,
    kb,
    docs,
    versions,
    files,
    digest,
    edit,
    jobs,
    prod,
    Path,
    secrets,
)
from .worker import tick

samples = [
    (
        "差旅住宿标准",
        "差旅报销",
        """# 上海住宿
上海出差住宿，普通员工每人每晚500元，部门负责人每人每晚650元。
# 杭州住宿
杭州出差住宿，普通员工每人每晚400元，部门负责人每人每晚550元。""",
    ),
    (
        "报销材料清单",
        "差旅报销",
        """# 差旅报销材料
报销材料包括出差审批单、住宿发票和付款凭证。返程后15天内提交。""",
    ),
    (
        "特殊费用审批",
        "差旅报销",
        """# 住宿超标审批
住宿超标需事前提交书面说明，由部门负责人和财务总监共同审批。""",
    ),
    (
        "VPN 申请手册",
        "办公支持",
        """# VPN 申请
在服务台申请 VPN 权限，填写设备编号和用途，由直属主管审批。""",
    ),
    (
        "VPN 故障排查",
        "办公支持",
        """# VPN 故障排障
VPN 无法连接时先核对系统时间，切换网络后重新登录。仍有故障请联系服务台。""",
    ),
    (
        "自助服务指南",
        "办公支持",
        """# 账号密码重置
忘记密码时在统一身份门户选择找回密码，使用已绑定的手机完成身份核验。
# 打印机
打印机缺纸或卡纸时请联系前台，注明工位和设备编号。""",
    ),
    (
        "内部维护规程",
        "IT 内部",
        """# 运维交接
服务器内部维护需要两人复核，记录工单编号和维护窗口。""",
    ),
]


def seed():
    if prod:
        raise RuntimeError("No demo data in production")
    with engine.begin() as c:
        admin = one(c, select(users).where(users.c.login == "admin"))
        if not admin or one(c, select(kb)):
            raise RuntimeError("Requires a new local database")
        accounts = {}
        for login in ["employee", "it"]:
            secret = secrets.token_urlsafe(15)
            accounts[login] = (create_user(c, login, secret, False, login), secret)
        libs = {}
        for name in ["差旅报销", "办公支持", "IT 内部"]:
            lib = libs[name] = add(c, kb, name=name)
            add(c, grants, kb=lib, user=admin["id"], manage=True)
            for login, (user, _) in accounts.items():
                if login == "it" or name != "IT 内部":
                    add(c, grants, kb=lib, user=user)
        for i, (title, name, body) in enumerate(samples):
            doc = add(c, docs, kb=libs[name], code=f"EM-{i + 1:03}", title=title)
            raw = body.encode()
            v = add(
                c,
                versions,
                doc=doc,
                label="V2" if not i else "V1",
                local_only=False,
                sha=digest(raw),
                fmt="md",
                status="processing",
            )
            add(c, files, version=v, source=raw)
            add(c, jobs, version=v, state="queued")
    while tick(jobs):
        pass
    import time

    for _ in range(200):
        with engine.connect() as c:
            if not one(c, select(jobs).where(jobs.c.state == "running")):
                break
        time.sleep(0.1)
    with engine.begin() as c:
        for v in c.execute(select(versions)).mappings().all():
            if v["status"] != "ready":
                raise RuntimeError("Sample ingestion failed")
            edit(c, docs, v["doc"], active=v["id"])
            edit(c, versions, v["id"], status="published")
    Path("data").mkdir(exist_ok=True)
    Path("data/demo-logins.txt").write_text(
        "\n".join(k + " " + v[1] for k, v in accounts.items()), encoding="utf8"
    )


if __name__ == "__main__":
    seed()
