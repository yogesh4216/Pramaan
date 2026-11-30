/* Scene runtime. URL params: d = scene duration (s), s = comma list of sentence start times (s),
   capture=1 → pause everything and let the recorder call window.seek(t) per frame.
   Elements declare when they animate with data-at="s2+0.4" / "end-1.5" / "1.2" (one entry per CSS animation). */
(() => {
  const P = new URLSearchParams(location.search);
  const D = parseFloat(P.get("d") || "15");
  const S = (P.get("s") || "0.3").split(",").map(Number);
  window.SCENE = { D, S, P };

  const time = (expr) => {
    const m = String(expr).trim().match(/^(s(\d+)|end|[\d.]+)\s*([+-]\s*[\d.]+)?$/);
    if (!m) return 0;
    let t = m[1] === "end" ? D : m[2] !== undefined ? (S[+m[2]] ?? S[S.length - 1]) : parseFloat(m[1]);
    if (m[3]) t += parseFloat(m[3].replace(/\s/g, ""));
    return Math.max(0, t);
  };
  window.T = time;

  document.querySelectorAll("[data-at]").forEach((el) => {
    el.style.animationDelay = el.dataset.at.split(",").map((e) => time(e) + "s").join(",");
  });

  const hooks = [];
  window.onSeekHook = (fn) => hooks.push(fn);
  window.seek = (t) => {
    for (const a of document.getAnimations()) { a.pause(); a.currentTime = t * 1000; }
    hooks.forEach((fn) => fn(t));
  };

  const capture = P.get("capture") === "1";
  requestAnimationFrame(() => {
    if (capture) { window.seek(0); }
    else { const t0 = performance.now(); const tick = () => { hooks.forEach((fn) => fn((performance.now() - t0) / 1000)); requestAnimationFrame(tick); }; tick(); }
    document.fonts.ready.then(() => { window.SCENE_READY = true; });
  });
})();
