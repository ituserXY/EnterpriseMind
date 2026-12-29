"""Only outbound model gateway. Never log prompts or credentials."""

import os, re, time, json
from urllib.parse import urlsplit
import httpx
from sqlalchemy import select, func
from .db import engine, now, add, edit, calls, lock

DEFAULT = "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"


class Unavailable(Exception):
    pass


def scrub(s):
    if re.search(
        r"(?i)(?:password|口令|密码|密钥|身份证|authorization|sk-[a-z0-9]{8}|https?://|[A-Za-z]:\\|机密|禁止外发)",
        s,
    ):
        raise Unavailable("外发策略拦截")
    return re.sub(
        r"[\w.+-]+@[\w.-]+|\b(?:\d{1,3}\.){3}\d{1,3}\b|\d{7,}[Xx]?", "[已隐藏]", s
    )


class Session:
    """Per-run budgets; even retries count against the daily and per-run limits."""

    def __init__(self, rid, permit):
        self.rid = rid
        self.permit = permit
        self.model = os.getenv("QWEN_MODEL", "qwen3.8-flash")
        self.deadline = time.monotonic() + 102
        self.usage = {
            "model": self.model,
            "calls": 0,
            "total_tokens": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "unknown": 0,
        }
        self.timings = []

    def request(self, stage, messages, tools=None):
        key = os.getenv("DASHSCOPE_API_KEY", "").strip()
        if not key:
            raise Unavailable("未配置千问密钥")
        url = os.getenv("QWEN_BASE_URL", DEFAULT).rstrip("/")
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not re.fullmatch(r"[a-z0-9-]+\.maas\.qianwenaiapi\.com", parsed.netloc)
            or parsed.path != "/compatible-mode/v1"
            or parsed.query
            or parsed.fragment
        ):
            raise Unavailable("平台地址无效")
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "enable_thinking": False,
            "temperature": 0.1,
            "max_tokens": 1300,
        }
        if tools:
            payload.update(
                tools=tools,
                tool_choice="required"
                if len(tools) > 1
                else {
                    "type": "function",
                    "function": {"name": tools[0]["function"]["name"]},
                },
            )
        else:
            payload.update(response_format={"type": "json_object"})
        for attempt in range(2):
            self.permit()
            remaining = self.deadline - time.monotonic()
            if self.usage["calls"] >= 6 or remaining < 2:
                raise Unavailable("本轮预算已用尽")
            with engine.begin() as c:
                lock(c, "budget")
                used = c.scalar(
                    select(func.count())
                    .select_from(calls)
                    .where(calls.c.created >= now() // 86400 * 86400)
                )
                if used >= int(os.getenv("DAILY_CALL_LIMIT", "100")):
                    raise Unavailable("调用预算已用尽")
                call = add(c, calls, run=self.rid, model=self.model, status="pending")
            status = "failed"
            usage = {}
            upstream = ""
            start = time.monotonic()
            self.usage["calls"] += 1
            try:
                res = httpx.post(
                    url + "/chat/completions",
                    json=payload,
                    headers={"Authorization": "Bearer " + key},
                    timeout=min(
                        float(os.getenv("QWEN_TIMEOUT_SECONDS", "45")), remaining, 50
                    ),
                    follow_redirects=False,
                    trust_env=False,
                )
                status = str(res.status_code)
                if res.status_code == 429:
                    delay = res.headers.get("retry-after", "1")
                    if (
                        not attempt
                        and delay.isdigit()
                        and int(delay) <= 4
                        and not re.search("quota|balance", res.text, re.I)
                    ):
                        time.sleep(int(delay))
                        continue
                    raise Unavailable("平台限流或额度不足")
                if res.status_code != 200:
                    raise Unavailable("千问服务异常 " + status)
                data = res.json()
                usage = {
                    k: v
                    for k, v in (data.get("usage") or {}).items()
                    if k in ("prompt_tokens", "completion_tokens", "total_tokens")
                    and type(v) is int
                }
                upstream = str(data.get("id", ""))[:120]
                message = data["choices"][0]["message"]
                if not isinstance(message, dict):
                    raise ValueError()
                self.permit()
                return message
            except (
                httpx.HTTPError,
                ValueError,
                KeyError,
                IndexError,
                TypeError,
                AttributeError,
            ) as e:
                status = "invalid_response"
                raise Unavailable("千问连接或返回异常") from e
            finally:
                for k, v in usage.items():
                    self.usage[k] += v
                if "total_tokens" not in usage:
                    self.usage["unknown"] += 1
                self.timings.append(
                    f"{stage} · HTTP {status} · {round(1000 * (time.monotonic() - start))} ms"
                )
                with engine.begin() as c:
                    edit(
                        c, calls, call, status=status, usage=usage, provider_id=upstream
                    )


def generate(query, rows, rid, permit):
    """Single-request interface retained for adapter diagnostics."""
    session = Session(rid, permit)
    result = session.request(
        "诊断",
        [
            {
                "role": "user",
                "content": "只根据材料返回 JSON："
                + json.dumps(
                    [scrub(query), [scrub(r["body"]) for r in rows]], ensure_ascii=False
                ),
            }
        ],
    )
    return result.get("content", ""), session.usage


def verified(answer, rows):
    if not answer.strip():
        return False
    for sentence in re.split(r"(?<=[。！？])\s*|\n", answer):
        if not sentence.strip():
            continue
        ids = re.findall(r"\[(\d+)\]", sentence)
        if not ids or any(not 1 <= int(i) <= len(rows) for i in ids):
            return False
        source = " ".join(rows[int(i) - 1]["body"] for i in ids)
        nums = re.findall(
            r"-?\d+(?:\.\d+)?(?:元|天|晚|小时|%|人)?",
            re.sub(r"\[\d+\]|\s+", "", sentence),
        )
        if any(
            not re.search(
                r"(?<![\d.-])" + re.escape(n) + r"(?!\d|\.\d)",
                re.sub(r"\s+", "", source),
            )
            for n in nums
        ):
            return False
    return True
