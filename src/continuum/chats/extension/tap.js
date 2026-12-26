// SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
// Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
//
// Runs in the page. When claude.ai or chatgpt.com loads the chat you open, this hands the same
// data to page.js: the whole chat with its tools, searches and documents, not only what is
// scrolled into view. It sends no request of its own and changes nothing the page receives.
(() => {
  "use strict";
  const CHAT = /\/(?:chat_conversations|conversation)\/([0-9a-f-]{30,40})\/?$/;
  const original = window.fetch;
  window.fetch = function (...args) {
    const answer = original.apply(this, args);
    try {
      const [target, options] = args;
      const url = new URL(target instanceof Request ? target.url : String(target), location.href);
      const method = (options && options.method) || (target instanceof Request ? target.method : "GET");
      const chat = CHAT.exec(url.pathname);
      if (chat && method.toUpperCase() === "GET" && url.origin === location.origin)
        answer.then(async (response) => {
          if (!response.ok) return;
          const raw = await response.clone().json();
          if (raw && (raw.mapping || raw.chat_messages))
            window.postMessage({ continuum: "chat", id: chat[1], raw }, location.origin);
        }).catch(() => {});
    } catch { /* never disturb the page */ }
    return answer;
  };
})();
