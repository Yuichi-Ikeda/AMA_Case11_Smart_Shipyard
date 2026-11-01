// Demo overlay injected into every page (Playwright add_init_script).
// Draws a presenter cursor with click ripples, highlight boxes with labels, a caption band with a chapter
// label, full-screen title cards and a "time skipped" badge. Everything lives in a shadow root so the page's
// CSS cannot affect it, and pointer events pass through to the page.
(() => {
  if (window.top !== window || window.__demo) return;

  const CSS = `
:host { all: initial; }
* { box-sizing: border-box; }
.layer { position: fixed; inset: 0; pointer-events: none; }
.ui { font-family: "Segoe UI Variable Text", "Segoe UI", "Helvetica Neue", Arial, sans-serif; }
.show { opacity: 1 !important; }

#cursor { position: fixed; left: 0; top: 0; width: 28px; height: 28px; z-index: 60;
  transform: translate(-200px, -200px); filter: drop-shadow(0 2px 3px rgba(0,0,0,.45)); transition: opacity .3s ease; }
#cursor.hidden { opacity: 0; }
.ripple { position: fixed; width: 44px; height: 44px; margin: -22px 0 0 -22px; border-radius: 50%; z-index: 59;
  border: 3px solid rgba(255,185,0,.95); background: rgba(255,185,0,.22); animation: ripple .65s ease-out forwards; }
@keyframes ripple { from { transform: scale(.25); opacity: 1; } to { transform: scale(1.5); opacity: 0; } }

.hl { position: fixed; z-index: 10; opacity: 0; transition: opacity .35s ease; border: 3px solid var(--c, #ffb900);
  border-radius: 10px; box-shadow: 0 0 0 4px rgba(255,185,0,.22), 0 0 24px rgba(255,185,0,.5); }
.hl.dim { box-shadow: 0 0 0 4px rgba(255,185,0,.22), 0 0 24px rgba(255,185,0,.5), 0 0 0 300vmax rgba(8,16,34,.45); }
.tag { position: fixed; z-index: 12; opacity: 0; transition: opacity .35s ease; padding: 5px 13px; border-radius: 999px;
  background: #0b1a33; color: #ffd166; border: 1.5px solid rgba(255,209,102,.8); font-size: 15px; font-weight: 600;
  white-space: nowrap; box-shadow: 0 6px 18px rgba(0,0,0,.3); }

#band { position: fixed; left: 0; right: 0; bottom: 0; height: 0; z-index: 30; display: none; align-items: center;
  gap: 18px; padding: 0 28px; background: linear-gradient(180deg, #0d1f3c 0%, #0a1830 100%);
  border-top: 2px solid #ffb900; color: #fff; }
#band.on { display: flex; }
#chapter { flex: 0 0 auto; max-width: 300px; font-size: 13px; font-weight: 700; letter-spacing: 1.6px;
  text-transform: uppercase; color: #ffd166; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#chapter:empty { display: none; }
#bandcap { flex: 1 1 auto; text-align: center; font-size: 19px; line-height: 1.3; font-weight: 500;
  text-wrap: balance; opacity: 0; transition: opacity .2s ease; }
#floatcap { position: fixed; left: 50%; bottom: 22px; transform: translateX(-50%); z-index: 30; width: max-content;
  max-width: 80%; padding: 8px 20px 9px; border-radius: 12px; background: rgba(8,12,24,.82); color: #fff;
  font-size: 20px; line-height: 1.35; font-weight: 500; text-align: center; text-wrap: balance; opacity: 0;
  transition: opacity .2s ease; }

#badge { position: fixed; top: 12px; left: 50%; transform: translateX(-50%); z-index: 50; padding: 6px 14px;
  border-radius: 999px; background: rgba(11,26,51,.92); color: #fff; font-size: 14px; font-weight: 600; opacity: 0;
  transition: opacity .3s ease; border: 1.5px solid rgba(255,209,102,.8); }

.card { position: absolute; inset: 0; z-index: 40; opacity: 0; transition: opacity .8s ease; color: #fff; display: flex;
  flex-direction: column; justify-content: center; padding: 0 88px;
  background: radial-gradient(1100px 600px at 88% 10%, rgba(0,120,212,.35), transparent 60%),
              radial-gradient(900px 600px at 0% 100%, rgba(80,230,255,.16), transparent 60%),
              linear-gradient(135deg, #07142b 0%, #0c2550 55%, #123a78 100%); }
.card .bar { width: 72px; height: 5px; border-radius: 3px; background: #ffb900; margin-bottom: 20px; }
.card .kicker { font-size: 15px; letter-spacing: 3px; font-weight: 700; color: #ffd166; text-transform: uppercase;
  margin-bottom: 14px; }
.card h1 { font-size: 46px; line-height: 1.12; margin: 0 0 18px; font-weight: 700; letter-spacing: -.5px; }
.card h2 { font-size: 26px; line-height: 1.25; margin: 0 0 26px; font-weight: 500; color: #cfe0ff; }
.card .chips { display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 28px; }
.card .chip { padding: 7px 15px; border-radius: 999px; background: rgba(255,255,255,.1);
  border: 1px solid rgba(255,255,255,.24); font-size: 16px; }
.card .grid { display: grid; grid-template-columns: repeat(var(--cols, 4), 1fr); gap: 14px; margin: 4px 0 28px; }
.card .cell { padding: 14px 16px; border-radius: 14px; background: rgba(255,255,255,.08);
  border: 1px solid rgba(255,255,255,.18); font-size: 16px; line-height: 1.38; }
.card .cell b { display: block; color: #ffd166; font-size: 13px; letter-spacing: 1.4px; margin-bottom: 6px;
  text-transform: uppercase; }
.card .foot { font-size: 14px; line-height: 1.5; color: #a9c1e8; }
.card.image { padding: 0; align-items: center; background: #ffffff; overflow: hidden; }
.card.image img { max-width: 100%; max-height: 100%; object-fit: contain; transform-origin: 50% 50%;
  transition: transform var(--zoom-ms, 6000ms) ease-in-out; }
`;

  const CURSOR = '<svg width="28" height="28" viewBox="0 0 30 30"><path d="M5 3 L5 24 L10.3 18.9 L14.2 27.2 L18 25.5 ' +
    'L14.2 17.4 L21.6 17.4 Z" fill="#fff" stroke="#1a1a1a" stroke-width="1.7" stroke-linejoin="round"/></svg>';

  const S = { host: null, root: null, x: -200, y: -200, cursorHidden: false, caption: "", chapter: "", band: 0,
    items: new Map(), seq: 0 };
  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const nextFrame = (fn) => requestAnimationFrame(() => requestAnimationFrame(fn));

  function mount() {
    if (S.host && S.host.isConnected) return S.root;
    if (!document.documentElement) return null;
    const host = document.createElement("demo-overlay");
    host.setAttribute("style", "all: initial !important; position: fixed !important; inset: 0 !important; " +
      "width: 100vw !important; height: 100vh !important; margin: 0 !important; padding: 0 !important; " +
      "border: 0 !important; background: transparent !important; overflow: visible !important; " +
      "pointer-events: none !important; z-index: 2147483647 !important; display: block !important;");
    // A manual popover lives in the browser's top layer, so modal <dialog> elements cannot cover the overlay.
    if (typeof host.showPopover === "function") host.setAttribute("popover", "manual");
    const root = host.attachShadow({ mode: "open" });
    root.innerHTML = `<style>${CSS}</style><div class="layer ui" id="marks"></div>` +
      `<div id="band" class="ui"><div id="chapter"></div><div id="bandcap"></div></div>` +
      `<div id="floatcap" class="ui"></div><div id="badge" class="ui"></div>` +
      `<div class="layer ui" id="cards"></div><div id="cursor">${CURSOR}</div>`;
    document.documentElement.appendChild(host);
    if (!document.getElementById("demo-overlay-style")) {
      const style = document.createElement("style");
      style.id = "demo-overlay-style";
      style.textContent = "demo-overlay::backdrop { display: none !important; }";
      (document.head || document.documentElement).appendChild(style);
    }
    S.host = host;
    S.root = root;
    raise();
    applyCursor();
    applyBand();
    return root;
  }
  const el = (id) => (mount() ? S.root.getElementById(id) : null);

  // Re-enters the top layer above anything opened later (modal dialogs, popovers).
  function raise() {
    const host = S.host;
    if (!host || typeof host.showPopover !== "function" || !host.isConnected) return;
    try {
      if (host.matches(":popover-open")) host.hidePopover();
      host.showPopover();
    } catch (error) {
      // Not supported in this document: the z-index still applies.
    }
  }
  const showModal = HTMLDialogElement.prototype.showModal;
  HTMLDialogElement.prototype.showModal = function (...args) {
    const result = showModal.apply(this, args);
    raise();
    return result;
  };

  function applyCursor() {
    const c = S.root && S.root.getElementById("cursor");
    if (!c) return;
    c.style.transform = `translate(${S.x - 5}px, ${S.y - 3}px)`;
    c.classList.toggle("hidden", S.cursorHidden);
  }

  // Highlights follow their target every animation frame (scrolling containers, late layout shifts). They are
  // clipped to the visible part of the target's scroll container and hidden while it is scrolled out of view.
  function scrollerOf(el) {
    let box = el.parentElement;
    while (box && box !== document.body && box !== document.documentElement) {
      if (/(auto|scroll)/.test(getComputedStyle(box).overflowY) && box.scrollHeight > box.clientHeight + 1) return box;
      box = box.parentElement;
    }
    return null;
  }
  function visibleRect(it, r) {
    const c = it.scroller && it.scroller.isConnected ? it.scroller.getBoundingClientRect()
      : { top: 0, left: 0, right: innerWidth, bottom: innerHeight };
    const left = Math.max(r.left, c.left), right = Math.min(r.right, c.right);
    const top = Math.max(r.top, c.top), bottom = Math.min(r.bottom, c.bottom, innerHeight - S.band);
    return { left, top, right, bottom, width: right - left, height: bottom - top };
  }
  function update(it) {
    if (!it.target.isConnected) return;
    const r = it.target.getBoundingClientRect();
    const v = visibleRect(it, r);
    const key = `${v.left},${v.top},${v.width},${v.height}`;
    if (key !== it.last) {
      it.last = key;
      const hidden = v.width <= 4 || v.height < Math.min(24, r.height * 0.4);
      it.nodes.forEach((n) => { n.style.visibility = hidden ? "hidden" : ""; });
      if (!hidden) it.place(v);
    }
  }
  function loop() {
    for (const it of S.items.values()) update(it);
    requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);

  function track(target, nodes, place, group) {
    const id = ++S.seq;
    const it = { target, nodes, place, group, last: "", scroller: scrollerOf(target) };
    S.items.set(id, it);
    update(it);
    nextFrame(() => nodes.forEach((n) => n.classList.add("show")));
    return id;
  }

  function highlight(target, opts = {}) {
    const marks = el("marks");
    const pad = opts.pad ?? 6;
    const box = document.createElement("div");
    box.className = "hl" + (opts.dim ? " dim" : "");
    if (opts.color) box.style.setProperty("--c", opts.color);
    marks.appendChild(box);
    const nodes = [box];
    let tag = null;
    if (opts.label) {
      tag = document.createElement("div");
      tag.className = "tag";
      tag.textContent = opts.label;
      marks.appendChild(tag);
      nodes.push(tag);
    }
    const place = (r) => {
      const x = r.left - pad, y = r.top - pad, w = r.width + pad * 2, h = r.height + pad * 2;
      Object.assign(box.style, { left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px` });
      if (!tag) return;
      const tw = tag.offsetWidth, th = tag.offsetHeight, gap = 10;
      const pos = opts.labelPos || "top";
      let tx = x + w / 2 - tw / 2, ty;
      if (pos === "right") { tx = x + w + gap; ty = y + h / 2 - th / 2; }
      else if (pos === "left") { tx = x - gap - tw; ty = y + h / 2 - th / 2; }
      else if (pos === "bottom") { ty = y + h + gap; }
      else if (pos === "inside") { tx = x + w - tw - 8; ty = y + 8; }
      else { ty = y - th - gap; if (ty < 8) ty = y + h + gap; }
      tx = Math.max(8, Math.min(tx, innerWidth - tw - 8));
      ty = Math.max(8, Math.min(ty, innerHeight - S.band - th - 8));
      Object.assign(tag.style, { left: `${tx}px`, top: `${ty}px` });
    };
    return track(target, nodes, place, opts.group || "hl");
  }

  function remove(id) {
    const it = S.items.get(id);
    if (!it) return;
    S.items.delete(id);
    it.nodes.forEach((n) => { n.classList.remove("show"); setTimeout(() => n.remove(), 400); });
  }
  function clear(group) {
    for (const [id, it] of [...S.items]) if (!group || it.group === group) remove(id);
  }

  function applyBand() {
    const band = S.root && S.root.getElementById("band");
    if (!band) return;
    band.classList.toggle("on", S.band > 0);
    band.style.height = `${S.band}px`;
    // Pages can reserve the band with CSS such as `height: calc(100vh - var(--demo-band, 0px))`.
    document.documentElement.style.setProperty("--demo-band", `${S.band}px`);
    S.root.getElementById("cards").style.bottom = `${S.band}px`;
    S.root.getElementById("chapter").textContent = S.chapter;
    caption(S.caption);
  }
  function setBand(px) {
    S.band = Math.max(0, px | 0);
    mount();
    applyBand();
  }
  function chapter(text) {
    S.chapter = text || "";
    mount();
    applyBand();
  }
  function caption(text) {
    S.caption = text || "";
    if (!S.root) return;
    const inBand = S.band > 0;
    const target = S.root.getElementById(inBand ? "bandcap" : "floatcap");
    const other = S.root.getElementById(inBand ? "floatcap" : "bandcap");
    other.classList.remove("show");
    if (!S.caption) { target.classList.remove("show"); return; }
    target.textContent = S.caption;
    target.classList.add("show");
  }

  function badge(text, ms = 1800) {
    const b = el("badge");
    b.textContent = text;
    b.classList.add("show");
    clearTimeout(S.badgeTimer);
    S.badgeTimer = setTimeout(() => b.classList.remove("show"), ms);
  }

  function showCard(html, ms = 800, cls = "") {
    const c = document.createElement("div");
    c.className = `card ui ${cls}`.trim();
    c.innerHTML = html;
    c.style.transitionDuration = `${ms}ms`;
    el("cards").appendChild(c);
    if (ms <= 0) c.classList.add("show");
    else nextFrame(() => c.classList.add("show"));
    return new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
  }
  function hideCards(ms = 800) {
    for (const c of [...el("cards").children]) {
      c.style.transitionDuration = `${ms}ms`;
      c.classList.remove("show");
      setTimeout(() => c.remove(), ms + 50);
    }
    return new Promise((resolve) => setTimeout(resolve, ms));
  }
  // Pans and zooms the image of the top card so that (cx, cy) (percentages of the image) moves to the centre.
  function zoomCard(scale, cx = 50, cy = 50, ms = 6000) {
    const img = el("cards").querySelector(".card:last-child img");
    if (!img) return;
    const tx = -scale * (cx / 100 - 0.5) * 100, ty = -scale * (cy / 100 - 0.5) * 100;
    img.style.setProperty("--zoom-ms", `${ms}ms`);
    img.style.transform = `translate(${tx}%, ${ty}%) scale(${scale})`;
  }

  function setCursor(x, y) {
    mount();
    S.x = x;
    S.y = y;
    applyCursor();
  }
  function hideCursor(hidden = true) {
    mount();
    S.cursorHidden = hidden;
    applyCursor();
  }
  // Glides along a gentle arc; the first appearance enters from the lower right.
  function moveCursor(x, y, ms = 700) {
    mount();
    const fresh = S.x < -100;
    const x0 = fresh ? x + 160 : S.x, y0 = fresh ? y + 120 : S.y;
    const dx = x - x0, dy = y - y0, bend = 0.1;
    S.cursorHidden = false;
    const t0 = performance.now();
    return new Promise((resolve) => {
      const step = (now) => {
        const t = Math.min(1, (now - t0) / ms), e = ease(t), arc = Math.sin(Math.PI * e) * bend;
        S.x = x0 + dx * e - dy * arc;
        S.y = y0 + dy * e + dx * arc;
        applyCursor();
        if (t < 1) requestAnimationFrame(step); else resolve();
      };
      requestAnimationFrame(step);
    });
  }
  function ripple(x = S.x, y = S.y) {
    const r = document.createElement("div");
    r.className = "ripple";
    r.style.left = `${x}px`;
    r.style.top = `${y}px`;
    el("marks").appendChild(r);
    setTimeout(() => r.remove(), 700);
  }

  // Smoothly scrolls the nearest scrollable ancestor so that `target` sits at `block` ("start", "center",
  // "end" or "nearest"), `offset` pixels from that edge. Works for nested scroll containers.
  function scrollIntoView(target, block = "center", ms = 900, offset = 12) {
    let box = target.parentElement;
    while (box && box !== document.body) {
      const style = getComputedStyle(box);
      if (/(auto|scroll)/.test(style.overflowY) && box.scrollHeight > box.clientHeight + 1) break;
      box = box.parentElement;
    }
    const scroller = box && box !== document.body ? box : document.scrollingElement;
    const outer = scroller === document.scrollingElement
      ? { top: 0, height: innerHeight - S.band } : scroller.getBoundingClientRect();
    const r = target.getBoundingClientRect();
    const visibleHeight = Math.min(outer.height, innerHeight - S.band - outer.top);
    let delta;
    if (block === "start") delta = r.top - outer.top - offset;
    else if (block === "end") delta = r.bottom - (outer.top + visibleHeight) + offset;
    else if (block === "nearest") {
      if (r.top < outer.top + offset) delta = r.top - outer.top - offset;
      else if (r.bottom > outer.top + visibleHeight - offset) delta = r.bottom - (outer.top + visibleHeight) + offset;
      else delta = 0;
    } else delta = r.top + r.height / 2 - (outer.top + visibleHeight / 2);
    const start = scroller.scrollTop;
    const goal = Math.max(0, Math.min(start + delta, scroller.scrollHeight - scroller.clientHeight));
    const t0 = performance.now();
    return new Promise((resolve) => {
      if (Math.abs(goal - start) < 1) { resolve(goal); return; }
      const step = (now) => {
        const t = Math.min(1, (now - t0) / ms);
        scroller.scrollTop = start + (goal - start) * ease(t);
        if (t < 1) requestAnimationFrame(step); else resolve(goal);
      };
      requestAnimationFrame(step);
    });
  }

  window.__demo = { mount, highlight, remove, clear, caption, chapter, setBand, badge, showCard, hideCards, zoomCard,
    setCursor, hideCursor, moveCursor, ripple, scrollIntoView };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mount, { once: true });
  else mount();
})();
