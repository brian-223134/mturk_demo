"""OpenRouter chat calls with a disk cache (re-runs are free and resumable) and a cost log."""
import hashlib
import json
import os
import random
import threading
import time
from datetime import datetime, timezone

import httpx

from .common import BUDGET_USD, RUNS, append_jsonl, env

URL = "https://openrouter.ai/api/v1/chat/completions"
CACHE = RUNS / "cache"
USAGE_LOG = RUNS / "usage.jsonl"
_lock = threading.Lock()
_client = None
_spent = None          # running total of usage.jsonl, loaded once


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


class CutOutput(LLMError):
    """The answer hit max_tokens. The same request gives the same answer, so it is not retried here."""


def client():
    global _client
    if _client is None:
        _client = httpx.Client(timeout=httpx.Timeout(300.0, connect=20.0),
                               limits=httpx.Limits(max_connections=64, max_keepalive_connections=32))
    return _client


def cache_path(body):
    key = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return CACHE / key[:2] / f"{key}.json"


def chat(messages, settings, tag, retries=6):
    """Return (content, meta). meta: usage, provider, cached."""
    body = {**settings, "messages": messages}
    path = cache_path(body)
    if path.exists():
        try:
            saved = json.loads(path.read_text())
            return saved["content"], {**saved["meta"], "cached": True, "logprobs": saved.get("logprobs")}
        except (ValueError, KeyError):
            pass                       # half-written by another thread: ask again
    if total_spent() >= BUDGET_USD:
        raise BudgetExceeded(f"budget ${BUDGET_USD:.2f} reached (spent ${total_spent():.2f})")
    headers = {"Authorization": f"Bearer {env('OPENROUTER_KEY')}", "Content-Type": "application/json",
               "X-Title": "skillbook-poc"}
    last = None
    for attempt in range(retries):
        try:
            r = client().post(URL, headers=headers, json=body)
            if r.status_code in (408, 429) or r.status_code >= 500:
                raise LLMError(f"HTTP {r.status_code}: {r.text[:200]}")
            if r.status_code != 200:
                raise LLMError(f"HTTP {r.status_code}: {r.text[:400]}")   # not retried below
            data = r.json()
            if "error" in data:
                raise LLMError(f"error: {str(data['error'])[:300]}")
            choice = data["choices"][0]
            content = (choice.get("message") or {}).get("content") or ""
            usage = data.get("usage") or {}
            details = usage.get("completion_tokens_details") or {}
            meta = {"usage": {**{k: usage.get(k) for k in ("prompt_tokens", "completion_tokens", "cost")},
                              "reasoning_tokens": details.get("reasoning_tokens"),
                              "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens")},
                    "provider": data.get("provider"), "finish": choice.get("finish_reason")}
            logprobs = (choice.get("logprobs") or {}).get("content")
            log_usage(tag, meta)
            if choice.get("finish_reason") == "length":
                raise CutOutput(f"{tag}: cut output (finish=length)")
            if not content.strip():
                raise LLMError(f"empty output (finish={choice.get('finish_reason')})")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps({"content": content, "meta": meta, "logprobs": logprobs}, ensure_ascii=False))
            os.replace(tmp, path)          # atomic: readers never see a half-written file
            return content, {**meta, "cached": False, "logprobs": logprobs}
        except (httpx.HTTPError, LLMError, ValueError, KeyError, IndexError) as e:
            last = e
            if isinstance(e, LLMError) and str(e).startswith("HTTP 4") and not str(e).startswith(("HTTP 408", "HTTP 429")):
                break
            time.sleep(min(60, 2 ** attempt + random.random() * 2))
    raise LLMError(f"{tag}: {last}")


def log_usage(tag, meta):
    global _spent
    row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "tag": tag, **meta["usage"],
           "provider": meta.get("provider")}
    with _lock:
        total_spent()
        _spent += row.get("cost") or 0.0
        append_jsonl(USAGE_LOG, row)


def total_spent():
    global _spent
    if _spent is None:
        _spent = spent()
    return _spent


def parse_json(content):
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("no JSON object in the reply")
    return json.loads(text[start:end + 1])


def spent(prefix=""):
    if not USAGE_LOG.exists():
        return 0.0
    total = 0.0
    for line in USAGE_LOG.read_text().splitlines():
        row = json.loads(line)
        if row["tag"].startswith(prefix):
            total += row.get("cost") or 0.0
    return total
