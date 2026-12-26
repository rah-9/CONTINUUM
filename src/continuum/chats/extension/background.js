// SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
// Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
//
// The link between the pages and Continuum on this computer (chats/browser_host.py). The
// browser starts Continuum when it is needed; it stops again after a minute without use.
"use strict";
const HOST = "com.continuum.chats", IDLE = 60_000;
const waiting = new Map();
let port = null, next = 1, timer = null;

function connect() {
  if (port) return port;
  port = chrome.runtime.connectNative(HOST);
  port.onMessage.addListener((message) => {
    const id = message.id_, call = waiting.get(id);
    if (!call) return;
    if (message.piece !== undefined && !message.error) {
      call.text += message.piece;                      // a long chat comes in pieces
      if (message.more) return;
      message = { text: call.text, note: message.note };
    }
    waiting.delete(id);
    call.done(message);
  });
  port.onDisconnect.addListener(() => {
    const why = chrome.runtime.lastError ? chrome.runtime.lastError.message : "closed";
    port = null;
    for (const call of waiting.values()) call.done({ error: "not-connected", why });
    waiting.clear();
  });
  return port;
}

function ask(message) {
  clearTimeout(timer);
  timer = setTimeout(() => { if (port && !waiting.size) { port.disconnect(); port = null; } }, IDLE);
  return new Promise((done) => {
    const id = next++;
    waiting.set(id, { text: "", done });
    try { connect().postMessage({ ...message, id_: id }); }
    catch (error) { waiting.delete(id); done({ error: "not-connected", why: String(error) }); }
  });
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (sender.id !== chrome.runtime.id || !["save", "list", "load"].includes(message.do)) return false;
  ask(message).then(reply);
  return true;
});

chrome.action.onClicked.addListener((tab) => {
  chrome.tabs.sendMessage(tab.id, { do: "open" }).catch(() => {});   // not one of the chat pages
});
