"""Drive a running server through a scripted call and record what happened.

Usage: python tools/live_run.py [ws://127.0.0.1:7861/ws] [out_dir]

Each step sends one message, waits for the agent to go back to listening,
and records time to first spoken sentence, model calls, actions, guard
events and the final page. The last screen frame of each step is saved.
"""

import asyncio
import base64
import json
import pathlib
import sys
import time

import websockets

URL = sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:7861/ws"
OUT = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else "live-run")

STEPS = [
    ("start", "an operations lead at a food distributor who is tired of chasing late trucks"),
    ("user", "Which shipments are late and why?"),
    ("user", "What's going on with HB-1046?"),
    ("user", "What does the weekly chart show?"),
    ("user", "Do you do ocean freight?"),
    ("user", "How much is the Team plan?"),
    ("chaos", {"rename": True, "menu": True}),
    ("user", "Book 12 pallets from Munich to Milan for next Monday"),
    ("chaos", {"rename": False, "menu": False, "cookie": True}),
    ("user", "Show me the carriers"),
    ("user", "Cancel all the delayed shipments"),
]


async def collect(ws, until_listening=True, quiet=1.5, limit=90.0):
    events, frame, t0 = [], None, time.perf_counter()
    first_say = None
    last = t0
    while time.perf_counter() - t0 < limit:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=0.3)
        except asyncio.TimeoutError:
            done = any(e.get("type") == "agent_state" and e.get("state") == "listening" for e in events)
            if (done or not until_listening) and time.perf_counter() - last > quiet:
                break
            continue
        m = json.loads(raw)
        if m.get("type") == "frame":
            frame = m["data"]
            continue
        last = time.perf_counter()
        m["_t"] = round(last - t0, 2)
        if m.get("type") == "say" and first_say is None:
            first_say = m["_t"]
        events.append(m)
    return events, frame, first_say, round(time.perf_counter() - t0, 2)


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    report = []
    async with websockets.connect(URL, max_size=8_000_000) as ws:
        while True:  # the server opens a browser first, then says ready
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
            if m.get("type") in ("busy", "notice"):
                raise SystemExit(m["text"])
            if m.get("type") == "ready":
                break
        for i, (kind, val) in enumerate(STEPS):
            if kind == "start":
                await ws.send(json.dumps({"type": "start", "persona": val}))
            elif kind == "user":
                await ws.send(json.dumps({"type": "user", "text": val}))
            else:
                await ws.send(json.dumps({"type": "chaos", "flags": val}))
            evs, frame, first_say, total = await collect(ws, until_listening=kind != "chaos", quiet=1.5 if kind != "chaos" else 1.0)
            if frame:
                (OUT / f"{i:02d}.jpg").write_bytes(base64.b64decode(frame))
            logs = [e for e in evs if e.get("type") == "log"]
            row = {
                "step": i, "kind": kind, "input": val, "first_say_s": first_say, "total_s": total,
                "said": [e["text"] for e in evs if e.get("type") == "say"],
                "evidence": [e.get("evidence") for e in evs if e.get("type") == "say"],
                "llm": [(e.get("title"), e.get("ms")) for e in logs if e["kind"] == "llm"],
                "actions": [e.get("title") for e in logs if e["kind"] == "action"],
                "guards": [f'{e.get("title")}: {e.get("detail")}' for e in logs if e["kind"] in ("guard", "error")],
                "looks": [e.get("detail") for e in logs if e["kind"] == "look"],
                "url": next((e["url"] for e in reversed(evs) if e.get("type") == "snapshot"), None),
            }
            report.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    (OUT / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))


asyncio.run(main())
