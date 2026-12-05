/* The page at a wall socket (no sign-in).  It lists no device and shows no internal data.
   The words are chosen by the browser language between two fixed sets; the answer is only ever one of three words. */
(function () {
  "use strict";
  var th = (navigator.language || "").toLowerCase().indexOf("th") === 0;
  var T = th ? {
    title: "เพิ่งเสียบอุปกรณ์เข้าปลั๊กนี้?", help: "ถ้าคุณเพิ่งย้ายหรือเสียบเครื่องเข้าปลั๊กนี้ กดปุ่มด้านล่างเพื่อบอก IT ว่าเครื่องอยู่ที่นี่",
    codeLabel: "รหัสที่ติดบนเครื่อง (ถ้ามี)", send: "เครื่องอยู่ที่ปลั๊กนี้", wait: "ให้ IT มาดูให้",
    thanks: "ขอบคุณ ได้รับแล้ว", matched: "ขอบคุณ IT จะยืนยันให้อีกครั้ง", wait_: "ขอบคุณ IT จะมาดูให้", slow: "ลองใหม่ภายหลัง", fail: "ส่งไม่สำเร็จ"
  } : {
    title: "Just plugged a device in here?", help: "If you just moved or plugged a machine into this socket, press the button so IT knows it is here.",
    codeLabel: "The code on the machine (if any)", send: "The machine is at this socket", wait: "Ask IT to come and look",
    thanks: "Thank you, received", matched: "Thank you, IT will confirm it", wait_: "Thank you, IT will look", slow: "Try again later", fail: "Could not send"
  };
  var parts = location.pathname.split("/");
  var outlet = decodeURIComponent(parts[parts.length - 1] || "");
  function set(id, text) { document.getElementById(id).textContent = text; }
  set("locTitle", T.title); set("locHelp", T.help); set("locCodeLabel", T.codeLabel); set("locSend", T.send); set("locWait", T.wait);
  function send(waiting) {
    var body = { outlet: outlet, code: document.getElementById("locCode").value.trim(), waiting: waiting };
    fetch("/api/loc", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .then(function (r) { return r.status === 429 ? { data: { result: "slow" } } : r.json(); })
      .then(function (j) {
        var w = j && j.data && j.data.result;
        set("locDone", w === "matched" ? T.matched : w === "wait" ? T.wait_ : w === "slow" ? T.slow : T.thanks);
      })
      .catch(function () { set("locDone", T.fail); });
  }
  document.getElementById("locSend").addEventListener("click", function () { send(false); });
  document.getElementById("locWait").addEventListener("click", function () { send(true); });
})();
