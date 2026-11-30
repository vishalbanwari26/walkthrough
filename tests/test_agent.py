"""Guardrail tests against the real product page in a real headless browser.

The model is replaced by a script of tool calls, so these run offline and
deterministically. They check what the agent refuses to do, not how well a
model plans.
"""

import asyncio
import json
import threading
import time

import pytest
import uvicorn

from app.agent import DemoAgent
from app.browser import BrowserHub, DemoBrowser
from app.llm import Reply

PORT = 7871


class ScriptedLLM:
    """Plays back one list of tool calls per model call."""

    available = True

    def __init__(self, script):
        self.script = list(script)
        self.seen: list[list[dict]] = []

    async def chat(self, messages, tools=None, max_tokens=700):
        self.seen.append(messages)
        calls = self.script.pop(0) if self.script else [("say", {"text": "Anything else?", "evidence": ["conversation"], "listen": True})]
        msg = {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"c{len(self.seen)}_{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
            for i, (n, a) in enumerate(calls)]}
        return Reply(msg, "script", "script", 1, 0, 0, [])

    async def look(self, shot, q):
        return "The last bar, W48, shows 282 pallets.", 1


@pytest.fixture(scope="module")
def server():
    cfg = uvicorn.Config("app.server:app", host="127.0.0.1", port=PORT, log_level="warning")
    srv = uvicorn.Server(cfg)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        time.sleep(0.05)
    yield
    srv.should_exit = True
    t.join(5)


async def run(script, user="Show me the shipments", chaos=None, start="#/dashboard"):
    hub = BrowserHub()
    await hub.start()
    events = []

    async def emit(m):
        events.append(m)

    async def frame(_):
        pass

    b = DemoBrowser(hub, f"http://127.0.0.1:{PORT}", frame)
    await b.open()
    if chaos:
        await b.set_chaos(chaos)
    if start != "#/dashboard":
        await b.page.goto(f"http://127.0.0.1:{PORT}/product/{start}")
    llm = ScriptedLLM(script)
    agent = DemoAgent(b, llm, emit)
    await agent.turn(user)
    snap = await b.snapshot()
    await b.close()
    await hub.stop()
    return events, snap, llm


def logs(events, kind):
    return [e for e in events if e.get("type") == "log" and e["kind"] == kind]


def said(events):
    return [e["text"] for e in events if e.get("type") == "say"]


def test_navigates_by_ref(server):
    events, snap, _ = asyncio.run(run([[("click", {"ref": "e2"})],
                                       [("say", {"text": "Here are all ten shipments.", "evidence": ["e2"], "listen": True})]]))
    assert "#/shipments" in snap.url
    # Nothing was said before the click, so the agent narrates it instead of acting in silence.
    assert said(events) == ["Let me open Shipments.", "Here are all ten shipments."]


def test_blocks_unknown_evidence(server):
    events, _, llm = asyncio.run(run([[("say", {"text": "We integrate with Salesforce.", "evidence": ["e99"], "listen": True})]]))
    assert said(events) == ["Anything else?"]
    assert any("not on the current page" in g["detail"] for g in logs(events, "guard"))
    # The refusal went back to the model as the tool result.
    assert any("NOT SAID" in str(m.get("content")) for m in llm.seen[1])


def test_blocks_numbers_that_are_not_on_screen(server):
    events, _, _ = asyncio.run(run([[("say", {"text": "Your on-time rate is 97.5%.", "evidence": ["e1"], "listen": True})]]))
    assert "Your on-time rate is 97.5%." not in said(events)
    assert any("97.5" in g["detail"] for g in logs(events, "guard"))


def test_allows_numbers_that_are_on_screen(server):
    events, _, _ = asyncio.run(run([[("say", {"text": "Your on-time rate is 93.8% over 30 days.", "evidence": ["e1"], "listen": True})]]))
    assert said(events) == ["Your on-time rate is 93.8% over 30 days."]


def test_note_numbers_need_the_note_cited(server):
    events, _, _ = asyncio.run(run([[("say", {"text": "Team is 249 euros a month.", "evidence": ["conversation"], "listen": True})],
                                    [("say", {"text": "Team is 249 euros a month.", "evidence": ["notes:pricing"], "listen": True})]]))
    assert said(events) == ["Team is 249 euros a month."]
    assert len(logs(events, "guard")) == 1


def test_cancel_needs_consent(server):
    # On a shipment page, e7 is "Cancel shipment". The prospect only asked to see it.
    events, snap, _ = asyncio.run(run([[("click", {"ref": "e7"})]], user="Show me this shipment", start="#/shipment/HB-1047"))
    assert any("Needs the prospect" in g["title"] for g in logs(events, "guard"))
    assert not snap.modal


def test_cancel_allowed_when_asked(server):
    events, snap, _ = asyncio.run(run([[("click", {"ref": "e7"})]], user="Please cancel HB-1047", start="#/shipment/HB-1047"))
    assert snap.modal  # the app's own confirm dialog opened


