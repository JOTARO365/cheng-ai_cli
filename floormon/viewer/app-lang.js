/**
 * app-lang.js — the TH / EN switch in the app.html header (T-09d).
 *
 * Each button picks its own language and the one in use is marked.
 * A separate file because CSP 'self' forbids inline scripts.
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
