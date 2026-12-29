"""One opt-in paid synthetic request. Never reads the knowledge base."""

import os, sys, httpx
from dotenv import load_dotenv

load_dotenv()
key = os.getenv("DASHSCOPE_API_KEY")
if not key or "--send" not in sys.argv:
    raise SystemExit(
        "Set DASHSCOPE_API_KEY and pass --send to make one paid test call."
    )
url = "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"
if os.getenv("QWEN_BASE_URL", url) != url:
    raise SystemExit("This smoke check is for Beijing only")
r = httpx.post(
    url + "/chat/completions",
    headers={"Authorization": "Bearer " + key},
    json={
        "model": os.getenv("QWEN_MODEL", "qwen3.8-flash"),
        "messages": [
            {
                "role": "user",
                "content": "模拟资料[1] 每晚500元。请复述此金额并以[1]标注。",
            }
        ],
    },
    timeout=60,
    trust_env=False,
)
if r.status_code != 200:
    raise SystemExit(f"HTTP {r.status_code}")
result = r.json()
s = result["choices"][0]["message"]["content"]
print(
    "Amount and citation present:",
    "500" in s and "[1]" in s,
    "tokens:",
    result.get("usage", {}).get("total_tokens"),
)
