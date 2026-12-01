/* app-links.js — leader-line overlay (T-09c).
 * Ported from docs/prototypes/blueprint-app.html.
 * Draws animated blueprint lines from the active nav element to each
 * [data-link] card in the visible view.  Runs as a plain script after
 * the DOM is ready; has no external deps.
 * D19: no innerHTML, no eval.  textContent used for SVG text.
 */
(function () {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const LN = document.getElementById("links");
  const LT = document.getElementById("linkTop");
  if (!LN || !LT) return;

  let linkSource = null;

  /* Returns visible [data-link] elements inside the active view. */
  function targetsOf(view) {
    return [...view.querySelectorAll("[data-link]")].filter(t => t.offsetParent);
  }

  /* Routes are axis-aligned polylines (blueprint style).
   * Top tabs drop down then run sideways;
   * sidebar links run right then down. */
  function routeFromTab(src, d, i) {
    const s = src.getBoundingClientRect();
    if (src.classList.contains("feat")) {
      /* feature bar button at the top */
      const sx = s.left + s.width / 2;
      const lane = s.bottom + 14 + i * 7;   /* stagger so lines don't overlap */
      const tx = Math.min(d.left + 28 + i * 6, d.right - 12);
      return [[sx, s.bottom], [sx, lane], [tx, lane], [tx, d.top]];
    }
    /* settings sidebar link */
    const sy = s.top + s.height / 2;
    const lane = s.right + 10 + i * 7;
    const ty = Math.max(d.top + 14, Math.min(d.top + 22 + i * 4, d.bottom - 8));
    return [[s.right, sy], [lane, sy], [lane, ty], [d.left, ty]];
  }

  /* Route between two already-placed components (elbow or straight). */
  function routeBetween(s, d) {
    if (d.top >= s.bottom - 2) {
      /* next component is below */
      const a = Math.max(s.left, d.left), b = Math.min(s.right, d.right);
      if (b - a > 24) {
        const x = (a + b) / 2;
        return [[x, s.bottom], [x, d.top]];
      }
      const cx = s.left + s.width / 2;
      const dx = d.left + d.width / 2;
      const mid = (s.bottom + d.top) / 2;
      return [[cx, s.bottom], [cx, mid], [dx, mid], [dx, d.top]];
    }
    if (d.left >= s.right - 2) {
      /* next component is to the right */
      const a = Math.max(s.top, d.top), b = Math.min(s.bottom, d.bottom);
      if (b - a > 24) {
        const y = (a + b) / 2;
        return [[s.right, y], [d.left, y]];
      }
      const cy = s.top + s.height / 2;
      const dy = d.top + d.height / 2;
      const mid = (s.right + d.left) / 2;
      return [[s.right, cy], [mid, cy], [mid, dy], [d.left, dy]];
    }
    return null;
  }

  /* True when an axis-aligned polyline passes through rectangle r. */
  function crosses(pts, r) {
    const L = r.left + 3, R = r.right - 3, T = r.top + 3, B = r.bottom - 3;
    for (let k = 1; k < pts.length; k++) {
      const [x1, y1] = pts[k - 1], [x2, y2] = pts[k];
      const minx = Math.min(x1, x2), maxx = Math.max(x1, x2);
      const miny = Math.min(y1, y2), maxy = Math.max(y1, y2);
      if (maxx >= L && minx <= R && maxy >= T && miny <= B) return true;
    }
    return false;
  }

  /* Gap between two DOMRects (0 if they overlap). */
  const gap = (a, b) =>
    Math.max(0, a.top - b.bottom, b.top - a.bottom) +
    Math.max(0, a.left - b.right, b.left - a.right);

  /* If a direct line from the tab crosses an already-linked component,
   * start from that component instead (chain: tab -> A -> B).  This
   * prevents lines from overlapping placed cards. */
  function planRoute(src, d, i, placed, others) {
    const direct = routeFromTab(src, d, i);
    const blockers = placed.filter(p => crosses(direct, p.rect));
    if (!blockers.length) return direct;
    blockers.sort((a, b) => gap(a.rect, d) - gap(b.rect, d));
    for (const b of blockers) {
      const r = routeBetween(b.rect, d);
      if (r && !others.some(o => o !== d && o !== b.rect && crosses(r, o))) return r;
    }
    return routeBetween(blockers[0].rect, d) || direct;
  }

  /* Create an SVG element with given attributes in p (default: LN). */
  function svgEl(tag, attrs, p) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    (p || LN).appendChild(e);
    return e;
  }

  function drawLinks(animate) {
    LN.replaceChildren();
    LT.replaceChildren();
    document.querySelectorAll(".linked").forEach(x => x.classList.remove("linked"));

    const view = document.querySelector(".view:not([hidden])");
    if (!linkSource || !view || !linkSource.offsetParent) return;

    const ts = targetsOf(view);
    if (!ts.length) return;

    const rects = ts.map(t => t.getBoundingClientRect());
    const placed = [];

    ts.forEach((t, i) => {
      const pts = planRoute(linkSource, rects[i], i, placed, rects);
      placed.push({ rect: rects[i] });

      const pathD = "M" + pts.map(p => p.join(" ")).join("L");
      const endPt = pts[pts.length - 1];

      const base = svgEl("path", { d: pathD, class: "base" });
      const flow = svgEl("path", { d: pathD, class: "flow" });

      svgEl("circle", { cx: endPt[0], cy: endPt[1], r: 3.5, class: "end" }, LT);
      svgEl("circle", { cx: endPt[0], cy: endPt[1], r: 3.5, class: "pulse" }, LT);

      // data-link stores an i18n key; translate it if window.t is available.
      const rawLink = t.dataset.link;
      const label = (typeof window.t === "function") ? window.t(rawLink) : rawLink;
      const w = label.length * 6.4 + 14;
      const g = svgEl("g", { class: "tag" }, LT);
      const tr = t.getBoundingClientRect();
      const lx = Math.min(tr.right - w - 4, endPt[0] + 8);
      const ly = tr.top - 9;
      svgEl("rect", { x: lx, y: ly, width: w, height: 17, rx: 3 }, g);
      /* D19: textContent only — no innerHTML */
      const textEl = svgEl("text", { x: lx + 7, y: ly + 12 }, g);
      textEl.textContent = label;

      const len = base.getTotalLength();
      const delay = animate ? i * 140 : 0;
      if (animate) {
        base.style.strokeDasharray = len;
        base.style.strokeDashoffset = len;
        base.getBoundingClientRect(); /* commit start state before transition */
        base.style.transition =
          `stroke-dashoffset .75s cubic-bezier(.6,0,.2,1) ${delay}ms`;
        base.style.strokeDashoffset = 0;
      }
      setTimeout(() => {
        flow.classList.add("live");
        g.classList.add("live");
        t.classList.add("linked");
      }, animate ? delay + 650 : 0);
    });
  }

  /* Redraw without animation (resize / scroll). */
  const relink = () => requestAnimationFrame(() => drawLinks(false));
  window.addEventListener("resize", relink);
  document.addEventListener("vissanic:langchange", relink);
  const mainEl = document.querySelector("main");
  if (mainEl) mainEl.addEventListener("scroll", relink, { passive: true });
  const trackEl = document.getElementById("track");
  if (trackEl) trackEl.addEventListener("scroll", relink, { passive: true });

  /* Wire every tab and sidebar link to become the linkSource.
   * Runs after a click so app-main.js has already switched the view. */
  function wireNav() {
    document.querySelectorAll(".feat, [data-view]").forEach(btn => {
      btn.addEventListener("click", function () {
        linkSource = this;
        /* small delay so the view is visible before we measure rects */
        requestAnimationFrame(() => drawLinks(true));
      });
    });
    /* Show lines for the initially-visible tab (ผังและสถานะ). */
    const initial = document.querySelector(".feat.on");
    if (initial) {
      linkSource = initial;
      requestAnimationFrame(() => drawLinks(false));
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireNav);
  } else {
    wireNav();
  }

  /* Public API for app-main.js (optional — links work without it). */
  window.appLinks = {
    redraw: relink,
    setSource: function (el) { linkSource = el; },
  };
}());
