// SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
// Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
//
// On chatgpt.com, claude.ai and gemini.google.com:
//  * the chat you have open is kept on this computer by Continuum, so that
//  * a new chat offers "Continue a chat from …": choose one and all of it is put into the
//    message box (a long one as an attached file). Nothing is sent until you press Enter.
(() => {
  "use strict";
  const SITES = {
    "chatgpt.com": { app: "chatgpt", chat: /\/c\/([\w-]+)/,
      composer: "#prompt-textarea, form [contenteditable='true'], form textarea",
      messages: "[data-message-author-role]",
      role: (e) => e.dataset.messageAuthorRole },
    "claude.ai": { app: "claude", chat: /\/chat\/([\w-]+)/,
      composer: "[data-testid='chat-input'], .ProseMirror[contenteditable='true'], [contenteditable='true']",
      messages: "[data-testid='user-message'], .font-claude-response, .font-claude-message",
      role: (e) => e.matches("[data-testid='user-message']") ? "user" : "assistant" },
    "gemini.google.com": { app: "gemini", chat: /\/app\/([\w-]+)/,
      composer: ".ql-editor[contenteditable='true'], rich-textarea [contenteditable='true']",
      messages: "user-query, model-response",
      role: (e) => e.matches("user-query") ? "user" : "assistant" },
  };
  const site = SITES[location.hostname];
  if (!site) return;
  const INLINE = 8_000;                    // characters; a longer chat is attached as a file
  const wait = (ms) => new Promise((done) => setTimeout(done, ms));
  const ask = (message) => chrome.runtime.sendMessage(message)
    .then((r) => r || { error: "not-connected" }, () => ({ error: "not-connected" }));
  const openChat = () => (site.chat.exec(location.pathname) || [])[1];
  const visible = (e) => e && e.getClientRects().length > 0;
  const composer = () => [...document.querySelectorAll(site.composer)].find(visible);

  let chats = [], open = false, busy = false, stale = true;

  // ---- keep the open chat -----------------------------------------------------------------
  let last = "";
  function shown() {
    return [...document.querySelectorAll(site.messages)]
      .filter((e) => !e.parentElement.closest(site.messages))
      .map((e) => ({ role: site.role(e), text: e.innerText.trim() })).filter((m) => m.text);
  }
  function save(id, raw) {
    if (!id) return;
    // the page's own data is complete; right after it arrives the page is still drawing
    const messages = !raw && openChat() === id ? shown() : [];
    const mark = id + messages.length + (messages.length ? messages.at(-1).text.length : 0);
    if (!raw && (!messages.length || mark === last)) return;
    last = raw ? "" : mark;
    ask({ do: "save", app: site.app, id, raw, visible: messages, now: Date.now(),
          title: document.title.replace(/\s+[-–|\\]\s+(Claude|ChatGPT|Gemini)$/i, "")
            .replace(/^(Claude|ChatGPT|Gemini|Google Gemini)$/i, "") });
  }
  window.addEventListener("message", ({ source, origin, data }) => {
    if (source === window && origin === location.origin && data && data.continuum === "chat"
        && /^[\w-]{1,120}$/.test(data.id)) save(data.id, data.raw);
  });
  let quiet = null;
  new MutationObserver(() => {
    clearTimeout(quiet);
    quiet = setTimeout(() => save(openChat()), 2_000);        // the reply is finished
  }).observe(document.documentElement, { childList: true, subtree: true, characterData: true });
  document.addEventListener("visibilitychange", () => { if (document.hidden) save(openChat()); else stale = true; });

  // ---- the option ---------------------------------------------------------------------------
  const holder = document.createElement("div");
  holder.id = "continuum-continue";
  const root = holder.attachShadow({ mode: "closed" });
  root.innerHTML = `<style>
    :host { all: initial; position: fixed; z-index: 2147483000; display: none; color-scheme: light dark;
      font: 14px/1.4 system-ui, sans-serif; color: light-dark(#1f1f1f, #ececec); }
    button { font: inherit; color: inherit; cursor: pointer; border: 0; background: none; }
    #offer { padding: 7px 14px; border-radius: 999px; white-space: nowrap;
      background: light-dark(#fff, #2f2f2f); border: 1px solid light-dark(#0002, #fff3);
      box-shadow: 0 1px 4px #0002; }
    #offer:hover { background: light-dark(#f4f4f4, #3a3a3a); }
    #panel { display: none; width: min(440px, 92vw); background: light-dark(#fff, #2a2a2a);
      border: 1px solid light-dark(#0002, #fff3); border-radius: 14px; box-shadow: 0 6px 28px #0004;
      padding: 10px; box-sizing: border-box; }
    input { width: 100%; box-sizing: border-box; font: inherit; color: inherit; padding: 7px 10px;
      border: 1px solid light-dark(#0003, #fff4); border-radius: 8px; background: transparent; }
    #chats { max-height: 300px; overflow: auto; margin-top: 6px; }
    #chats button { display: block; width: 100%; text-align: left; padding: 7px 10px; border-radius: 8px; }
    #chats button:hover, #chats button:focus-visible { background: light-dark(#0001, #fff2); }
    .title { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .about, #status { font-size: 12px; opacity: .7; }
    #status { padding: 4px 10px; }
    #status:empty { display: none; }
  </style>
  <button id="offer" aria-haspopup="dialog"></button>
  <div id="panel" role="dialog" aria-label="Continue a chat">
    <input type="search" placeholder="Search your chats" aria-label="Search your chats">
    <div id="chats"></div><div id="status" role="status"></div>
  </div>`;
  const $ = (q) => root.querySelector(q);
  const offer = $("#offer"), panel = $("#panel"), search = $("input"), status = $("#status");

  function place() {
    if (!holder.isConnected) document.documentElement.append(holder);
    const box = composer();
    const show = open || (!openChat() && box && !box.innerText?.trim() && !box.value);
    holder.style.display = show ? "block" : "none";
    if (!show) return;
    offer.style.display = open ? "none" : "";
    panel.style.display = open ? "block" : "none";
    const near = box && (box.closest("form, fieldset") || box).getBoundingClientRect();
    const size = holder.getBoundingClientRect();
    const left = near ? near.left + (open ? 0 : (near.width - size.width) / 2) : (innerWidth - size.width) / 2;
    const above = near ? near.top - size.height - 10 : innerHeight - size.height - 20;
    holder.style.left = `${Math.max(8, Math.min(left, innerWidth - size.width - 8))}px`;
    holder.style.top = `${Math.max(8, above)}px`;
  }
  async function refresh() {
    stale = false;
    const found = await ask({ do: "list", here: site.app });
    chats = found.chats || [];
    offer.textContent = chats.length ? `↪ Continue a chat from ${chats[0].app}` : "↪ Continue a chat";
    status.textContent = found.error ? "Continuum is not connected on this computer. " +
      "Run “continuum connect” once, then reload this page." : chats.length ? "" :
      "No chats yet. Open the chat you want to continue in the other app once, then come back.";
    draw();
    place();
  }
  function draw() {
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    $("#chats").replaceChildren(...chats.filter((c) => words.every(
      (w) => `${c.title} ${c.project} ${c.app}`.toLowerCase().includes(w))).map((chat) => {
      const button = document.createElement("button");
      const title = document.createElement("span"), about = document.createElement("span");
      title.className = "title";
      title.textContent = chat.title;
      about.className = "about";
      about.textContent = [chat.app, chat.project, new Date(chat.updated).toLocaleString([], {
        dateStyle: "medium", timeStyle: "short" })].filter(Boolean).join(" · ");
      button.append(title, about);
      button.onclick = () => pick(chat);
      return button;
    }));
  }
  function toggle(value) {
    open = value;
    place();
    if (open) { search.focus(); refresh(); }
  }

  // ---- put the chat into the message box ------------------------------------------------------
  function type(box, text) {
    box.focus();
    if ("value" in box) {
      Object.getOwnPropertyDescriptor(Object.getPrototypeOf(box), "value").set.call(box, text);
      return box.dispatchEvent(new Event("input", { bubbles: true }));
    }
    const selection = getSelection();
    selection.selectAllChildren(box);
    selection.collapseToEnd();
    const data = new DataTransfer();
    data.setData("text/plain", text);
    const unhandled = box.dispatchEvent(new ClipboardEvent("paste",
      { clipboardData: data, bubbles: true, cancelable: true }));
    if (unhandled) document.execCommand("insertText", false, text);
    return true;
  }
  async function appears(name) {
    const there = () => document.body.innerText.includes(name) ||
      document.querySelector(`[title*="${CSS.escape(name)}"], [aria-label*="${CSS.escape(name)}"]`);
    for (let i = 0; i < 25; i++) { if (there()) return true; await wait(200); }
    return false;
  }
  async function attach(box, text, name) {
    const files = () => {
      const data = new DataTransfer();
      data.items.add(new File([text], `${name}.md`, { type: "text/markdown" }));
      return data;
    };
    const input = [...document.querySelectorAll("input[type=file]")].find((i) => !i.disabled &&
      (!i.accept || /\*\/\*|text\/|\.md|\.txt/.test(i.accept)));
    if (input) {
      input.files = files().files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
      if (await appears(name)) return true;
    }
    box.focus();
    box.dispatchEvent(new ClipboardEvent("paste",
      { clipboardData: files(), bubbles: true, cancelable: true }));
    return appears(name);
  }
  async function pick(chat) {
    if (busy) return;
    busy = true;
    status.textContent = `Loading “${chat.title}”…`;
    const loaded = await ask({ do: "load", chat: chat.chat });
    const box = composer();
    let problem = loaded.error ? `That did not work: ${loaded.error}` : box ? "" :
      "The message box of this page was not found.";
    if (!problem) {
      const short = loaded.text.length <= INLINE;
      const name = `Chat from ${chat.app} - ${chat.title}`.replace(/[^\p{L}\p{N} ._-]+/gu, " ")
        .replace(/\s+/g, " ").trim().slice(0, 60).trim();
      if (short) type(box, loaded.text);
      else if (await attach(box, loaded.text, name))
        type(composer() || box, `The attached file is my complete chat “${chat.title}” with ` +
          `${chat.app}. Read all of it and continue from where it stopped.`);
      else {
        await navigator.clipboard.writeText(loaded.text).catch(() => {});
        problem = "This page did not take the file. The whole chat is copied: paste it into the message box.";
      }
    }
    busy = false;
    status.textContent = problem;
    if (!problem) toggle(false);
  }

  offer.onclick = () => toggle(true);
  search.oninput = draw;
  // typing in the panel must not trigger the page's own shortcuts
  for (const kind of ["keydown", "keyup", "keypress"])
    holder.addEventListener(kind, (e) => { if (e.key === "Escape") toggle(false); e.stopPropagation(); });
  document.addEventListener("pointerdown", (e) => { if (open && !busy && e.target !== holder) toggle(false); });
  chrome.runtime.onMessage.addListener((m) => { if (m.do === "open") toggle(true); });
  setInterval(() => {
    place();
    if (openChat()) stale = true;                             // look again in the next new chat
    else if (stale && !open && !document.hidden) refresh();
  }, 500);
})();
