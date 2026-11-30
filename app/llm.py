"""One chat client for several OpenAI-compatible providers, tried in order.

Gemini answers first because it is fast and its free tier allows the most
tokens per minute. Groq takes over on a rate limit, a 5xx or a timeout, so a
busy provider costs a retry, not a dead demo.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass, field

import httpx


@dataclass
class Provider:
    name: str
    base_url: str
    model: str
    key_env: str
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return os.environ.get(self.key_env, "")


PROVIDERS = [
    Provider("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", os.environ.get("WT_GEMINI_MODEL", "gemini-3.5-flash-lite"),
             "GEMINI_API_KEY", {"reasoning_effort": "low"}),
    # Same key, other model: its own capacity, so a 503 on the first rarely hits both.
    Provider("gemini-2", "https://generativelanguage.googleapis.com/v1beta/openai", os.environ.get("WT_GEMINI_FALLBACK", "gemini-flash-lite-latest"),
             "GEMINI_API_KEY", {"reasoning_effort": "low"}),
    Provider("groq", "https://api.groq.com/openai/v1", os.environ.get("WT_GROQ_MODEL", "openai/gpt-oss-120b"),
             "GROQ_API_KEY", {"reasoning_effort": "low"}),
    # Groq's free tier allows 8k tokens a minute per model, so a second model doubles the headroom.
    Provider("groq-2", "https://api.groq.com/openai/v1", os.environ.get("WT_GROQ_FALLBACK", "openai/gpt-oss-20b"),
             "GROQ_API_KEY", {"reasoning_effort": "low"}),
]
VISION = Provider("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", os.environ.get("WT_VISION_MODEL", "gemini-3.5-flash-lite"), "GEMINI_API_KEY")


@dataclass
class Reply:
    message: dict
    provider: str
    model: str
    ms: int
    tokens_in: int
    tokens_out: int
    fell_back_from: list[str]


class LLMError(Exception):
    pass


# Google's documented value for function calls that were not produced by this Gemini model.
SKIP_SIGNATURE = "skip_thought_signature_validator"
PLAN_TIMEOUT = 8.0  # a planning call normally takes 1 to 2 s; past 8 s the next provider is faster


def _for_provider(messages: list[dict], p: Provider) -> list[dict]:
    """Make one history valid for whichever provider gets it.

    Gemini 3 wants a thought signature on every earlier function call, and it only
    accepts its own. Calls from another model (a fallback step) get the skip value.
    Other providers get the history without Google's extra fields.
    """
    google = "googleapis" in p.base_url
    out = []
    for m in messages:
        made_by = m.get("_model")
        m = {k: v for k, v in m.items() if k != "_model"}
        if m.get("tool_calls"):
            calls = []
            for c in m["tool_calls"]:
                c = {k: v for k, v in c.items() if k != "extra_content"} if (not google or made_by != p.model) else dict(c)
                if google and "extra_content" not in c:
                    c["extra_content"] = {"google": {"thought_signature": SKIP_SIGNATURE}}
                calls.append(c)
            m["tool_calls"] = calls
        out.append(m)
    return out


class LLM:
    def __init__(self, providers: list[Provider] | None = None, timeout: float = 20.0):
        self.providers = [p for p in (providers or PROVIDERS) if p.key]
        self.http = httpx.AsyncClient(timeout=timeout)
        # Providers that hit a rate limit are skipped until this time.
        self.cooldown: dict[str, float] = {}

    @property
    def available(self) -> bool:
        return bool(self.providers)

    async def chat(self, messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 700) -> Reply:
        failed: list[str] = []
        now = time.time()
        order = sorted(self.providers, key=lambda p: self.cooldown.get(p.name, 0) > now)
        for p in order:
            body = {"model": p.model, "messages": _for_provider(messages, p), "max_tokens": max_tokens, "temperature": 0.4, **p.extra}
            if tools:
                body["tools"] = tools
                body["tool_choice"] = "required"
            t0 = time.perf_counter()
            try:
                r = await self.http.post(f"{p.base_url}/chat/completions", json=body, timeout=PLAN_TIMEOUT,
                                         headers={"Authorization": f"Bearer {p.key}"})
                if r.status_code in (500, 503):  # overloaded: one quick retry before falling back
                    await asyncio.sleep(0.4)
                    r = await self.http.post(f"{p.base_url}/chat/completions", json=body, timeout=PLAN_TIMEOUT,
                                             headers={"Authorization": f"Bearer {p.key}"})
                if r.status_code == 400 and "reasoning" in r.text:
                    body.pop("reasoning_effort", None)
                    p.extra.pop("reasoning_effort", None)
                    r = await self.http.post(f"{p.base_url}/chat/completions", json=body, timeout=PLAN_TIMEOUT,
                                             headers={"Authorization": f"Bearer {p.key}"})
                # gpt-oss on Groq sometimes answers in plain text although a tool call is required,
                # and Groq rejects that. Try again once, then allow a text answer (the agent checks it).
                for choice in ("required", "auto"):
                    if not (r.status_code == 400 and "tool_use_failed" in r.text and tools):
                        break
                    body["tool_choice"] = choice
                    r = await self.http.post(f"{p.base_url}/chat/completions", json=body, timeout=PLAN_TIMEOUT,
                                             headers={"Authorization": f"Bearer {p.key}"})
            except httpx.HTTPError as e:
                failed.append(f"{p.name}: {type(e).__name__}")
                continue
            if r.status_code == 429:  # quotas are per model: skip this one for a while
                self.cooldown[p.name] = time.time() + 30
            if r.status_code != 200:
                detail = re.sub(r"\s+", " ", r.text)[:160]
                print(f"[llm] {p.name} HTTP {r.status_code}: {detail}", flush=True)
                failed.append(f"{p.name}: HTTP {r.status_code}")
                continue
            data = r.json()
            choice = (data.get("choices") or [{}])[0]
            msg = dict(choice.get("message") or {})
            msg["_model"] = p.model  # who wrote these tool calls; see _for_provider
            usage = data.get("usage") or {}
            return Reply(msg, p.name, p.model, int((time.perf_counter() - t0) * 1000),
                         usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), failed)
        raise LLMError("; ".join(failed) or "no provider configured")

    async def look(self, screenshot_b64: str, question: str) -> tuple[str, int]:
        """Answer a question about a screenshot (for charts and anything not in the DOM)."""
        if not VISION.key:
            return "Vision is not configured.", 0
        t0 = time.perf_counter()
        body = {
            "model": VISION.model,
            "max_tokens": 300,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "This is a screenshot of a web app. Answer in at most three short sentences, "
                                         "reading exact numbers and labels from the image. If it is not visible, say so.\n\nQuestion: " + question},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + screenshot_b64}},
            ]}],
        }
        try:
            r = await self.http.post(f"{VISION.base_url}/chat/completions", json=body,
                                     headers={"Authorization": f"Bearer {VISION.key}"})
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"] or ""
        except (httpx.HTTPError, KeyError, IndexError) as e:
            text = f"Could not read the screenshot ({type(e).__name__})."
        return text.strip(), int((time.perf_counter() - t0) * 1000)

    async def transcribe(self, audio: bytes, filename: str, prompt: str) -> tuple[str, int]:
        """Speech to text with Whisper on Groq. The prompt primes product words (HB-1042, Rhein Cargo)."""
        key = os.environ.get("GROQ_API_KEY", "")
        if not key:
            raise LLMError("speech to text is not configured")
        t0 = time.perf_counter()
        r = await self.http.post(
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {key}"},
            data={"model": "whisper-large-v3-turbo", "language": "en", "prompt": prompt, "response_format": "json", "temperature": "0"},
            files={"file": (filename, audio)},
        )
        if r.status_code != 200:
            raise LLMError(f"transcription failed: HTTP {r.status_code}")
        return r.json().get("text", "").strip(), int((time.perf_counter() - t0) * 1000)

    async def speak(self, text: str, voice: str = "Kore") -> tuple[bytes | None, int]:
        """Text to speech with Gemini. Returns WAV bytes, or None so the page falls back to the browser voice."""
        key = os.environ.get("GEMINI_API_KEY", "")
        if not key:
            return None, 0
        model = os.environ.get("WT_TTS_MODEL", "gemini-3.8-flash-lite-tts")
        t0 = time.perf_counter()
        body = {
            "contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}},
        }
        try:
            r = await self.http.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                                     params={"key": key}, json=body)
            r.raise_for_status()
            part = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
        except (httpx.HTTPError, KeyError, IndexError):
            return None, int((time.perf_counter() - t0) * 1000)
        import base64

        audio = base64.b64decode(part["data"])
        mime = part.get("mimeType", "")
        if "wav" not in mime:
            audio = _pcm_to_wav(audio, _rate(mime))
        return audio, int((time.perf_counter() - t0) * 1000)

    async def close(self) -> None:
        await self.http.aclose()


def _rate(mime: str) -> int:
    for part in mime.split(";"):
        if "rate=" in part:
            try:
                return int(part.split("=")[1])
            except ValueError:
                pass
    return 24000


def _pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    import struct

    header = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    return header + b"data" + struct.pack("<I", len(pcm)) + pcm
