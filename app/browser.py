"""The browser the agent drives: one Playwright context per demo session.

Reads the page through snapshot.js, acts through Playwright locators resolved
from refs, streams the screen to the visitor with the CDP screencast, and moves
a visible cursor so the prospect can follow what the agent does.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urlparse

from playwright.async_api import Browser, BrowserContext, Error as PWError, Page, async_playwright

SNAPSHOT_JS = (Path(__file__).parent / "snapshot.js").read_text()
VIEWPORT = {"width": 1280, "height": 800}

# A cursor and a highlight ring drawn on top of the page. Pointer events pass
# through, and snapshot.js skips every element whose id starts with "wt-".
CURSOR_JS = """
(() => {
  if (window.__wt) return;
  const add = () => {
    if (document.getElementById('wt-cursor')) return;
    const c = document.createElement('div');
    c.id = 'wt-cursor';
    c.innerHTML = '<svg width="22" height="26" viewBox="0 0 22 26"><path d="M2 2 L2 21 L7 16 L11 24 L14 23 L10 15 L17 15 Z" fill="#111" stroke="#fff" stroke-width="1.6"/></svg>';
    Object.assign(c.style, {position:'fixed', left:'640px', top:'420px', zIndex:2147483647, pointerEvents:'none', transition:'left .45s cubic-bezier(.3,.7,.2,1), top .45s cubic-bezier(.3,.7,.2,1), transform .12s'});
    const r = document.createElement('div');
    r.id = 'wt-ring';
    Object.assign(r.style, {position:'fixed', zIndex:2147483646, pointerEvents:'none', border:'3px solid #f59e0b', borderRadius:'10px', boxShadow:'0 0 0 4px rgba(245,158,11,.25)', opacity:'0', transition:'all .35s ease'});
    document.documentElement.append(c, r);
  };
  window.__wt = {
    move(x, y) { add(); const c = document.getElementById('wt-cursor'); c.style.left = x + 'px'; c.style.top = y + 'px'; },
    ring(b) { add(); const r = document.getElementById('wt-ring');
      Object.assign(r.style, {left:(b.x-6)+'px', top:(b.y-6)+'px', width:(b.width+12)+'px', height:(b.height+12)+'px', opacity:'1'});
      clearTimeout(r._t); r._t = setTimeout(() => { r.style.opacity = '0'; }, 2600); },
    press() { const c = document.getElementById('wt-cursor'); if (!c) return; c.style.transform = 'scale(.8)'; setTimeout(() => { c.style.transform = ''; }, 140); },
  };
  if (document.readyState !== 'loading') add(); else document.addEventListener('DOMContentLoaded', add);
})();
"""

# Waits until the DOM has been quiet for 250 ms (max 3 s), so a snapshot is not
# taken halfway through a re-render. Mutations from the cursor are ignored.
SETTLE_JS = """
() => new Promise(res => {
  let t = setTimeout(done, 250); const hard = setTimeout(done, 3000);
  const mo = new MutationObserver(ms => {
    if (ms.every(m => (m.target.id || '').startsWith('wt-'))) return;
    clearTimeout(t); t = setTimeout(done, 250);
  });
  mo.observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});
  function done() { mo.disconnect(); clearTimeout(hard); res(true); }
})
"""


class StaleRef(Exception):
    """The ref is not on the page any more (the view re-rendered or changed)."""


@dataclass
class Snapshot:
    url: str
    title: str
    text: str
    refs: int
    busy: bool
    modal: bool
    scroll_y: int
    scroll_max: int
    waited: float = 0.0
    names: dict[str, str] = field(default_factory=dict)  # ref -> 'button "New shipment"'

    @property
    def digest(self) -> str:
        return hashlib.sha1((self.url + self.text).encode()).hexdigest()[:10]

    def render(self) -> str:
        head = f"URL: {self.url}   TITLE: {self.title}   SCROLL: {self.scroll_y}/{self.scroll_max}px"
        if self.busy:
            head += "   (still loading)"
        return head + "\n" + self.text


def _ref_names(text: str) -> dict[str, str]:
    names: dict[str, str] = {}
    for part in text.split("[e")[1:]:
        if "]" not in part:
            continue
        num, rest = part.split("]", 1)
        if num.isdigit():
            names["e" + num] = rest.split(" | ")[0].split("\n")[0].strip()
    return names


class BrowserHub:
    """Owns the one Chromium process. Each session gets its own isolated context."""

    def __init__(self) -> None:
        self._pw = None
        self.browser: Browser | None = None

    async def start(self) -> None:
        self._pw = await async_playwright().start()
        self.browser = await self._pw.chromium.launch(args=["--disable-dev-shm-usage", "--no-sandbox"])

    async def stop(self) -> None:
        if self.browser:
            await self.browser.close()
        if self._pw:
            await self._pw.stop()


class DemoBrowser:
    def __init__(self, hub: BrowserHub, base_url: str, on_frame: Callable[[str], Awaitable[None]]):
        self.hub = hub
        self.base_url = base_url.rstrip("/")
        self.on_frame = on_frame
        self.ctx: BrowserContext | None = None
        self.page: Page | None = None
        self.last: Snapshot | None = None
        self._cdp = None
        self._host = urlparse(self.base_url).netloc
        self.blocked: list[str] = []

    async def open(self) -> None:
        assert self.hub.browser
        self.ctx = await self.hub.browser.new_context(viewport=VIEWPORT, device_scale_factor=1)
        # The agent may only load the demo product. Every other host is blocked.
        await self.ctx.route("**/*", self._guard)
        await self.ctx.add_init_script(CURSOR_JS)
        self.page = await self.ctx.new_page()
        await self.page.goto(f"{self.base_url}/product/#/dashboard")
        await self.page.wait_for_load_state("networkidle")
        await self._start_screencast()

    async def _guard(self, route) -> None:
        url = route.request.url
        if urlparse(url).netloc == self._host and "/product/" in urlparse(url).path:
            await route.continue_()
        else:
            self.blocked.append(url)
            await route.abort()

    async def _start_screencast(self) -> None:
        self._cdp = await self.ctx.new_cdp_session(self.page)

        async def frame(params):
            try:
                await self._cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})
            except PWError:
                return
            await self.on_frame(params["data"])

        self._cdp.on("Page.screencastFrame", lambda p: asyncio.ensure_future(frame(p)))
        await self._cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 70, "maxWidth": 1280, "maxHeight": 800})

    async def close(self) -> None:
        try:
            if self.ctx:
                await self.ctx.close()
        except PWError:
            pass

    # ---------- reading ----------
    async def snapshot(self) -> Snapshot:
        assert self.page
        await self.page.evaluate(SETTLE_JS)
        raw = await self.page.evaluate(SNAPSHOT_JS)
        # A loading indicator means the view is not there yet: wait for it (max 5 s).
        waited = 0.0
        while raw["busy"] and waited < 5:
            await asyncio.sleep(0.4)
            waited += 0.4
            await self.page.evaluate(SETTLE_JS)
            raw = await self.page.evaluate(SNAPSHOT_JS)
        snap = Snapshot(raw["url"], raw["title"], raw["text"], raw["refs"], raw["busy"], raw["modal"],
                        raw["scroll"]["y"], raw["scroll"]["max"], round(waited, 1), _ref_names(raw["text"]))
        self.last = snap
        return snap

    async def screenshot_b64(self) -> str:
        assert self.page
        data = await self.page.screenshot(type="jpeg", quality=75)
        return base64.b64encode(data).decode()

    # ---------- acting ----------
    def _loc(self, ref: str):
        assert self.page
        return self.page.locator(f'[data-wt-ref="{ref}"]')

    async def _box(self, ref: str):
        loc = self._loc(ref)
        if await loc.count() == 0:
            raise StaleRef(ref)
        await loc.scroll_into_view_if_needed(timeout=2000)
        return loc, await loc.bounding_box()

    async def point(self, ref: str) -> bool:
        """Move the cursor to an element and ring it, the way a presenter points."""
        try:
            _, b = await self._box(ref)
        except (StaleRef, PWError):
            return False
        if not b:
            return False
        await self.page.evaluate("b => { window.__wt?.move(b.x + b.width/2, b.y + b.height/2); window.__wt?.ring(b); }", b)
        return True

    async def _glide(self, ref: str):
        loc, b = await self._box(ref)
        if b:
            await self.page.evaluate("b => window.__wt?.move(b.x + b.width/2, b.y + b.height/2)", b)
            await asyncio.sleep(0.5)
            await self.page.evaluate("() => window.__wt?.press()")
        return loc

    async def click(self, ref: str) -> None:
        loc = await self._glide(ref)
        await loc.click(timeout=3000)

    async def type(self, ref: str, text: str, submit: bool = False) -> None:
        loc = await self._glide(ref)
        kind = (await loc.get_attribute("type") or "").lower()
        if kind in ("date", "time", "datetime-local", "month", "week", "color", "range"):
            # Typing key by key into these garbles the value (a year of 61207). Fill sets it whole.
            await loc.fill(text[:40], timeout=3000)
        else:
            await loc.click(timeout=3000)
            await loc.fill("")
            await loc.press_sequentially(text[:200], delay=30)
        if submit:
            await loc.press("Enter")

    async def select(self, ref: str, option: str) -> None:
        loc = await self._glide(ref)
        await loc.select_option(label=option, timeout=3000)

    async def scroll(self, direction: str) -> None:
        await self.page.mouse.move(700, 450)
        await self.page.mouse.wheel(0, 520 if direction == "down" else -520)
        await asyncio.sleep(0.4)

    async def press(self, key: str) -> None:
        await self.page.keyboard.press(key)

    async def set_chaos(self, flags: dict) -> None:
        await self.page.evaluate("f => window.__haulbase && window.__haulbase.setChaos(f)", flags)

    async def reset(self) -> None:
        await self.page.evaluate("() => window.__haulbase && window.__haulbase.reset()")
