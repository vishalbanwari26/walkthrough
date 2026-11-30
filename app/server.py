"""Walkthrough server: the visitor's page, the demo product, and one live session per visitor.

Each WebSocket is a call. It owns an isolated browser context, a screencast
stream and a DemoAgent. A new prospect message cancels whatever the agent was
doing (barge-in) and starts a new turn.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .agent import DemoAgent
from .browser import BrowserHub, DemoBrowser
from .llm import LLM, LLMError

ROOT = Path(__file__).parent
PORT = int(os.environ.get("PORT", "7860"))
MAX_SESSIONS = int(os.environ.get("WT_MAX_SESSIONS", "4"))
TURNS_PER_HOUR = int(os.environ.get("WT_TURNS_PER_HOUR", "60"))
IDLE_SECONDS = int(os.environ.get("WT_IDLE_SECONDS", "300"))
STT_PROMPT = ("Haulbase demo call. HB-1042, HB-1043, HB-1046, Rhein Cargo, Alpina Logistics, TransVia, Baltic Road, "
              "pallets, CMR, proof of delivery, Hamburg, Rotterdam, Munich, Milan, quotes, carriers.")


def _load_env() -> None:
    env = Path(os.environ.get("WT_ENV_FILE", ROOT.parent / ".env"))
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


_load_env()
hub = BrowserHub()
llm = LLM()
sessions: dict[int, "Session"] = {}
usage: dict[str, deque] = defaultdict(deque)


def _allow(ip: str, cost: int = 1) -> bool:
    q, now = usage[ip], time.time()
    while q and q[0] < now - 3600:
        q.popleft()
    if len(q) + cost > TURNS_PER_HOUR:
        return False
    q.extend([now] * cost)
    return True


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await hub.start()
    yield
    for s in list(sessions.values()):
        await s.close()
    await hub.stop()
    await llm.close()


app = FastAPI(lifespan=lifespan)
app.mount("/product", StaticFiles(directory=ROOT / "product", html=True), name="product")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/")
async def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/notes.pdf")
async def notes_pdf():
    pdf = ROOT.parent / "docs" / "technical-notes.pdf"
    return FileResponse(pdf, media_type="application/pdf") if pdf.exists() else JSONResponse({"error": "not built"}, 404)


@app.get("/api/health")
async def health():
    return {"ok": True, "sessions": len(sessions), "max": MAX_SESSIONS, "model": llm.available}


@app.post("/api/stt")
async def stt(request: Request, audio: UploadFile = File(...)):
    if not _allow(request.client.host if request.client else "?"):
        return JSONResponse({"error": "Hourly limit reached. Try again later."}, 429)
    data = await audio.read()
    if len(data) > 4_000_000:
        return JSONResponse({"error": "Recording too long."}, 413)
    try:
        text, ms = await llm.transcribe(data, audio.filename or "speech.webm", STT_PROMPT)
    except LLMError as e:
        return JSONResponse({"error": str(e)}, 502)
    return {"text": text, "ms": ms}


@app.post("/api/tts")
async def tts(request: Request):
    body = await request.json()
    text = str(body.get("text", ""))[:400]
    audio, ms = await llm.speak(text) if text else (None, 0)
    if not audio:
        return Response(status_code=204)  # the page falls back to the browser's own voice
    return Response(audio, media_type="audio/wav", headers={"X-TTS-ms": str(ms)})


class Session:
    def __init__(self, ws: WebSocket, ip: str):
        self.ws = ws
        self.ip = ip
        self.browser = DemoBrowser(hub, f"http://127.0.0.1:{PORT}", self._frame)
        self.agent = DemoAgent(self.browser, llm, self.send)
        self.task: asyncio.Task | None = None
        self.last_seen = time.time()
        self._latest_frame: str | None = None
        self._frame_ready = asyncio.Event()
        self._pump: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()
        self.chaos: dict = {}

    async def send(self, msg: dict) -> None:
        async with self._send_lock:
            try:
                await self.ws.send_text(json.dumps(msg))
            except Exception:
                pass

    async def _frame(self, data: str) -> None:
        # Keep only the newest frame: a slow connection skips frames instead of lagging behind.
        self._latest_frame = data
        self._frame_ready.set()

    async def _frames(self) -> None:
        while True:
            await self._frame_ready.wait()
            self._frame_ready.clear()
            if self._latest_frame:
                await self.send({"type": "frame", "data": self._latest_frame})
            await asyncio.sleep(0.04)

    async def open(self) -> None:
        await self.browser.open()
        self._pump = asyncio.create_task(self._frames())

    async def close(self) -> None:
        await self._stop_turn()
        if self._pump:
            self._pump.cancel()
        await self.browser.close()

    async def _stop_turn(self) -> bool:
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass
            self.agent.cancel_open_calls()
            return True
        return False

    def _start_turn(self, text: str, interrupted: bool) -> None:
        async def run():
            try:
                await self.agent.turn(text, interrupted)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # keep the call alive whatever happens in one turn
                await self.agent.log("error", "Turn failed", f"{type(e).__name__}: {e}", ok=False)
                await self.send({"type": "agent_state", "state": "listening"})
        self.task = asyncio.create_task(run())

    async def handle(self, msg: dict) -> None:
        self.last_seen = time.time()
        kind = msg.get("type")
        if kind == "start":
            self.agent.persona = str(msg.get("persona", ""))[:200]
            opening = (f"(The call has just started. The prospect is: {self.agent.persona or 'not known yet'}. "
                       "Greet them in one sentence, say what Haulbase does in one sentence, and ask what they would like to see first. listen=true.)")
            self._start_turn(opening, False)
        elif kind == "user":
            text = str(msg.get("text", "")).strip()[:500]
            if not text:
                return
            if not _allow(self.ip):
                await self.send({"type": "notice", "text": "You have reached the hourly limit for this demo. Please try again later."})
                return
            was_busy = await self._stop_turn()
            await self.send({"type": "user_text", "text": text})
            self._start_turn(text, interrupted=was_busy or bool(msg.get("interrupted")))
        elif kind == "interrupt":
            if await self._stop_turn():
                await self.agent.log("barge", "Prospect interrupted", "Stopped speaking and acting. Listening.")
                await self.send({"type": "agent_state", "state": "listening"})
        elif kind == "chaos":
            self.chaos = {k: bool(v) for k, v in (msg.get("flags") or {}).items() if k in {"rename", "menu", "cookie", "slow", "icons"}}
            await self.browser.set_chaos(self.chaos)
            on = ", ".join(k for k, v in self.chaos.items() if v) or "none"
            await self.agent.log("chaos", "App changed under the agent", f"Active: {on}. The agent is not told; it has to notice.")
        elif kind == "reset":
            await self._stop_turn()
            self.chaos = {}
            await self.browser.reset()
            await self.agent.log("chaos", "App reset", "Data and layout back to the start.")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    if len(sessions) >= MAX_SESSIONS:
        await ws.send_text(json.dumps({"type": "busy", "text": "All demo seats are taken right now. Please try again in a few minutes."}))
        await ws.close()
        return
    if not llm.available:
        await ws.send_text(json.dumps({"type": "notice", "text": "No model key is configured on this server."}))
    ip = ws.client.host if ws.client else "?"
    s = Session(ws, ip)
    sessions[id(s)] = s
    try:
        await s.open()
        await s.send({"type": "ready"})
        while True:
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=IDLE_SECONDS)
            except asyncio.TimeoutError:
                await s.send({"type": "notice", "text": f"The call ended after {IDLE_SECONDS // 60} quiet minutes. Reload to start again."})
                break
            try:
                await s.handle(json.loads(raw))
            except (json.JSONDecodeError, TypeError):
                continue
    except WebSocketDisconnect:
        pass
    except RuntimeError:  # the client went away mid-send or mid-receive
        pass
    finally:
        sessions.pop(id(s), None)
        await s.close()


def main() -> None:
    import uvicorn

    uvicorn.run("app.server:app", host="0.0.0.0", port=PORT, log_level="info")


if __name__ == "__main__":
    main()
