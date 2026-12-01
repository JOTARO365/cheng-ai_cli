/**
 * app-qr.js — a button that shows the QR code of a work order or a device, to
 * print and stick on.  The code only names a page; scanning it asks to sign in.
 *
 * Security (D19): textContent only; the picture comes from this server.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const shown = {};              // "order/3" -> {reason, page} while opened

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }

  function fill(node, key) {
    const open = shown[key];
    const [kind, id] = key.split("/");
    const parts = [el("button", {
      className: "btn", type: "button", textContent: t(open ? "qr.hide" : "qr.show"),
      onclick: async () => {
        if (shown[key]) {
          delete shown[key];
        } else {
          try {
            shown[key] = (await global.apiFetch("/api/v1/qr")).data;
          } catch (err) {
            shown[key] = { reason: String(err.code || err.message || "") };
          }
        }
        fill(node, key);
      },
    })];
    if (open && open.reason) {
      const text = t("qr.err_" + open.reason);
      parts.push(el("div", { className: "fe-msg bad", textContent: text === "qr.err_" + open.reason ? open.reason : text }));
    } else if (open) {
      const address = open.page + "#" + (kind === "order" ? "wo=" : "d=") + id;
      parts.push(el("img", { className: "qr-img", alt: t("qr.alt"), src: "/api/v1/qr/" + kind + "/" + encodeURIComponent(id) + ".svg" }),
        el("div", { className: "sub qr-address", textContent: address }), el("div", { className: "sub", textContent: t("qr.note") }));
    }
    node.replaceChildren(...parts);
  }

  /** kind: "order" with a number, or "device" with its id. */
  function box(kind, id) {
    const node = el("div", { className: "qr-box" });
    fill(node, kind + "/" + id);
    return node;
  }

  global.qrViews = { box };
})(window);
