// Walkthrough client: shows the agent's screen, plays its voice, listens for yours.
// Voice in: a simple energy VAD starts a recording when you speak and stops after
// 0.8 s of quiet; the clip goes to Whisper. Speaking over the agent cuts it off.
// Voice out: each sentence is fetched as audio while the previous one plays.

const $ = s => document.querySelector(s);
const screen = $("#screen"), stateEl = $("#agent-state"), urlEl = $("#url");
let ws = null, started = false, agentState = "idle";

// ---------- connection ----------
function connect(withVoice) {
  ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onopen = () => setState("connecting");
  ws.onclose = () => { setState("idle", "call ended"); $("#mic").disabled = true; $("#say-input").disabled = true; };
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.type === "frame") screen.src = "data:image/jpeg;base64," + m.data;
    else if (m.type === "ready") {
      $("#start").hidden = true;
      $("#say-input").disabled = false; $("#say-form button").disabled = false;
      send({ type: "start", persona: $("#persona").value });
      if (withVoice) micOn();
    }
    else if (m.type === "say") { bubble("agent", m.text, m.evidence); voice.enqueue(m.text); }
    else if (m.type === "user_text") bubble("user", m.text);
    else if (m.type === "agent_state") setState(m.state);
    else if (m.type === "log") step(m);
    else if (m.type === "snapshot") { $("#sees").textContent = m.text; urlEl.textContent = "haulbase.example" + m.url.replace(/^\/#/, "").replace(/^\/?index\.html/, ""); step({ kind: "snap", title: `Read the page: ${m.refs} elements, ${m.chars} characters`, detail: m.title + (m.modal ? " · a dialog is open" : "") }); }
    else if (m.type === "stats") $("#stats").textContent = `${m.turns} turns · ${m.llm_calls} model calls · ${m.actions} actions · ${m.blocked} blocked`;
    else if (m.type === "notice" || m.type === "busy") bubble("note", m.text);
  };
}
function send(m) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(m)); }

function setState(s, label) {
  agentState = s;
  const shown = voice && voice.busy() && s === "listening" ? "speaking" : s;
  stateEl.className = "state " + shown;
  const stop = document.getElementById("stop"); if (stop) stop.hidden = !(shown === "speaking" || shown === "thinking");
  stateEl.textContent = label || { connecting: "connecting…", thinking: "thinking", listening: "listening", speaking: "speaking", idle: "not connected" }[shown] || shown;
}

// ---------- transcript and step log ----------
function bubble(who, text, evidence) {
  const d = document.createElement("div");
  d.className = "msg " + who;
  d.textContent = text;
  if (evidence && evidence.length && !(evidence.length === 1 && evidence[0] === "conversation")) {
    const ev = document.createElement("div"); ev.className = "ev";
    evidence.forEach(e => { const s = document.createElement("span"); s.textContent = e; ev.append(s); });
    d.append(ev);
  }
  const t = $("#transcript"); t.append(d); t.scrollTop = t.scrollHeight;
}

function step(m) {
  const d = document.createElement("div");
  d.className = "step " + m.kind + (m.ok === false ? " bad" : "");
  const label = { llm: "plan", action: "act", say: "say", guard: "guard", look: "look", chaos: "chaos", barge: "barge-in", error: "error", snap: "read" }[m.kind] || m.kind;
  d.innerHTML = `<div class="h"><span class="k"></span><span class="t"></span><span class="ms"></span></div><div class="d"></div>`;
  d.querySelector(".k").textContent = label;
  d.querySelector(".t").textContent = m.title;
  d.querySelector(".ms").textContent = m.ms != null ? m.ms + " ms" : "";
  d.querySelector(".d").textContent = m.detail || "";
  const p = $("#steps"); p.append(d); p.scrollTop = p.scrollHeight;
}

