/**
 * app-lang.js — wires the TH/EN toggle button in app.html header (T-09d).
 *
 * Loaded AFTER all other scripts so window.t / window.setLang from i18n.js
 * are guaranteed to be present.  The button's click handler updates the whole
 * page via setLang() → applyI18n() and also re-draws the floor plan labels
 * (viewer.js exports refreshLabels if available).
 *
 * WHY separate file: CSP 'self' forbids inline scripts; this file keeps the
 * lang-toggle logic cleanly isolated from the core i18n module.
 */
(function () {
  "use strict";

  function wireLangBtn() {
    var btn = document.getElementById("appLangBtn");
    if (!btn) return;

    // Update button label to show the OTHER language (the one you can switch to).
    function updateLabel() {
      var current = (typeof window.getLang === "function") ? window.getLang() : "th";
      btn.textContent = current === "th" ? "EN" : "TH";
    }

    btn.addEventListener("click", function () {
      if (typeof window.getLang !== "function" || typeof window.setLang !== "function") return;
      var next = window.getLang() === "th" ? "en" : "th";
      window.setLang(next);  // sets lang + persists + calls applyI18n()
      updateLabel();
    });

    updateLabel();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireLangBtn);
  } else {
    wireLangBtn();
  }
}());
