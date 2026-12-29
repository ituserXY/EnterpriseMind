"""Local loopback test against a disposable SQLite instance. No cloud traffic."""

import concurrent.futures, json, os, subprocess, sys, tempfile, time, statistics, uuid, socket
from pathlib import Path
import httpx

root = Path.cwd()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(
        os.environ,
        PYTHONPATH=str(root),
        APP_ENV="bench",
        ADMIN_PASSWORD=os.urandom(18).hex(),
        DASHSCOPE_API_KEY="",
        DATABASE_URL="sqlite:///" + Path(temp).as_posix() + "/bench.sqlite",
        EMBEDDING_DIR=str(root / "models/bge-small-zh-v1.5"),
        ENCODER="bge",
        MAX_QUEUE="8",
        MAX_ACTIVE_RUNS="2",
    )
    for module in ["backend.app.setup", "backend.app.demo"]:
        subprocess.run([sys.executable, "-m", module], cwd=temp, env=env, check=True)
    service = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.app.main:app",
            "--port",
            str(port),
            "--no-access-log",
        ],
        env=env,
        cwd=temp,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        c = httpx.Client(
            base_url=base + "/api/v1/",
            headers={"X-EM-Client": "web"},
            timeout=20,
            trust_env=False,
        )
        for _ in range(90):
            try:
                if c.get(base + "/health/ready").is_success:
                    break
            except httpx.ConnectError:
                pass
            time.sleep(0.3)
        c.headers["X-CSRF-Token"] = (
            c.post(
                "sessions", json={"login": "admin", "password": env["ADMIN_PASSWORD"]}
            )
            .raise_for_status()
            .json()["csrf"]
        )
        scope = [k["id"] for k in c.get("knowledge-bases").json()]

        def request(i):
            k = (
                c.post("conversations", json=dict(title="load", kb_ids=scope))
                .raise_for_status()
                .json()["id"]
            )
            t = time.monotonic()
            try:
                res = c.post(
                    f"conversations/{k}/runs",
                    json={
                        "question": "普通员工在上海住宿多少钱",
                        "client_request_id": str(uuid.uuid4()),
                    },
                )
                if res.status_code != 202:
                    return (str(res.status_code), None)
                done = c.get(base + res.json()["events"])
                return (
                    "done" if "500元" in done.text else "failed",
                    round((time.monotonic() - t) * 1000),
                )
            except httpx.HTTPError:
                return ("http_error", None)

        result = {"cold": request(0)}
        for n in [1, 3, 6]:
            with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
                rows = list(pool.map(request, range(30)))
            values = sorted(value for status, value in rows if status == "done")
            result[n] = {
                "n": 30,
                "success": len(values),
                "errors": [s for s, v in rows if s != "done"],
                "p50_success_ms": statistics.median(values) if values else None,
                "p95_success_ms": values[int(0.95 * len(values) + 0.999) - 1]
                if values
                else None,
            }
        print(result)
        (root / "evals/local-load.json").write_text(json.dumps(result, indent=2) + "\n")
    finally:
        service.terminate()
        service.wait()