// ---------- voice out ----------
// One voice for the whole call. The browser's own voice is the default: no quota, no delay.
// ?voice=server uses the server's TTS; if it fails once, the call switches to the browser
// voice for good, so the voice never changes mid-call.
const voice = (() => {
  const queue = []; let playing = null, epoch = 0;
  let useServer = new URLSearchParams(location.search).get("voice") === "server";
  let chosen = null;
  function pickVoice() {
    if (chosen || !("speechSynthesis" in window)) return chosen;
    const all = speechSynthesis.getVoices();
    const prefer = ["Google US English", "Samantha", "Microsoft Aria Online (Natural) - English (United States)",
                    "Microsoft Jenny Online (Natural) - English (United States)", "Karen", "Daniel"];
    chosen = prefer.map(n => all.find(v => v.name === n)).find(Boolean)
          || all.find(v => v.lang === "en-US") || all.find(v => v.lang && v.lang.startsWith("en")) || null;
    return chosen;
  }
  if ("speechSynthesis" in window) speechSynthesis.onvoiceschanged = pickVoice;
  async function fetchAudio(text) {
    if (!useServer) return null;
    try {
      const r = await fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
      if (r.status !== 200) { useServer = false; return null; }
      return URL.createObjectURL(await r.blob());
    } catch { useServer = false; return null; }
  }
  function speakBrowser(text) {
    return new Promise(res => {
      if (!("speechSynthesis" in window)) return res();
      const u = new SpeechSynthesisUtterance(text); u.rate = 1.05; u.onend = res; u.onerror = res;
      const v = pickVoice(); if (v) { u.voice = v; u.lang = v.lang; }
      window.__wtUtterance = u;  // Chrome can drop an utterance that is garbage-collected mid-sentence
      speechSynthesis.speak(u);
    });
  }
  async function pump() {
    if (playing || !queue.length) { if (!playing) { lastSpokeAt = performance.now(); setState(agentState); } return; }
    const item = queue.shift(); const my = epoch;
    playing = item; setState(agentState);
    const url = await item.audio;
    if (my !== epoch) return;
    if (url) {
      const a = new Audio(url); item.el = a;
      await new Promise(res => { a.onended = res; a.onerror = res; a.play().catch(res); });
    } else await speakBrowser(item.text);
    if (my !== epoch) return;
    playing = null; pump();
  }
  return {
    enqueue(text) { queue.push({ text, audio: fetchAudio(text) }); pump(); },
    stop() { epoch++; queue.length = 0; lastSpokeAt = performance.now(); if (playing && playing.el) playing.el.pause(); playing = null; if ("speechSynthesis" in window) speechSynthesis.cancel(); setState(agentState); },
    busy() { return !!playing || queue.length > 0; },
    current() { return playing ? playing.text : ""; },
  };
})();

// ---------- voice in ----------
let mic = null, lastSpokeAt = 0;
// Without headphones the mic hears Ava, and browsers do not cancel their own speech output.
// So by default she is not interrupted by voice while she talks: use Stop or the space bar.
const headphones = () => $("#headphones").checked;
async function micOn() {
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    const ctx = new AudioContext(); const src = ctx.createMediaStreamSource(stream);
    const an = ctx.createAnalyser(); an.fftSize = 1024; src.connect(an);
    mic = { stream, ctx, an, rec: null, chunks: [], speaking: false, quietSince: 0, startAt: 0, floor: 0.01, on: true };
    $("#mic").disabled = false; $("#mic").classList.add("on"); $("#mic").textContent = "Mic on";
    $("#headphones").onchange();
    loop();
  } catch (e) {
    $("#mic-note").textContent = "No microphone access. You can type instead.";
    $("#mic").disabled = true;
  }
}
function micToggle() {
  if (!mic) return micOn();
  mic.on = !mic.on;
  mic.stream.getTracks().forEach(t => (t.enabled = mic.on));
  $("#mic").classList.toggle("on", mic.on); $("#mic").textContent = mic.on ? "Mic on" : "Mic off";
}

function loop() {
  if (!mic) return;
  const buf = new Float32Array(mic.an.fftSize); mic.an.getFloatTimeDomainData(buf);
  let sum = 0; for (const v of buf) sum += v * v;
  const rms = Math.sqrt(sum / buf.length);
  $("#level").style.width = Math.min(100, rms * 700) + "%";
  const now = performance.now();
  if (!mic.speaking) mic.floor = mic.floor * 0.98 + rms * 0.02;
  // While Ava speaks, demand a louder voice so her own audio does not trigger a barge-in.
  const thr = Math.max(0.018, mic.floor * 3) * (voice.busy() ? 2.2 : 1);
  const deaf = !headphones() && (voice.busy() || now - lastSpokeAt < 400);  // 400 ms for the room echo to die down
  if (deaf && mic.speaking) { mic.speaking = false; mic.rec && mic.rec.stop(); mic.rec = null; }
  if (mic.on && !deaf && rms > thr) {
    mic.quietSince = 0;
    if (!mic.speaking) startUtterance(now);
  } else if (mic.speaking) {
    if (!mic.quietSince) mic.quietSince = now;
    if (now - mic.quietSince > 800) endUtterance(now);
  }
  requestAnimationFrame(loop);
}

