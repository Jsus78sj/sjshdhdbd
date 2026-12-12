# -*- coding: utf-8 -*-
"""سيرفر وهمي يحاكي الخدمة الأصلية (للاختبار المحلي فقط).
    uvicorn dev.mock_upstream:app --port 9001
ثم شغّل الموقع بـ:  AGENT_BASE=http://127.0.0.1:9001 uvicorn server:app --port 8000
"""
import asyncio
import json
import os
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

app = FastAPI()
CONV = {}      # cid -> {"msgs":[], "files":[], "active":None}
BLOBS = {}     # aid -> bytes
HOST = "http://127.0.0.1:9001"


def conv(cid):
    return CONV.setdefault(cid, {"msgs": [], "files": [], "active": None})


def sse(ev):
    return "data: %s\n\n" % json.dumps(ev, ensure_ascii=False)


@app.post("/accounts/api/auto")
async def auto():
    return {"ok": True, "auto": True, "ip": "1.2.3.4",
            "account": {"jwt": "jwt-test", "session_token": "st", "email": "auto@test"}}


SIGNUPS = {"n": 0}
SIGNUP_LIMIT = int(os.environ.get("MOCK_SIGNUP_LIMIT", "2"))     # بعدها يرجع ip_limit كالخدمة الحقيقية


@app.post("/accounts/api/signup")
async def signup():
    if SIGNUPS["n"] >= SIGNUP_LIMIT:
        return {"ok": False, "code": "ip_limit", "error": "limit"}
    SIGNUPS["n"] += 1
    i = SIGNUPS["n"]
    return {"ok": True, "account": {"jwt": "jwt-own-%d" % i, "session_token": "st%d" % i, "email": "own%d@test" % i}}


@app.post("/mode/api/conversations/new")
async def new_conv():
    cid = "01TEST" + uuid.uuid4().hex[:10].upper()
    conv(cid)
    return {"ok": True, "data": {"id": cid}}


@app.post("/mode/api/conversations/get")
async def get_conv(request: Request):
    b = await request.json()
    c = conv(b["conversation_id"])
    a = c["active"]
    return {"ok": True, "data": {"activeResponseId": a["rid"] if a and not a.get("finished") else None}}


@app.post("/mode/api/files/list")
async def files_list(request: Request):
    b = await request.json()
    c = conv(b["conversation_id"])
    return {"ok": True, "files": [dict(f, download_url="%s/d/%s/%s" % (HOST, b["conversation_id"], f["artifactId"])) for f in c["files"]]}


@app.post("/mode/api/messages")
async def messages(request: Request):
    b = await request.json()
    return {"ok": True, "data": {"data": conv(b["conversation_id"])["msgs"]}}


def build_parts(cid, delay_scale=1.0):
    """أجزاء الرد المخزّنة: (delay_seconds, part)"""
    return [
        (0.0, {"type": "reasoning", "text": "سأبدأ بإنشاء هيكل المشروع ثم أبني الـ APK."}),
        (1.0, {"type": "dynamic-tool", "toolName": "bash", "toolCallId": "tc-build-1", "state": "output-available",
               "input": {"command": "gradle assembleRelease"},
               "output": {"stdout": "BUILD SUCCESSFUL in 4s", "exit_code": 0}}),
        (2.0, {"type": "text", "text": "تم البناء بنجاح ✅"}),
        (3.0, {"type": "data-file-shared", "data": {"artifactId": "art-apk-1", "filename": "app-release.apk", "sizeBytes": 2048, "caption": "التطبيق جاهز"}}),
    ]


@app.post("/mode/api/stream/proxy")
async def stream_proxy(request: Request):
    b = await request.json()
    body = b["body"]
    cid = body["id"]
    c = conv(cid)
    msg = body["message"]
    c["msgs"].append(msg)
    text = " ".join(p.get("text", "") for p in msg["parts"] if p.get("type") == "text")
    return StreamingResponse(gen_response(cid, text), media_type="text/event-stream")


