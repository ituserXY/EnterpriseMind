"""CI-only HTTPS check. Uses temporary certificates and an empty Compose database."""

import os, time, httpx, ssl

ctx = ssl.create_default_context(cafile="deploy/tls/fullchain.pem")
c = httpx.Client(
    base_url="https://localhost:8443/api/v1/",
    verify=ctx,
    headers={"X-EM-Client": "web"},
    trust_env=False,
)


def call(method, path, **kwargs):
    r = c.request(method, path, **kwargs)
    if not r.is_success:
        raise RuntimeError(f"{path} -> {r.status_code}")
    return r.json()


u = call(
    "POST",
    "sessions",
    json={"login": "admin", "password": os.environ["ADMIN_PASSWORD"]},
)
c.headers["X-CSRF-Token"] = u["csrf"]
lib = call("POST", "knowledge-bases", json={"name": "Smoke"})["id"]
call(
    "PUT",
    f"knowledge-bases/{lib}/grants",
    json={"revision": 1, "members": {u["id"]: True}},
)
doc = call(
    "POST", f"knowledge-bases/{lib}/documents", json={"code": "TEST", "title": "Travel"}
)["id"]
v = call(
    "POST",
    f"documents/{doc}/versions",
    data={"label": "A"},
    files={"file": ("test.md", "上海住宿每晚500元".encode())},
)
for _ in range(60):
    j = call("GET", "jobs/" + v["job_id"])
    if j["state"] == "done":
        break
    time.sleep(1)
else:
    raise RuntimeError("worker failed")
call(
    "POST",
    "versions/" + v["version_id"] + "/publish",
    json={"expected_active_id": None, "reason": "CI"},
)
conv = call("POST", "conversations", json={"title": "Test", "kb_ids": [lib]})["id"]
r = call(
    "POST",
    f"conversations/{conv}/runs",
    json={"question": "上海住宿", "client_request_id": "test-ci-run"},
)
for _ in range(60):
    result = call("GET", "runs/" + r["run_id"])
    if result["state"] == "done":
        break
    time.sleep(1)
assert "500元" in result["answer"] and result["sources"]
print("TLS, session, upload, worker, publish, retrieval and citations passed.")
