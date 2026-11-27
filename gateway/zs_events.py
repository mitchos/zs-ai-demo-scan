"""LiteLLM callback that records every request and its Zscaler AI Guard outcome
as JSON lines, so the guard-viz dashboard can draw the flow live."""
import json
import os
import re
import time
import uuid

from litellm.integrations.custom_logger import CustomLogger

EVENTS_FILE = os.environ.get("EVENTS_FILE", "/events/events.jsonl")
_DETECTORS = re.compile(r"blockingDetectors['\"]?\s*:\s*\[([^\]]*)\]")
_TXN = re.compile(r"transactionId['\"]?\s*:\s*['\"]([0-9a-f\-]+)")


def _write(evt: dict) -> None:
    evt.setdefault("id", str(uuid.uuid4()))
    evt.setdefault("ts", time.time())
    os.makedirs(os.path.dirname(EVENTS_FILE), exist_ok=True)
    with open(EVENTS_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(evt, default=str) + "\n")


def _last_user_text(kwargs) -> str:
    for msg in reversed(kwargs.get("messages") or []):
        if msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, list):
                content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
            return str(content)[:2000]
    return ""


def _client(kwargs) -> str | None:
    """The OpenAI "user" field the caller sent (e.g. "red-teaming" from rt-target)."""
    return (kwargs.get("user") or (kwargs.get("optional_params") or {}).get("user")
            or ((kwargs.get("litellm_params") or {}).get("metadata") or {}).get("user"))


def _tools(kwargs) -> list:
    names = []
    for t in (kwargs.get("optional_params") or {}).get("tools") or kwargs.get("tools") or []:
        fn = t.get("function", {}) if isinstance(t, dict) else {}
        if fn.get("name"):
            names.append(fn["name"])
    return names


class ZsEvents(CustomLogger):
    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        try:
            choice = response_obj.choices[0].message
            calls = [c.function.name for c in (choice.tool_calls or [])]
            _write({
                "type": "llm",
                "verdict": "ALLOW",
                "model": kwargs.get("model"),
                "user": (kwargs.get("litellm_params") or {}).get("metadata", {}).get("user_api_key_user_id") or kwargs.get("user"),
                "client": _client(kwargs),
                "prompt": _last_user_text(kwargs),
                "response": (choice.content or "")[:2000],
                "tool_calls": calls,
                "tools_offered": _tools(kwargs),
                "latency_ms": int((end_time - start_time).total_seconds() * 1000),
            })
        except Exception as exc:  # never break the request path
            _write({"type": "error", "where": "success_cb", "error": str(exc)})

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        err = str(kwargs.get("exception") or response_obj or "")
        # "Content blocked by Zscaler AI Guard" = policy block.
        # "Zscaler AI Guard Error" = guardrail unreachable/misconfigured (gateway fails CLOSED).
        if "Content blocked by Zscaler AI Guard" in err or "blockingDetectors" in err:
            verdict = "BLOCK"
        elif "Zscaler AI Guard Error" in err:
            verdict = "GUARD-ERROR"
        else:
            verdict = "ERROR"
        dets = _DETECTORS.search(err)
        txn = _TXN.search(err)
        _write({
            "type": "llm",
            "verdict": verdict,
            # pre_call blocks never reach the model, so there is no upstream response yet
            "stage": "response" if kwargs.get("original_response") else "prompt",
            "model": kwargs.get("model"),
            "client": _client(kwargs),
            "prompt": _last_user_text(kwargs),
            "detectors": [d.strip(" '\"") for d in dets.group(1).split(",")] if dets else [],
            "transaction_id": txn.group(1) if txn else None,
            "error": err[:600],
            "latency_ms": int((end_time - start_time).total_seconds() * 1000) if end_time and start_time else None,
        })


handler = ZsEvents()
