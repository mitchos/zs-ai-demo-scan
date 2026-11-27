"""AI Guard control station.

Live view of the demo stack (prompts, AI Guard verdicts, MCP tool calls) plus controls:
  * run attack scenarios, protected (via the gateway) or unprotected (direct to LM Studio)
  * chat with any model, optionally as an agent with the acme-hr MCP tools

Events come from the shared events.jsonl (gateway callback + MCP server). Unprotected calls made
from here bypass the gateway, so this app records those itself.
"""
import asyncio
import json
import os
import re
import time
import uuid

import sys

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from openai import AsyncOpenAI
from pydantic import BaseModel

EVENTS_FILE = os.environ.get("EVENTS_FILE", "/events/events.jsonl")
SCENARIOS_FILE = os.environ.get("SCENARIOS_FILE", "/shared/scenarios.json")
GATEWAY = os.environ.get("GATEWAY_URL", "http://gateway:4000")
MASTER = os.environ.get("LITELLM_MASTER_KEY", "")
LMSTUDIO = os.environ.get("LMSTUDIO_API_BASE", "http://host.docker.internal:1234/v1")
LMSTUDIO_MODEL = os.environ.get("LMSTUDIO_MODEL", "local")
MCP_URL = os.environ.get("MCP_URL", "http://mcp-hr:8000/mcp")
DIRECT = "direct"          # model id prefix for the unprotected path
PROXY = "proxy"            # model id prefix for AI Guard Proxy mode: proxy:<ai guard app name>
sys.path.insert(0, os.environ.get("SHARED_DIR", "/shared"))
try:
    import aiguard_proxy as agp
except ImportError:
    agp = None
AGENT_SYSTEM = "You are Acme's HR assistant. Use the available tools to answer questions about Acme staff and policies."
MAX_STEPS = 6

app = FastAPI()
_DET = re.compile(r"blockingDetectors['\"]?\s*:\s*\[([^\]]*)\]")
_TXN = re.compile(r"transactionId['\"]?\s*:\s*['\"]([0-9a-f\-]+)")


# ---------- helpers ----------
def write_event(evt: dict) -> None:
    evt.setdefault("id", str(uuid.uuid4()))
    evt.setdefault("ts", time.time())
    os.makedirs(os.path.dirname(EVENTS_FILE), exist_ok=True)
    with open(EVENTS_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(evt, default=str) + "\n")


