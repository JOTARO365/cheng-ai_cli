/**
 * tests/floormon/viewer/test_chat.mjs — the team chat state model (chat.js).
 *
 * Frames fed in are the golden protocol v1 samples, so a changed key fails here.
 * Without a document, chat.js only defines its model.
 *
 * Run:
 *   node --test tests/floormon/viewer/test_chat.mjs
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join, dirname } from "node:path";
import vm from "node:vm";

const __dirname = dirname(fileURLToPath(import.meta.url));
const VIEWER = join(__dirname, "..", "..", "..", "floormon", "viewer");
const GOLDEN = JSON.parse(readFileSync(
  join(__dirname, "..", "..", "fixtures", "golden", "protocol_v1.json"), "utf-8"));
const SOURCE = readFileSync(join(VIEWER, "chat.js"), "utf-8");

const context = { window: {} };
vm.runInNewContext(SOURCE, context);
const { createChatModel, parseIncident } = context.window.vissanicChat;

const ME = "w-me";
const READY = {
  ...GOLDEN.chat_ready,
  nick: ME,
  channels: [
    { name: "#alerts", write: false },
    ...GOLDEN.chat_ready.channels,             // #it-help, writable
  ],
};
const msg = (over = {}) => ({ ...GOLDEN.chat_msg, ...over });
// Objects made inside the vm have another realm's prototype.
const plain = (value) => JSON.parse(JSON.stringify(value));

function connected(channel = "#it-help") {
  const model = createChatModel();
  model.receive(READY);
  model.select(channel);
  model.setOpen(true);
  return model;
}

function sendDraft(model, text) {
  model.state.drafts[model.state.current] = text;
  return model.send();
}

test("golden chat_ready: connected with the listed channels and rights", () => {
  const model = createChatModel();
  assert.equal(model.state.link, "wait");
  model.receive(READY);
  assert.equal(model.state.link, "on");
  assert.equal(model.state.nick, ME);
  assert.equal(model.state.name, GOLDEN.chat_ready.name);
  assert.deepEqual(plain(model.state.channels), [
    { name: "#alerts", write: false }, { name: "#it-help", write: true }]);
});

test("golden chat_msg: stored with its name; unread until looked at", () => {
  const model = connected("#alerts");
  model.receive(msg());
  const [entry] = model.state.messages["#it-help"];
  assert.equal(entry.text, GOLDEN.chat_msg.text);
  assert.equal(entry.name, GOLDEN.chat_msg.name);
  assert.equal(entry.nick, GOLDEN.chat_msg.nick);
  assert.equal(entry.ts, GOLDEN.chat_msg.ts);
  assert.equal(model.totalUnread(), 1);
  model.select("#it-help");
  assert.equal(model.totalUnread(), 0);
});

test("messages arriving while the drawer is closed count as unread", () => {
  const model = connected();
  model.setOpen(false);
  model.receive(msg());
  model.receive(msg());
  assert.equal(model.totalUnread(), 2);
  model.setOpen(true);
  assert.equal(model.totalUnread(), 0);
});

test("send produces the golden chat_send and waits for the echo", () => {
  const model = connected();
  const frame = sendDraft(model, "  " + GOLDEN.chat_send.text + " ");
  assert.deepEqual(plain(frame), GOLDEN.chat_send);
  assert.ok(model.state.pending);
  assert.equal(model.state.drafts["#it-help"].trim(), GOLDEN.chat_send.text, "kept until echoed");
  assert.equal(model.send(), null, "one message in flight at a time");
  model.receive(msg({ nick: ME }));
  assert.equal(model.state.pending, null);
  assert.equal(model.state.drafts["#it-help"], "");
  assert.equal(model.state.messages["#it-help"].at(-1).own, true);
  assert.equal(model.totalUnread(), 0);
});

test("another person's message does not confirm mine", () => {
  const model = connected();
  sendDraft(model, "mine");
  model.receive(msg({ nick: "w-other" }));
  assert.ok(model.state.pending);
  assert.equal(model.state.drafts["#it-help"], "mine");
});

test("golden error frame: hint shown, text kept for another try", () => {
  const model = connected();
  sendDraft(model, "keep me");
  model.receive(GOLDEN.error_forbidden);
  assert.equal(model.state.hint, "forbidden");
  assert.equal(model.state.pending, null);
  assert.equal(model.state.drafts["#it-help"], "keep me");
  assert.ok(model.send(), "can send again");
});

test("read-only channel, empty text and no connection never send", () => {
  const alerts = connected("#alerts");
  assert.equal(sendDraft(alerts, "x"), null);
  assert.equal(sendDraft(connected(), "   "), null);
  const down = connected();
  down.closed();
  assert.equal(sendDraft(down, "x"), null);
});

test("a drop with a message in flight says it is unconfirmed", () => {
  const model = connected();
  sendDraft(model, "lost?");
  model.receive({ ...GOLDEN.error_forbidden, code: "irc_unavailable" });
  model.closed();
  assert.equal(model.state.link, "down");
  assert.equal(model.state.hint, "unconfirmed");
  assert.equal(model.state.drafts["#it-help"], "lost?");
});

test("reconnecting marks the gap in every channel", () => {
  const model = createChatModel();
  model.receive(READY);
  assert.equal(model.state.messages["#it-help"], undefined, "no gap note the first time");
  model.closed();
  model.connecting();
  model.receive(READY);
  for (const name of ["#alerts", "#it-help"]) {
    assert.equal(model.state.messages[name].at(-1).gap, true);
  }
  assert.equal(model.totalUnread(), 0);
});

test("wrong protocol version stops, and stays stopped", () => {
  const model = connected();
  model.receive(msg({ v: 999 }));
  assert.equal(model.state.link, "version");
  model.closed();
  model.connecting();
  assert.equal(model.state.link, "version");
});

test("messages for channels the user was not given are ignored", () => {
  const model = connected();
  model.receive(msg({ channel: "#it-ops" }));
  assert.equal(model.state.messages["#it-ops"], undefined);
});

test("history per channel is bounded", () => {
  const model = connected();
  for (let i = 0; i < 250; i++) model.receive(msg({ text: "m" + i }));
  const list = model.state.messages["#it-help"];
  assert.equal(list.length, 200);
  assert.equal(list.at(-1).text, "m249");
});

test("bot text shows verified names instead of web nicks", () => {
  const model = connected();
  model.receive(msg({ nick: "w-aa11", name: "Somchai" }));
  model.receive(msg({ nick: "cheng-bot", name: "", text: "[echo] w-aa11: hi w-zz99" }));
  model.receive(msg({ nick: "w-bb22", name: "", text: "ask w-aa11" }));
  const [, bot, person] = model.state.messages["#it-help"];
  assert.equal(bot.text, "[echo] Somchai: hi w-zz99");
  assert.equal(person.text, "ask w-aa11", "people's own words are left alone");
});

test("incident cards come only from #alerts", () => {
  const text = "[INCIDENT 1f2e-33] sw-core DOWN";
  assert.deepEqual(plain(parseIncident({ channel: "#alerts", text })),
    { id: "1f2e-33", text: "sw-core DOWN", closed: false });
  assert.equal(parseIncident({ channel: "#it-help", text }), null);
  assert.equal(parseIncident({ channel: "#alerts", text: "hello" }), null);
  for (const closed of ["Closed — resolved", "ปิดแล้ว — แก้ไขแล้ว"]) {
    assert.equal(parseIncident({ channel: "#alerts", text: "[INCIDENT a1] " + closed }).closed, true);
  }
});

test("security: text is never parsed as HTML", () => {
  for (const banned of ["innerHTML", "insertAdjacentHTML", "outerHTML", "eval("]) {
    assert.ok(!SOURCE.includes(banned), banned);
  }
});
