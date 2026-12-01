/**
 * index-lang.js — the TH / EN switch of the standalone viewer page.
 * Same behaviour as app-lang.js, plus a redraw of the floor labels.
 */
(function () {
  "use strict";

  function wire() {
    var buttons = Array.prototype.slice.call(document.querySelectorAll("[data-lang-pick]"));
    if (!buttons.length || typeof window.getLang !== "function") return;

    function mark() {
      var current = window.getLang();
      buttons.forEach(function (b) {
        b.setAttribute("aria-pressed", String(b.getAttribute("data-lang-pick") === current));
      });
    }

    buttons.forEach(function (b) {
      b.addEventListener("click", function () {
        var picked = b.getAttribute("data-lang-pick");
        if (picked === window.getLang()) return;
        window.setLang(picked);   // sets + remembers + redraws the text
        mark();
        if (typeof window.refreshLabels === "function") window.refreshLabels();
      });
    });

    mark();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
}());