function startUtterance(now) {
  mic.speaking = true; mic.startAt = now; mic.chunks = [];
  mic.wasBusy = voice.busy() || agentState === "thinking";
  if (mic.wasBusy) { mic.echoOf = voice.current(); voice.stop(); send({ type: "interrupt" }); }
  const type = MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "";
  mic.rec = new MediaRecorder(mic.stream, type ? { mimeType: type } : undefined);
  mic.rec.ondataavailable = e => e.data.size && mic.chunks.push(e.data);
  mic.rec.onstop = null;
  mic.rec.start();
}

const NOISE = /^(thank you\.?|thanks for watching\.?|you|bye\.?|\.|okay\.?)$/i;
function endUtterance(now) {
  mic.speaking = false;
  const dur = now - mic.startAt - 800, interrupted = mic.wasBusy, echoOf = (mic.echoOf || "").toLowerCase();
  const rec = mic.rec; mic.rec = null;
  rec.onstop = async () => {
    if (dur < 350) return;
    const blob = new Blob(mic.chunks, { type: rec.mimeType || "audio/webm" });
    const fd = new FormData(); fd.append("audio", blob, "speech.webm");
    setState("thinking", "transcribing…");
    try {
      const r = await fetch("/api/stt", { method: "POST", body: fd });
      const j = await r.json();
      const text = (j.text || "").trim();
      if (!r.ok) { bubble("note", j.error || "Could not transcribe."); setState("listening"); return; }
      if (!text || NOISE.test(text)) { setState("listening"); return; }
      // Drop clips that are just Ava's own voice picked up by the microphone.
      const words = text.toLowerCase().match(/[a-z']+/g) || [];
      if (echoOf && words.length && words.filter(w => echoOf.includes(w)).length / words.length > 0.8) { setState("listening"); return; }
      send({ type: "user", text, interrupted });
    } catch { setState("listening"); }
  };
  rec.stop();
}

// ---------- controls ----------
$("#go-voice").onclick = () => { if (!started) { started = true; primeAudio(); connect(true); } };
$("#go-text").onclick = () => { if (!started) { started = true; primeAudio(); connect(false); $("#mic").disabled = false; } };
$("#mic").onclick = micToggle;
function stopAva() {
  if (!voice.busy() && agentState !== "thinking") return;
  voice.stop(); send({ type: "interrupt" });
}
$("#stop").onclick = stopAva;
document.addEventListener("keydown", e => {
  if (e.code === "Space" && document.activeElement.tagName !== "INPUT" && started) { e.preventDefault(); stopAva(); }
});
$("#headphones").onchange = () => {
  $("#mic-note").textContent = headphones() ? "Talk any time. Talking over Ava interrupts her." : "Ava stops listening while she talks. Press Stop or the space bar to cut in.";
};
$("#say-form").onsubmit = e => {
  e.preventDefault();
  const t = $("#say-input").value.trim(); if (!t) return;
  voice.stop();
  send({ type: "user", text: t });
  $("#say-input").value = "";
};
$("#try").addEventListener("click", e => {
  if (e.target.tagName !== "BUTTON" || !ws) return;
  voice.stop(); send({ type: "user", text: e.target.textContent });
});
document.querySelectorAll("[data-chaos]").forEach(cb => cb.onchange = () => {
  const flags = {}; document.querySelectorAll("[data-chaos]").forEach(x => (flags[x.dataset.chaos] = x.checked));
  send({ type: "chaos", flags });
});
$("#reset").onclick = () => { document.querySelectorAll("[data-chaos]").forEach(x => (x.checked = false)); send({ type: "reset" }); };
document.querySelectorAll(".tabs [data-tab]").forEach(b => b.onclick = () => {
  document.querySelectorAll(".tabs [data-tab]").forEach(x => x.classList.toggle("on", x === b));
  $("#steps").hidden = b.dataset.tab !== "steps"; $("#sees").hidden = b.dataset.tab !== "sees";
});
// Browsers only play audio after a user gesture; a silent clip on the start click unlocks it.
function primeAudio() { try { const a = new Audio("data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA="); a.play().catch(() => {}); } catch {} }
