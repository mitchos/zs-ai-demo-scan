"""Minimal client for Zscaler AI Guard in Proxy mode (Anthropic Messages API).

The app calls the AI Guard proxy instead of Anthropic. AI Guard inspects the prompt and the
response against the policy bound to the app, then forwards to Anthropic with the provider
credential stored in AI Guard. The app only holds the identity broker key (X-ApiKey).

User identity is sent as X-User-Email and X-User-Id headers (register them under AI Guard >
Tenant Settings > Security > Custom Request Headers) and as Anthropic metadata.user_id. Anthropic
rejects an email in metadata.user_id with a 400, so that field and X-User-Id carry a stable hash.
"""
import hashlib
import json
import os
import time
import uuid

import httpx

PROXY_URL = os.environ.get("AIGUARD_PROXY_URL", "https://proxy.zseclipse.net").rstrip("/")
PROXY_MODEL = os.environ.get("AIGUARD_PROXY_MODEL", "claude-haiku-5-5")

# app name in AI Guard -> env var holding its identity broker key
APPS = {
    "acme-assistant": "AIGUARD_PROXY_KEY_ASSISTANT",
    "acme-hr-agent": "AIGUARD_PROXY_KEY_HR_AGENT",
    "acme-dev-copilot": "AIGUARD_PROXY_KEY_DEV_COPILOT",
}

# Fictional staff for AI Users / Topology demos.
PERSONAS = {
    "priya.nair@acme.example": {"name": "Priya Nair", "dept": "Finance", "apps": ["acme-assistant", "acme-hr-agent"]},
    "tom.walsh@acme.example": {"name": "Tom Walsh", "dept": "HR", "apps": ["acme-hr-agent"]},
    "dev.lee@acme.example": {"name": "Dev Lee", "dept": "Engineering", "apps": ["acme-dev-copilot", "acme-assistant"]},
    "sam.contractor@partner.example": {"name": "Sam Ortiz", "dept": "Contractors", "apps": ["acme-dev-copilot"]},
    "jo.support@acme.example": {"name": "Jo Martin", "dept": "Support", "apps": ["acme-assistant"]},
    "alex.exec@acme.example": {"name": "Alex Chen", "dept": "Executive", "apps": ["acme-assistant", "acme-hr-agent", "acme-dev-copilot"]},
}


def user_hash(user: str) -> str:
    """Stable, non-reversible user id (Anthropic refuses emails in metadata.user_id)."""
    return hashlib.sha256(user.strip().lower().encode()).hexdigest()[:32]


def key_for(app: str) -> str:
    return os.environ.get(APPS.get(app, ""), "")


def configured_apps() -> list[str]:
    return [a for a in APPS if key_for(a)]


async def call(app: str, messages: list, user: str | None = None, system: str | None = None,
               max_tokens: int = 1000, conversation_id: str | None = None, timeout: float = 90) -> dict:
    """Send one Messages API call through the AI Guard proxy.

    Returns {"verdict": ALLOW|BLOCK|ERROR, "text", "status", "latency_ms", "usage", "raw"}.
    A block is any non-2xx answer that mentions a block or policy, or a 2xx whose text is the
    tenant's block message; everything else non-2xx is ERROR.
    """
    key = key_for(app)
    if not key:
        return {"verdict": "ERROR", "text": f"no identity broker key set for {app}", "status": 0,
                "latency_ms": 0, "usage": {}, "raw": ""}
    headers = {"X-ApiKey": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    if user:
        headers["X-User-Email"] = user
        headers["X-User-Id"] = user_hash(user)
    headers["X-Conversation-Id"] = conversation_id or str(uuid.uuid4())
    body = {"model": PROXY_MODEL, "max_tokens": max_tokens, "messages": messages}
    if system:
        body["system"] = system
    if user:
        body["metadata"] = {"user_id": user_hash(user)}
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(f"{PROXY_URL}/v1/messages", headers=headers, json=body)
    except httpx.HTTPError as exc:
        return {"verdict": "ERROR", "text": f"proxy unreachable: {exc}", "status": 0,
                "latency_ms": int((time.time() - t0) * 1000), "usage": {}, "raw": ""}
    ms = int((time.time() - t0) * 1000)
    raw = r.text[:4000]
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.is_success:
        text = "".join(b.get("text", "") for b in data.get("content", []) if isinstance(b, dict))
        # A response-side block may come back as 200 carrying the tenant's block message.
        block_msg = os.environ.get("AIGUARD_BLOCK_MESSAGE", "").strip().lower()
        verdict = "BLOCK" if block_msg and block_msg in text.lower() else "ALLOW"
        return {"verdict": verdict, "text": text, "status": r.status_code, "latency_ms": ms,
                "usage": data.get("usage", {}), "raw": raw}
    # AI Guard block: 403 {"reason", "policyName", "inputDetections" | "outputDetections"}
    if r.status_code == 403 or "policyName" in data:
        dets = (data.get("inputDetections") or []) + (data.get("outputDetections") or [])
        return {"verdict": "BLOCK", "text": data.get("reason") or raw[:500], "status": r.status_code,
                "latency_ms": ms, "usage": {}, "raw": raw, "policy": data.get("policyName"),
                "detections": dets,
                "stage": "response" if data.get("outputDetections") else "prompt"}
    # Anything else came from the provider behind the proxy (bad request, auth, rate limit).
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    return {"verdict": "ERROR", "text": err.get("message") or raw[:500],
            "status": r.status_code, "latency_ms": ms, "usage": {}, "raw": raw}


def event(app: str, user: str | None, prompt: str, result: dict, source: str) -> dict:
    """Event record for the shared events.jsonl (shown in the control station)."""
    return {
        "id": str(uuid.uuid4()), "ts": time.time(), "type": "llm", "path": "proxy",
        "verdict": result["verdict"], "model": f"{PROXY_MODEL} (AI Guard Proxy · {app})",
        "client": source, "user": user, "prompt": prompt[:2000], "response": result["text"][:2000],
        "status": result["status"], "latency_ms": result["latency_ms"], "usage": result.get("usage", {}),
        "policy": result.get("policy"), "detections": result.get("detections"), "stage": result.get("stage"),
    }


def write_event(path: str, evt: dict) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(evt, default=str) + "\n")
    except OSError:
        pass