async def gen_response(cid, text):
    c = conv(cid)
    yield sse({"type": "start", "messageId": "m-" + uuid.uuid4().hex[:6]})
    yield sse({"type": "data-session-title", "data": {"title": "عنوان تجريبي: " + text[:20]}})
    yield sse({"type": "reasoning-start", "id": "r1"})
    for w in ["أفكر ", "في ", "الطلب ", "وأخطط ", "للبناء."]:
        yield sse({"type": "reasoning-delta", "id": "r1", "delta": w})
        await asyncio.sleep(0.05)
    yield sse({"type": "reasoning-end", "id": "r1"})
    if "استفتاء" in text:
        c["msgs"].append({"role": "assistant", "parts": [{"type": "data-clarify-request", "data": {
            "requestId": "req1", "questions": [
                {"id": "q1", "prompt": "أي لون تفضّل؟", "choices": [{"label": "أزرق"}, {"label": "أخضر"}]},
                {"id": "q2", "prompt": "اسم التطبيق؟", "choices": []}]}}]})
        yield sse({"type": "data-clarify-request", "data": c["msgs"][-1]["parts"][0]["data"]})
        return                               # البث يقفل بدون finish (كما في الخدمة الحقيقية)
    if "قطع" in text:                        # البث يقفل بدري بدون finish → يجرّب المتابعة بالاستعلام
        start_active(cid)
        return
    yield sse({"type": "tool-input-start", "toolCallId": "tc1", "toolName": "bash"})
    yield sse({"type": "tool-input-delta", "toolCallId": "tc1", "inputTextDelta": "{"})
    yield sse({"type": "tool-input-available", "toolCallId": "tc1", "toolName": "bash", "input": {"command": "echo hello && ls -la"}})
    await asyncio.sleep(0.1)
    yield sse({"type": "tool-output-available", "toolCallId": "tc1", "output": {"stdout": "hello\ntotal 0", "stderr": "warn: x", "exit_code": 0}})
    yield sse({"type": "text-start", "id": "t1"})
    for w in ["## تم\n", "هذا **رد** تجريبي ", "مع `كود` ", "وقائمة:\n- بند 1\n- بند 2\n"]:
        yield sse({"type": "text-delta", "id": "t1", "delta": w})
        await asyncio.sleep(0.05)
    yield sse({"type": "text-end", "id": "t1"})
    c["files"].append({"artifactId": "art-apk-1", "filename": "app-release.apk", "sizeBytes": 2048})
    yield sse({"type": "data-file-shared", "data": {"artifactId": "art-apk-1", "filename": "app-release.apk", "sizeBytes": 2048, "caption": ""}})
    yield sse({"type": "finish", "finishReason": "stop"})
    yield "data: [DONE]\n\n"


def start_active(cid):
    c = conv(cid)
    c["active"] = {"rid": "resp-" + uuid.uuid4().hex[:6], "t0": time.time(), "finished": False}
    c["files"] = [f for f in c["files"] if f["artifactId"] != "art-apk-1"]


@app.post("/mode/api/clarify")
async def clarify(request: Request):
    b = await request.json()
    cid = b["conversation_id"]
    start_active(cid)
    await asyncio.sleep(5)                    # ساكت حتى ينتهي البناء
    return {"ok": True, "accepted": True}


@app.post("/mode/api/call")
async def call(request: Request):
    b = await request.json()
    path, method = b.get("path", ""), b.get("method")
    if path.startswith("/v1/conversations/") and "/responses/" in path:
        cid = path.split("/")[3]
        c = conv(cid)
        a = c["active"]
        if not a:
            return {"ok": False}
        el = time.time() - a["t0"]
        parts = [p for d, p in build_parts(cid) if el >= d]
        done = el >= 3.5
        if done and not a["finished"]:
            a["finished"] = True
            if not any(f["artifactId"] == "art-apk-1" for f in c["files"]):
                c["files"].append({"artifactId": "art-apk-1", "filename": "app-release.apk", "sizeBytes": 2048})
            c["msgs"].append({"role": "assistant", "parts": [p for _, p in build_parts(cid)]})
        return {"ok": True, "data": {"status": "completed" if done else "running",
                                     "output": [{"role": "assistant", "parts": parts}]}}
    if path == "/v1/artifacts/upload-url":
        aid = "art-" + uuid.uuid4().hex[:8]
        return {"ok": True, "data": {"artifactId": aid, "uploadUrl": "%s/put/%s" % (HOST, aid), "storagePath": "s/" + aid}}
    if path == "/v1/artifacts/commit":
        bd = b["body"]
        c = conv(bd["conversationId"])
        c["files"].append({"artifactId": bd["artifactId"], "filename": bd["filename"], "sizeBytes": bd["sizeBytes"], "up": True})
        return {"ok": True, "data": {"artifactId": bd["artifactId"]}}
    if path == "/v1/responses" and b.get("stream"):
        body = b["body"]
        conv(body["id"])["msgs"].append(body["message"])
        text = " ".join(p.get("text", "") for p in body["message"]["parts"] if p.get("type") == "text")
        return StreamingResponse(gen_response(body["id"], text), media_type="text/event-stream")
    return {"ok": False, "error": "unknown " + path}


@app.put("/put/{aid}")
async def put(aid: str, request: Request):
    BLOBS[aid] = await request.body()
    return Response(status_code=200)


@app.get("/d/{cid}/{aid}")
async def download(cid: str, aid: str):
    data = BLOBS.get(aid, b"PK\x03\x04fake-apk-bytes" * 100)
    return Response(data, media_type="application/vnd.android.package-archive",
                    headers={"Content-Disposition": 'attachment; filename="app-release.apk"'})
