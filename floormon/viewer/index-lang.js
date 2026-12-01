/**
 * index-lang.js — wires the TH/EN toggle button in index.html (T-09d).
 *
 * Mirrors app-lang.js but for the standalone viewer page.
 * WHY separate file: CSP 'self' forbids inline scripts.
 */
(function () {
  "use strict";

  function wireLangBtn() {
    var btn = document.getElementById("indexLangBtn");
    if (!btn) return;

    function updateLabel() {
      var current = (typeof window.getLang === "function") ? window.getLang() : "th";
      btn.textContent = current === "th" ? "EN" : "TH";
    }

    btn.addEventListener("click", function () {
      if (typeof window.getLang !== "function" || typeof window.setLang !== "function") return;
      var next = window.getLang() === "th" ? "en" : "th";
      window.setLang(next);
      updateLabel();
      if (typeof window.refreshLabels === "function") {
        window.refreshLabels();
      }
    });

    updateLabel();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireLangBtn);
  } else {
    wireLangBtn();
  }
}());
