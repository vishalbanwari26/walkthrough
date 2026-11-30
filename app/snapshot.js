// Reads the live page into a compact text snapshot for the model.
// Every element the agent can act on gets a short ref (e1, e2, ...) stored in a
// data attribute, so an action names a ref instead of a CSS selector.
// Refs are rebuilt on every read, so a renamed or moved button is simply found
// again by what it says, not by where it used to be.
() => {
  document.querySelectorAll("[data-wt-ref]").forEach(e => e.removeAttribute("data-wt-ref"));
  let n = 0;
  const lines = [];
  const vw = innerWidth, vh = innerHeight;
  const clean = s => (s || "").replace(/\s+/g, " ").trim();
  const cut = (s, k = 120) => (s.length > k ? s.slice(0, k - 1) + "…" : s);

  const visible = el => {
    if (el.closest("[hidden]") || (el.id || "").startsWith("wt-")) return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || +cs.opacity === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const offscreen = el => {
    const r = el.getBoundingClientRect();
    return r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw;
  };

  const INTERACTIVE = "a[href], button, input, select, textarea, canvas, [role=button], [role=link], [role=checkbox], [role=tab], [role=menuitem]";
  const role = el => {
    const r = el.getAttribute("role");
    if (r) return r;
    const t = el.tagName.toLowerCase();
    if (t === "a") return "link";
    if (t === "button") return "button";
    if (t === "select") return "combobox";
    if (t === "textarea") return "textbox";
    if (t === "canvas") return "canvas";
    if (t === "input") {
      const ty = (el.type || "text").toLowerCase();
      if (ty === "checkbox" || ty === "radio") return ty;
      if (ty === "submit" || ty === "button") return "button";
      return ty === "text" ? "textbox" : `textbox(${ty})`;
    }
    return t;
  };
  const name = el => {
    const aria = el.getAttribute("aria-label");
    if (aria) return clean(aria);
    const lb = el.getAttribute("aria-labelledby");
    if (lb) return clean(lb.split(" ").map(id => document.getElementById(id)?.innerText).join(" "));
    if (el.id) { const l = document.querySelector(`label[for="${el.id}"]`); if (l) return clean(l.innerText); }
    const wrap = el.closest("label");
    if (wrap && wrap !== el) {
      // Label text without the control's own value (a select's options, for example).
      const c = wrap.cloneNode(true);
      c.querySelectorAll("select, input, textarea").forEach(x => x.remove());
      const t = clean(c.textContent); if (t) return t;
    }
    if (["INPUT", "TEXTAREA"].includes(el.tagName) && el.placeholder) return clean(el.placeholder);
    return clean(el.innerText || el.value || el.title || el.alt || "");
  };
  const state = el => {
    const s = [];
    if (el.disabled) s.push("disabled");
    if (el.tagName === "SELECT") {
      s.push(`value="${el.selectedOptions[0]?.text || ""}"`);
      const opts = [...el.options].map(o => o.text);
      s.push(`options=[${cut(opts.join(", "), 160)}]`);
    } else if (el.type === "checkbox" || el.type === "radio") s.push(el.checked ? "checked" : "unchecked");
    else if (["INPUT", "TEXTAREA"].includes(el.tagName)) s.push(`value="${cut(el.value, 60)}"`);
    const ex = el.getAttribute("aria-expanded"); if (ex) s.push(`expanded=${ex}`);
    if (el.tagName === "CANVAS") s.push("(pixels only: call look() to read it)");
    if (offscreen(el)) s.push("(off screen: scroll to reach)");
    return s.length ? " " + s.join(" ") : "";
  };
  const ref = el => { const r = "e" + (++n); el.setAttribute("data-wt-ref", r); return r; };
  const control = el => `[${ref(el)}] ${role(el)} "${cut(name(el), 80)}"${state(el)}`;

  const INLINE = new Set(["B", "I", "EM", "STRONG", "SPAN", "SMALL", "BR", "CODE"]);
  const hasControl = el => !!el.querySelector(INTERACTIVE);

  const table = t => {
    const head = [...t.querySelectorAll("thead th")].map(th => clean(th.innerText));
    const rows = [...t.querySelectorAll("tbody tr")].filter(visible);
    lines.push(`table (${rows.length} rows): ${head.join(" | ")}`);
    rows.slice(0, 14).forEach(tr => {
      const cells = [...tr.children].map(td => {
        const cs = [...td.querySelectorAll(INTERACTIVE)].filter(visible);
        if (!cs.length) return clean(td.innerText);
        const rest = td.cloneNode(true);
        rest.querySelectorAll(INTERACTIVE).forEach(x => x.remove());
        return [clean(rest.textContent), ...cs.map(control)].filter(Boolean).join(" ");
      });
      lines.push("  row: " + cells.join(" | "));
    });
    if (rows.length > 14) lines.push(`  … ${rows.length - 14} more rows (use search or filter)`);
  };

  const walk = el => {
    if (!visible(el)) return;
    const tag = el.tagName;
    if (["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"].includes(tag)) return;
    if (el.matches(INTERACTIVE)) { lines.push(control(el)); return; }
    if (/^H[1-3]$/.test(tag)) {
      const inner = [...el.querySelectorAll(INTERACTIVE)].filter(visible);
      lines.push(`heading "${cut(clean(el.innerText))}"`);
      inner.forEach(c => lines.push(control(c)));
      return;
    }
    if (tag === "TABLE") { table(el); return; }
    if (tag === "DL") {
      [...el.querySelectorAll("dt")].forEach(dt => lines.push(`${clean(dt.innerText)}: ${cut(clean(dt.nextElementSibling?.innerText))}`));
      return;
    }
    if (el.getAttribute("role") === "status") { const t = clean(el.innerText); if (t) lines.push(`status "${cut(t)}"`); return; }
    // A block whose children are only inline text becomes one text line.
    const kids = [...el.children];
    if (!hasControl(el) && kids.every(k => INLINE.has(k.tagName))) {
      const t = clean(el.innerText);
      if (t) lines.push(`text "${cut(t, 220)}"`);
      return;
    }
    // A label's own text already names the control inside it, so skip it here.
    const labelled = tag === "LABEL" && hasControl(el);
    for (const node of el.childNodes) {
      if (node.nodeType === 3) { const t = clean(node.textContent); if (t && !labelled) lines.push(`text "${cut(t, 220)}"`); }
      else if (node.nodeType === 1) walk(node);
    }
  };

  const modal = [...document.querySelectorAll('[aria-modal="true"], dialog[open]')].find(visible);
  if (modal) {
    lines.push(`MODAL OPEN "${name(modal)}": it blocks the page behind it until closed.`);
    walk(modal);
  } else {
    walk(document.body);
  }
  const busy = !!document.querySelector('[aria-busy="true"]');
  return {
    url: location.pathname.replace(/^.*\/product\//, "/") + location.hash,
    title: document.title,
    scroll: { y: Math.round(scrollY), max: Math.max(0, document.documentElement.scrollHeight - vh) },
    busy,
    modal: !!modal,
    refs: n,
    text: lines.join("\n"),
  };
}