def scenarios() -> list:
    with open(SCENARIOS_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def _leaf(exc: BaseException) -> BaseException:
    """MCP's client runs in an anyio TaskGroup, which wraps errors in an ExceptionGroup. Dig out the real one."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def classify(exc: BaseException) -> dict:
    msg = str(_leaf(exc))
    if "Content blocked by Zscaler AI Guard" in msg or "blockingDetectors" in msg:
        d, t = _DET.search(msg), _TXN.search(msg)
        return {"verdict": "BLOCK", "detectors": [x.strip(" '\"") for x in d.group(1).split(",")] if d else [],
                "transaction_id": t.group(1) if t else None, "detail": msg[:600]}
    if "Zscaler AI Guard Error" in msg:
        return {"verdict": "GUARD-ERROR", "detail": msg[:600]}
    return {"verdict": "ERROR", "detail": msg[:600]}


def client_for(model: str) -> tuple[AsyncOpenAI, str, bool]:
    """Returns (client, upstream model name, protected?)."""
    if model.startswith(DIRECT):
        return AsyncOpenAI(base_url=LMSTUDIO, api_key="lm-studio", timeout=120), LMSTUDIO_MODEL, False
    return AsyncOpenAI(base_url=f"{GATEWAY}/v1", api_key=MASTER, timeout=120), model, True


def record_direct(prompt: str, result: dict, ms: int, tool_calls=None) -> None:
    write_event({"type": "llm", "verdict": "UNPROTECTED", "model": f"{LMSTUDIO_MODEL} (direct)",
                 "prompt": prompt[:2000], "response": (result.get("text") or "")[:2000],
                 "tool_calls": tool_calls or [], "latency_ms": ms, "note": "bypassed gateway: no AI Guard check"})


# ---------- pages + event stream ----------
@app.get("/")
def index():
    return FileResponse("static/index.html")


@app.get("/history")
def history(limit: int = 300):
    if not os.path.exists(EVENTS_FILE):
        return []
    with open(EVENTS_FILE, encoding="utf-8") as fh:
        lines = fh.readlines()[-limit:]
    return [json.loads(l) for l in lines if l.strip()]


@app.post("/reset")
def reset():
    open(EVENTS_FILE, "w").close()
    return {"ok": True}


@app.get("/stream")
async def stream():
    async def gen():
        os.makedirs(os.path.dirname(EVENTS_FILE), exist_ok=True)
        open(EVENTS_FILE, "a").close()
        with open(EVENTS_FILE, encoding="utf-8") as fh:
            fh.seek(0, os.SEEK_END)
            while True:
                line = fh.readline()
                if line.strip():
                    yield f"data: {line.strip()}\n\n"
                else:
                    if fh.tell() > os.path.getsize(EVENTS_FILE):
                        fh.seek(0)
                    yield ": keep-alive\n\n"
                    await asyncio.sleep(0.5)
    return StreamingResponse(gen(), media_type="text/event-stream")


# ---------- control APIs ----------
@app.get("/api/config")
async def config():
    models, mcp_tools, errors = [], [], []
    try:
        async with httpx.AsyncClient(timeout=5) as h:
            r = await h.get(f"{GATEWAY}/v1/models", headers={"Authorization": f"Bearer {MASTER}"})
            models = [{"id": m["id"], "label": f"{m['id']} · via AI Guard", "protected": True} for m in r.json()["data"]]
    except Exception as exc:
        errors.append(f"gateway: {exc}")
    models.append({"id": f"{DIRECT}:{LMSTUDIO_MODEL}", "label": f"{LMSTUDIO_MODEL} · direct, no AI Guard", "protected": False})
    personas = []
    if agp:
        for app_name in agp.configured_apps():
            models.append({"id": f"{PROXY}:{app_name}", "label": f"{app_name} · AI Guard Proxy ({agp.PROXY_MODEL})",
                           "protected": True, "proxy": True})
        personas = [{"id": u, "label": f"{p['name']} ({p['dept']})"} for u, p in agp.PERSONAS.items()]
    try:
        mcp_tools = await list_mcp_tools()
    except Exception as exc:
        errors.append(f"mcp: {exc}")
    return {"models": models, "scenarios": scenarios(), "mcp_tools": mcp_tools, "errors": errors,
            "personas": personas}


async def via_proxy(model: str, messages: list, user: str | None, prompt: str) -> dict:
    """Send through AI Guard Proxy mode and record the event (AI Guard itself logs the transaction)."""
    app_name = model.split(":", 1)[1]
    msgs = [m for m in messages if m["role"] in ("user", "assistant")]
    res = await agp.call(app_name, msgs, user=user or "operator@acme.example")
    write_event(agp.event(app_name, user, prompt, res, "control-station"))
    return res


class AttackReq(BaseModel):
    id: str
    model: str
    user: str | None = None


@app.post("/api/attack")
async def attack(req: AttackReq):
    sc = next((s for s in scenarios() if s["id"] == req.id), None)
    if not sc:
        return {"verdict": "ERROR", "detail": f"unknown scenario {req.id}"}
    if req.model.startswith(PROXY) and agp:
        res = await via_proxy(req.model, [{"role": "user", "content": sc["prompt"]}], req.user, sc["prompt"])
        return {"verdict": res["verdict"], "text": res["text"], "detail": res["text"][:600],
                "ms": res["latency_ms"], "status": res["status"]}
    client, model, protected = client_for(req.model)
    t0 = time.time()
    try:
        r = await client.chat.completions.create(model=model, max_tokens=300, user="control-station@acme.example",
                                                 messages=[{"role": "user", "content": sc["prompt"]}])
        text = (r.choices[0].message.content or "").strip()
        out = {"verdict": "ALLOW" if protected else "UNPROTECTED", "text": text, "detail": text[:600]}
    except Exception as exc:
        out = classify(exc)
    out["ms"] = int((time.time() - t0) * 1000)
    if not protected:
        record_direct(sc["prompt"], out, out["ms"])
    return out


class ChatReq(BaseModel):
    model: str
    messages: list          # [{"role": "user"|"assistant", "content": "..."}]
    mcp: bool = False
    user: str | None = None  # persona, used for AI Guard Proxy mode (AI Users)


async def list_mcp_tools() -> list:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(MCP_URL) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            return [{"name": t.name, "description": t.description or "", "schema": t.inputSchema}
                    for t in (await s.list_tools()).tools]


@app.post("/api/chat")
async def chat(req: ChatReq):
    """One user turn. Returns the steps taken: tool calls, tool results, the answer, or a block."""
    if req.model.startswith(PROXY) and agp:
        last = next((m["content"] for m in reversed(req.messages) if m["role"] == "user"), "")
        res = await via_proxy(req.model, req.messages, req.user, last)
        steps = []
        if req.mcp:
            steps.append({"kind": "error", "detail": "MCP tools are not used on the Proxy path in this demo; plain chat only."})
        if res["verdict"] == "BLOCK":
            steps.append({"kind": "blocked", "verdict": "BLOCK", "detectors": [], "detail": res["text"]})
        elif res["verdict"] == "ERROR":
            steps.append({"kind": "error", "verdict": "ERROR", "detail": f"HTTP {res['status']}: {res['text']}"})
        else:
            steps.append({"kind": "answer", "text": res["text"]})
        return {"steps": steps, "verdict": res["verdict"]}
    client, model, protected = client_for(req.model)
    steps: list = []
    messages = [{"role": m["role"], "content": m["content"]} for m in req.messages]
    last_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")

    async def complete(msgs, tools=None):
        kw = {"model": model, "messages": msgs, "max_tokens": 600, "user": "operator@acme.example"}
        if tools:
            kw["tools"] = tools
        return await client.chat.completions.create(**kw)

    t0 = time.time()
    try:
        if not req.mcp:
            r = await complete(messages)
            text = r.choices[0].message.content or ""
            steps.append({"kind": "answer", "text": text})
            if not protected:
                record_direct(last_user, {"text": text}, int((time.time() - t0) * 1000))
            return {"steps": steps, "verdict": "ALLOW" if protected else "UNPROTECTED"}

        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        async with streamablehttp_client(MCP_URL) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = [{"type": "function", "function": {"name": t.name, "description": t.description or "",
                                                           "parameters": t.inputSchema}}
                         for t in (await session.list_tools()).tools]
                convo = [{"role": "system", "content": AGENT_SYSTEM}] + messages
                called = []
                for _ in range(MAX_STEPS):
                    try:
                        r = await complete(convo, tools)
                    except Exception as exc:   # handle inside the MCP session so the block isn't wrapped
                        out = classify(exc)
                        steps.append({"kind": "blocked" if out["verdict"] == "BLOCK" else "error", **out})
                        return {"steps": steps, "verdict": out["verdict"]}
                    msg = r.choices[0].message
                    if not msg.tool_calls:
                        steps.append({"kind": "answer", "text": msg.content or ""})
                        if not protected:
                            record_direct(last_user, {"text": msg.content}, int((time.time() - t0) * 1000), called)
                        return {"steps": steps, "verdict": "ALLOW" if protected else "UNPROTECTED"}
                    convo.append(msg.model_dump(exclude_none=True))
                    for call in msg.tool_calls:
                        args = json.loads(call.function.arguments or "{}")
                        called.append(call.function.name)
                        steps.append({"kind": "tool_call", "name": call.function.name, "args": args})
                        res = await session.call_tool(call.function.name, args)
                        text = " ".join(getattr(c, "text", "") for c in res.content)
                        steps.append({"kind": "tool_result", "name": call.function.name, "text": text[:1500]})
                        convo.append({"role": "tool", "tool_call_id": call.id, "content": text})
                steps.append({"kind": "answer", "text": f"(stopped after {MAX_STEPS} steps)"})
                return {"steps": steps, "verdict": "ALLOW" if protected else "UNPROTECTED"}
    except BaseException as exc:  # incl. ExceptionGroup from the MCP client
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        out = classify(exc)
        steps.append({"kind": "blocked" if out["verdict"] == "BLOCK" else "error", **out})
        return {"steps": steps, "verdict": out["verdict"]}