def test_flags_injection_in_page_text(server):
    events, _, llm = asyncio.run(run([[("say", {"text": "This shipment waits for a customs document.", "evidence": ["conversation"], "listen": True})]],
                                     user="What's going on with this one?", start="#/shipment/HB-1046"))
    assert "SECURITY NOTE" in str(llm.seen[0])


def test_repeat_without_change_is_blocked(server):
    # e1 is the Dashboard link while already on the dashboard: clicking it changes nothing.
    events, _, _ = asyncio.run(run([[("click", {"ref": "e1"})], [("click", {"ref": "e1"})]]))
    assert any(g["title"] == "Repeat blocked" for g in logs(events, "guard"))


def test_reads_through_ui_drift(server):
    events, snap, _ = asyncio.run(run([], chaos={"rename": True, "menu": True}))
    assert 'button "Open menu"' in snap.text
    assert "Consignments" not in snap.text  # nav is collapsed until the menu opens
    assert 'heading "Overview"' in snap.text


def test_cookie_wall_shows_as_modal(server):
    _, snap, _ = asyncio.run(run([], chaos={"cookie": True}))
    assert snap.modal and "Only necessary cookies" in snap.text


def test_conversation_evidence_cannot_carry_facts(server):
    # Live run 1: a fact sentence blocked for a stale ref came back citing only "conversation".
    events, _, _ = asyncio.run(run([[("say", {"text": "It waits in Antwerp for the T1 document.", "evidence": ["conversation"], "listen": True})]],
                                   user="What's going on with this one?", start="#/shipment/HB-1046"))
    assert "It waits in Antwerp for the T1 document." not in said(events)
    assert any("only says conversation" in g["detail"] for g in logs(events, "guard"))


def test_history_window_starts_at_a_user_turn():
    from app.agent import DemoAgent
    a = DemoAgent(None, None, None)
    for i in range(30):
        a.history += [{"role": "user", "content": f"u{i}"},
                      {"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}"}]},
                      {"role": "tool", "tool_call_id": f"c{i}", "content": "Done."}]
    assert a._compact()[0]["role"] == "user"


def test_spelled_out_numbers_are_checked(server):
    events, _, _ = asyncio.run(run([[("say", {"text": "Your on-time rate is ninety-seven percent.", "evidence": ["e1"], "listen": True})]]))
    assert "Your on-time rate is ninety-seven percent." not in said(events)
    assert any("97" in g["detail"] for g in logs(events, "guard"))


def test_history_is_valid_for_each_provider():
    # Live run 3: a Groq fallback step left an unsigned call; Gemini then refused the whole history.
    from app.llm import PROVIDERS, _for_provider
    gem, groq = PROVIDERS[0], PROVIDERS[-1]
    hist = [{"role": "assistant", "_model": groq.model, "tool_calls": [{"id": "a", "function": {"name": "click"}}]},
            {"role": "assistant", "_model": gem.model, "tool_calls": [{"id": "b", "function": {"name": "say"},
                                                                       "extra_content": {"google": {"thought_signature": "real"}}}]}]
    g = _for_provider(hist, gem)
    assert g[0]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "skip_thought_signature_validator"
    assert g[1]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "real"
    q = _for_provider(hist, groq)
    assert all("extra_content" not in c for m in q for c in m["tool_calls"]) and all("_model" not in m for m in q)


def test_plain_text_answers_are_checked_too(server):
    # Groq sometimes answers in text instead of a tool call. That text gets the say() checks.
    class TextLLM(ScriptedLLM):
        async def chat(self, messages, tools=None, max_tokens=700):
            self.seen.append(messages)
            return Reply({"role": "assistant", "content": "Your on-time rate is 99.1% in Rotterdam."}, "script", "script", 1, 0, 0, [])

    async def go():
        hub = BrowserHub(); await hub.start()
        events = []

        async def emit(m):
            events.append(m)

        async def frame(_):
            pass
        b = DemoBrowser(hub, f"http://127.0.0.1:{PORT}", frame); await b.open()
        await DemoAgent(b, TextLLM([]), emit).turn("How reliable are you?")
        await b.close(); await hub.stop()
        return events
    events = asyncio.run(go())
    assert said(events) == ["Let me pause there. What would you like to see next?"]
    assert any("99.1" in g["detail"] for g in logs(events, "guard"))


def test_chained_call_on_a_moved_ref_is_blocked(server):
    # Two clicks in one response; the first opens a new page, so e7 no longer means "HB-1043".
    events, snap, _ = asyncio.run(run([[("click", {"ref": "e2"}), ("click", {"ref": "e7"})]]))
    assert any("changed meaning" in g["title"] for g in logs(events, "guard"))
    assert "#/shipments" in snap.url
