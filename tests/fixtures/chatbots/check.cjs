// SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
// Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
//
// Drives the real extension and the real native host in Chromium, on stand-ins for the two web
// pages. Prints what happened as JSON; test_browser_extension.py checks it.
// usage: node check.cjs PROFILE EXTENSION FIXTURES [EDITOR.js] [PICTURES]
const fs = require("fs"), path = require("path");
const { chromium } = require("playwright");
const [profile, extension, fixtures, editor, pictures] = process.argv.slice(2);
const read = (f) => fs.readFileSync(path.join(fixtures, f), "utf8");
const claudeId = JSON.parse(read("claude.json")).uuid;
const gptId = JSON.parse(read("chatgpt.json")).conversation_id;

(async () => {
  const context = await chromium.launchPersistentContext(profile, { channel: "chromium", headless: true,
    args: [`--disable-extensions-except=${extension}`, `--load-extension=${extension}`,
      "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"],      // never the real sites
    viewport: { width: 1000, height: 760 }, deviceScaleFactor: pictures ? 2 : 1 });
  const asked = [];
  await context.route(/^https?:\/\//, (route) => {
    const url = new URL(route.request().url());
    asked.push(url.href);
    if (url.pathname === "/editor.js") return route.fulfill({ contentType: "text/javascript",
      body: editor ? fs.readFileSync(editor, "utf8") : "" });
    if (url.pathname.includes("/api/organizations/")) return route.fulfill({ json: JSON.parse(read("claude.json")) });
    if (url.pathname.startsWith("/backend-api/")) return route.fulfill({ json: JSON.parse(read("chatgpt.json")) });
    return route.fulfill({ contentType: "text/html", body: read("page.html") });
  });
  const out = { errors: [] };
  const watch = (page) => {
    page.on("pageerror", (e) => out.errors.push(String(e)));
    if (process.env.DEBUG) page.on("console", (m) => console.error(m.text()));
  };
  const show = async (page, name) => pictures && page.screenshot({ path: path.join(pictures, `${name}.png`) });
  // the option is in a closed shadow root: reach it the way a person does, by place
  const where = (page) => page.evaluate(() => {
    const b = document.getElementById("continuum-continue").getBoundingClientRect();
    return b.width ? [b.x + b.width / 2, b.y + b.height / 2, b.x, b.y, b.width, b.height] : null; });
  context.setDefaultTimeout(8000);
  const offered = async (page) => { for (let i = 0; i < 60; i++) { const w = await where(page).catch(() => null);
    if (w) return w; await page.waitForTimeout(100); } return null; };
  const typed = (page) => page.evaluate(() => document.querySelector("form [contenteditable]").innerText);
  const settle = async (page, test) => { for (let i = 0; i < 100; i++) { if (await page.evaluate(test)) return true;
    await page.waitForTimeout(100); } return false; };

  // 1. a chat is open on claude.ai, and goes on there
  const claude = await context.newPage(); watch(claude);
  await claude.goto(`https://claude.ai/chat/${claudeId}`);
  await claude.waitForFunction(() => window.loaded);
  await claude.waitForTimeout(500);
  await claude.evaluate(() => { window.reply = window.add("assistant", "Noted: Lin"); });
  await claude.waitForTimeout(2600);
  await claude.evaluate(() => { window.reply.innerText = "Noted: Lin & Co supplies the shop."; });
  await claude.waitForTimeout(2600);
  out.offeredInsideAChat = Boolean(await where(claude));

  // 2. a new chat on chatgpt.com offers it; one click on the option, one on the chat
  const gpt = await context.newPage(); watch(gpt);
  await gpt.goto("https://chatgpt.com/");
  let at = await offered(gpt);
  out.offered = Boolean(at);
  await gpt.waitForTimeout(700);
  at = await where(gpt);
  await show(gpt, "1-chatgpt-option");
  await gpt.mouse.click(at[0], at[1]);
  await gpt.waitForTimeout(900);
  at = await where(gpt);
  await show(gpt, "2-chatgpt-list");
  await gpt.mouse.click(at[0], at[3] + 70);
  out.arrived = await settle(gpt, () => window.attached ||
    document.querySelector("form [contenteditable]").innerText.trim().length > 20);
  await gpt.waitForTimeout(500);
  await show(gpt, "3-chatgpt-loaded");
  out.inChatgpt = (await gpt.evaluate(() => window.attached)) || (await typed(gpt));
  out.sent = await gpt.evaluate(() => window.sent);

  // 3. the other way round, with a long chat, which is attached as a file
  await gpt.goto(`https://chatgpt.com/c/${gptId}`);
  await gpt.waitForFunction(() => window.loaded);
  await gpt.waitForTimeout(500);
  await gpt.evaluate(() => window.add("user", "One more thing. " + "Long text. ".repeat(1500)));
  await gpt.waitForTimeout(2800);
  for (const [name, setup] of [["file", ""], ["noInput", "document.querySelector('input').remove()"]]) {
    const back = await context.newPage(); watch(back);
    await back.goto("https://claude.ai/new");
    if (setup) await back.evaluate(setup);
    at = await offered(back);
    await back.waitForTimeout(700);
    at = await where(back);
    await back.mouse.click(at[0], at[1]);
    await back.waitForTimeout(900);
    at = await where(back);
    await back.mouse.click(at[0], at[3] + 70);
    await settle(back, () => window.attached);
    await back.waitForTimeout(700);
    if (name === "file") await show(back, "4-claude-loaded");
    out[name] = { attached: await back.evaluate(() => window.attached), typed: await typed(back),
      names: await back.evaluate(() => document.querySelector("#files").innerText),
      pasted: await back.evaluate(() => window.pasted) };
  }
  out.requests = asked.filter((u) => /api/.test(u)).length;
  await context.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
