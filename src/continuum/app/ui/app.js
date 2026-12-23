// SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
// Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
// The screens. Text from agents is only ever added as text nodes, never as HTML.
"use strict";

const $ = (id) => document.getElementById(id);
const main = $("main");
const show = (...nodes) => main.replaceChildren(...nodes.flat().filter(Boolean));
let state = null;
let view = { stop() {} };

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k === "class") node.className = v;
    else if (k in node && k !== "list") node[k] = v;
    else node.setAttribute(k, v);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) };
  let answer;
  try { answer = await fetch("/api/" + path, options); }
  catch { throw new Error("The app is not running. Start it with: continuum app"); }
  const data = await answer.json().catch(() => ({}));
  if (!answer.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : "Something in the form is missing.");
  }
  return data;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 6000);
}

// A button that does one thing at a time and says why when it fails.
function button(text, run, cls = "") {
  const b = el("button", { type: "button", class: cls }, text);
  b.addEventListener("click", async () => {
    b.disabled = true;
    try { await run(); } catch (e) { toast(e.message); } finally { b.disabled = false; }
  });
  return b;
}

// ---- words ----------------------------------------------------------------------------------

const STATUS = { queued: "starting", running: "working", waiting: "waiting for your AI apps",
  needs_you: "needs you", open: "", done: "done", cancelled: "stopped" };
const name = (path) => (path || "").split(/[\\/]/).filter(Boolean).pop() || path;

function ago(value) {
  const s = (Date.now() - new Date(value)) / 1000;
  if (s < 60) return "now";
  if (s < 3600) return Math.floor(s / 60) + " min ago";
  if (s < 86400) return Math.floor(s / 3600) + " h ago";
  return new Date(value).toLocaleDateString();
}
const clock = (value) => new Date(value).toLocaleString([], { weekday: "short", hour: "2-digit",
  minute: "2-digit" });

function inline(text) {
  const out = [];
  const rule = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>)\]]+)/g;
  let at = 0;
  for (const m of text.matchAll(rule)) {
    out.push(text.slice(at, m.index));
    if (m[1]) out.push(el("code", {}, m[1]));
    else if (m[2]) out.push(el("strong", {}, m[2]));
    else out.push(el("a", { href: m[4] || m[5], target: "_blank", rel: "noreferrer noopener" }, m[3] || m[5]));
    at = m.index + m[0].length;
  }
  out.push(text.slice(at));
  return out;
}

function markdown(text) {
  const box = el("div", { class: "md" });
  const lines = text.split("\n");
  const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      const code = [];
      while (++i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i]);
      box.append(el("pre", {}, el("code", {}, code.join("\n"))));
    } else if (/^#{1,6} /.test(line)) {
      box.append(el("h3", {}, inline(line.replace(/^#+ /, ""))));
    } else if (/^\s*([-*]|\d+[.)]) /.test(line)) {
      const list = el(/^\s*\d/.test(line) ? "ol" : "ul");
      for (; i < lines.length && /^\s*([-*]|\d+[.)]) /.test(lines[i]); i++) {
        list.append(el("li", {}, inline(lines[i].replace(/^\s*([-*]|\d+[.)]) /, ""))));
      }
      i--;
      box.append(list);
    } else if (/^\s*\|/.test(line) && /^\s*\|?[\s:|-]+$/.test(lines[i + 1] || "")) {
      const table = el("table", {}, el("tr", {}, cells(line).map((c) => el("th", {}, inline(c)))));
      for (i += 2; i < lines.length && /^\s*\|/.test(lines[i]); i++) {
        table.append(el("tr", {}, cells(lines[i]).map((c) => el("td", {}, inline(c)))));
      }
      i--;
      box.append(el("div", { class: "table" }, table));
    } else if (line.trim()) {
      const part = [line];
      while (i + 1 < lines.length && lines[i + 1].trim() && !/^\s*(```|#{1,6} |[-*] |\d+[.)] |\|)/.test(lines[i + 1])) {
        part.push(lines[++i]);
      }
      box.append(el("p", {}, inline(part.join("\n"))));
    }
  }
  return box;
}

// ---- choosing a project ------------------------------------------------------------------------

function pick(start) {
  const dialog = $("picker");
  return new Promise((resolve) => {
    const finish = (path) => { dialog.close(); resolve(path); };
    dialog.oncancel = () => resolve(null);
    async function open(path) {
      const here = await api("folders?path=" + encodeURIComponent(path || ""));
      const fresh = el("input", { placeholder: "Name of a new project", "aria-label": "Name of a new project" });
      dialog.replaceChildren(
        el("strong", {}, "Choose the project folder"),
        el("p", { class: "soft small" }, here.path),
        el("div", { id: "folders" },
          here.parent && button("‹ up", () => open(here.parent)),
          here.folders.map((f) => button(f.name + (f.git ? "  (project)" : ""), () => open(f.path)))),
        el("div", { class: "row" }, fresh, button("Create it here", async () => {
          finish((await api("folders", { parent: here.path, name: fresh.value })).path);
        })),
        el("p"),
        el("div", { class: "row" }, button("Cancel", () => finish(null)),
          button("Use " + name(here.path), () => finish(here.path), "main right")));
    }
    open(start).then(() => dialog.showModal()).catch((e) => { toast(e.message); resolve(null); });
  });
}

function projectChoice(chosen, { none } = {}) {
  let value = chosen ?? localStorage.getItem("project") ?? state.projects[0]?.path ?? "";
  const known = new Set(state.projects.map((p) => p.path));
  const select = el("select", { "aria-label": "Project" });
  function fill() {
    if (value) known.add(value);
    select.replaceChildren(
      el("option", { value: "" }, none || "Choose a project"),
      ...[...known].map((p) => el("option", { value: p, title: p }, name(p))),
      el("option", { value: "?" }, "Another folder…"));
    select.value = value;
  }
  select.addEventListener("change", async () => {
    if (select.value === "?") value = (await pick("")) || value;
    else value = select.value;
    localStorage.setItem("project", value);
    fill();
  });
  fill();
  return { node: select, get value() { return value; } };
}

// ---- start -----------------------------------------------------------------------------------------

const STARTS = [
  ["Find and fix a bug", "Find the cause of this problem and fix it, with a test that fails without the fix:\n\n"],
  ["Make the tests pass", "Run the tests, find out why they fail and fix the causes. Do not weaken or delete a test."],
  ["Review the last changes", "Review the changes of the last days for bugs, security problems and missing tests. Report what you find, most serious first; change nothing."],
  ["Explain this project", "Explain what this project does, how it is built and how to run it, for someone new. Change nothing."],
  ["Update dependencies", "Update outdated dependencies step by step, keep everything working, and list what changed and why."],
  ["Write the documentation", "Bring the README up to date with what the project really does, with examples that work."],
];
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

function planner(old, project) {
  const steps = (old?.steps_json || [{ text: "" }]).map((s) => ({ ...s }));
  const list = el("div");
  const where = projectChoice(old?.project ?? project);
  const every = el("select", { "aria-label": "Repeat" }, [["", "Do it once, now"], ["hour", "Every hour"], ["day", "Every day"],
    ["weekday", "Every weekday"], ["week", "Every week"]].map(([v, t]) => el("option", { value: v }, t)));
  const day = el("select", { "aria-label": "Day" }, DAYS.map((d, i) => el("option", { value: i }, d)));
  const at = el("input", { type: "time", class: "short", value: old?.schedule_json?.at || "09:00", "aria-label": "Time" });
  every.value = old?.schedule_json?.every || "";
  day.value = old?.schedule_json?.day ?? 0;
  const title = el("input", { value: old?.name || "", placeholder: "For example: Nightly check" });
  const naming = el("div", {}, el("label", {}, "Name"), title);
  const go = button("", submit, "main");
  function refresh() {
    day.hidden = every.value !== "week";
    at.hidden = !every.value;
    naming.hidden = !old && !every.value;
    go.textContent = old || every.value ? "Save" : "Start";
  }
  every.addEventListener("change", refresh);
  function draw() {
    list.replaceChildren(...steps.map((s, i) => {
      const text = el("textarea", { value: s.text, "aria-label": "What should be done",
        placeholder: i ? "What comes next?" : "What should be done?" });
      text.addEventListener("input", () => { s.text = text.value; });
      const check = el("input", { value: s.check || "", placeholder: "npm test", "aria-label": "Check command" });
      check.addEventListener("input", () => { s.check = check.value; });
      return el("div", { class: steps.length > 1 ? "step" : "" }, text,
        el("details", { open: !!s.check }, el("summary", { class: "small" }, "Only call it done when a command succeeds"),
          check, el("p", { class: "soft small" }, "Continuum runs this command itself after the agent. Until it succeeds, the agent keeps working on it.")),
        steps.length > 1 && button("Remove this step", () => { steps.splice(i, 1); draw(); }, "link"));
    }));
  }
  async function submit() {
    if (!where.value) throw new Error("Choose the project first.");
    if (!old && !every.value) {
      const made = await api("jobs", { kind: "task", project: where.value, steps });
      location.hash = "#/job/" + made.job_id;
      return;
    }
    const schedule = every.value ? { every: every.value, at: at.value, day: Number(day.value) } : null;
    await api("workflows", { workflow_id: old?.workflow_id, name: title.value, project: where.value, steps, schedule });
    await refreshState();
    location.hash = "#/workflows";
    if (!location.hash.endsWith("workflows")) route();
  }
  draw();
  refresh();
  return { set(text) { steps.length = 1; steps[0] = { text }; draw(); list.querySelector("textarea").focus(); },
    node: el("div", {}, list, button("+ Another step after this", () => { steps.push({ text: "" }); draw(); }, "link"), naming,
      el("p"), el("div", { class: "row" }, where.node, every, day, at, el("span", { class: "right" }, go))) };
}

function start() {
  const question = el("textarea", { placeholder: "Ask anything, or think something through", "aria-label": "Your message" });
  const about = projectChoice("", { none: "About no project" });
  const plan = planner();
  async function ask() {
    const made = await api("jobs", { kind: "chat", project: about.value || null, steps: [{ text: question.value }] });
    location.hash = "#/job/" + made.job_id;
  }
  sendOnEnter(question, ask);
  show(
    ...needsCards().slice(0, 3),
    el("h1", {}, "What shall we do?"),
    state.engines.every((e) => e.state === "missing") && el("div", { class: "card ask" },
      el("p", {}, "No AI app was found on this computer. Continuum works with the ones you have: Claude Code, Codex, OpenCode or Gemini CLI. Install one, sign in to it, and come back.")),
    el("div", { class: "card" }, el("h2", {}, "Talk"), question, el("p"),
      el("div", { class: "row" }, about.node, el("span", { class: "right" }, button("Send", ask, "main")))),
    el("div", { class: "card" }, el("h2", {}, "Get something done"), plan.node),
    el("h2", {}, "Ideas"),
    el("div", { class: "starts" }, STARTS.map(([title, text]) => button(title, () => plan.set(text)))));
}

function sendOnEnter(box, send) {
  box.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send().catch((x) => toast(x.message));
    }
  });
}

// ---- questions only a person can answer ----------------------------------------------------------------

function question(action, after) {
  const answer = (value, text, cls) => button(text, async () => {
    await api("actions/" + action.action_id, { answer: value });
    await after();
  }, cls);
  return action.status === "proposed"
    ? el("div", {}, el("p", {}, "It asks to run this outside the project. If you allow it, Continuum runs exactly this, once:"),
      el("pre", {}, action.command),
      el("div", { class: "row" }, answer("yes", "Allow once", "main"), answer("no", "Do not allow")))
    : el("div", {}, el("p", {}, "This was started, but its result never arrived. It may or may not have happened. Please check, for example on the website it belongs to:"),
      el("pre", {}, action.command), action.output && el("pre", {}, action.output),
      el("div", { class: "row" }, answer("happened", "It happened"), answer("not_happened", "It did not happen")));
}

function needsCards() {
  const cards = state.needs.map((j) => el("div", { class: "card ask" },
    el("p", {}, el("a", { href: "#/job/" + j.job_id }, el("strong", {}, j.title)), " ",
      el("span", { class: "soft small" }, name(j.project))),
    j.actions.length ? j.actions.map((a) => question(a, refreshAll))
      : [el("p", {}, j.note || ""), el("a", { href: "#/job/" + j.job_id }, "Open")]));
  const lost = state.lost.map((c) => {
    const answer = (value, text) => button(text, async () => {
      await api("lost", { session_id: c.session_id, call_key: c.call_key, answer: value });
      await refreshAll();
    });
    return el("div", { class: "card ask" }, el("p", {}, el("strong", {}, "A lost result in " + name(c.project))),
      el("p", {}, "One of your AI apps started this and its result never arrived. Until you answer, no app may do anything outside this project:"),
      el("pre", {}, c.command || c.tool),
      el("div", { class: "row" }, answer("happened", "It happened"), answer("not_happened", "It did not happen")));
  });
  return [...cards, ...lost];
}

function needs() {
  const cards = needsCards();
  show(el("h1", {}, "Needs you"),
    ...(cards.length ? cards : [el("p", { class: "soft" }, "Nothing. When work cannot continue without you, the question appears here.")]));
}

// ---- lists --------------------------------------------------------------------------------------------

function jobRow(j) {
  return el("a", { href: "#/job/" + j.job_id }, el("span", { class: "title" }, j.title, " ",
    el("span", { class: "soft small" }, name(j.project))),
    el("span", { class: "status " + j.status }, STATUS[j.status] + (j.count > 1 && j.status === "running" ? `, step ${j.step + 1} of ${j.count}` : "")),
    el("span", { class: "soft small" }, ago(j.updated_at)));
}

function tasks() {
  const rows = state.jobs.filter((j) => j.kind === "task").map(jobRow);
  show(el("h1", {}, "Tasks"),
    rows.length ? el("div", { class: "list" }, rows) : el("p", { class: "soft" }, "No tasks yet. Start one on the first page."));
}

function workflows() {
  show(el("h1", {}, "Workflows"),
    el("p", { class: "soft" }, "Work you want done again: one or more steps, started by hand or at fixed times. Fixed times need this computer to be on; a missed time is caught up once."),
    ...state.workflows.map((w) => el("div", { class: "card" },
      el("p", {}, el("strong", {}, w.name), " ", el("span", { class: "soft small" }, name(w.project))),
      el("p", { class: "soft" }, `${w.steps_json.length} step${w.steps_json.length > 1 ? "s" : ""}, ` +
        (w.when ? `${w.when}. Next: ${clock(w.next_due)}` : "started by hand")),
      w.note && el("p", { class: "event bad" }, w.note),
      el("div", { class: "row" },
        button("Run now", async () => { location.hash = "#/job/" + (await api(`workflows/${w.workflow_id}/run`, {})).job_id; }, "main"),
        button("Change", () => { location.hash = "#/workflow/" + w.workflow_id; }),
        button("Delete", async () => {
          if (!confirm(`Delete the workflow "${w.name}"? Its past runs stay.`)) return;
          await api(`workflows/${w.workflow_id}/delete`, {});
          await refreshAll();
        }, "right")))),
    button("New workflow", () => { location.hash = "#/workflow/new"; }));
}

function workflow(id) {
  const old = state.workflows.find((w) => w.workflow_id === id);
  show(el("h1", {}, old ? "Change workflow" : "New workflow"),
    planner(old || { steps_json: [{ text: "" }], name: "" }).node);
}

function search() {
  const box = el("input", { type: "search", placeholder: "Search every chat, task and project, from any of your AI apps", "aria-label": "Search" });
  const found = el("div", { class: "list" });
  let timer;
  let run = 0;
  box.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const mine = ++run;
      const hits = await api("search?q=" + encodeURIComponent(box.value)).catch((e) => { toast(e.message); return []; });
      if (mine !== run) return;
      found.replaceChildren(...hits.map((h) => {
        const parts = h.snippet.split(/\u0002([^\u0003]*)\u0003/).map((t, i) => (i % 2 ? el("mark", {}, t) : t));
        const body = [el("span", { class: "title" }, el("strong", {}, h.title.slice(0, 120)), " ", el("span", { class: "soft small" }, name(h.project)),
          el("br"), el("span", { class: "small" }, parts)), el("span", { class: "soft small" }, ago(h.at))];
        return h.source === "job" ? el("a", { href: "#/job/" + h.id }, body) : el("a", { href: "#/project/" + encodeURIComponent(h.project) }, body);
      }));
      if (!hits.length && box.value.trim()) found.replaceChildren(el("p", { class: "soft" }, "Nothing found."));
    }, 250);
  });
  show(el("h1", {}, "Search"), box, el("p"), found, el("h2", {}, "Projects Continuum remembers"),
    el("div", { class: "list" }, state.projects.map((p) => el("a", { href: "#/project/" + encodeURIComponent(p.path) },
      el("span", { class: "title" }, p.name, " ", el("span", { class: "soft small" }, p.path)), el("span", { class: "soft small" }, ago(p.at))))));
  box.focus();
}

async function project(path) {
  show(el("h1", {}, name(path)), el("p", { class: "soft" }, "Reading…"));
  let text = null;
  try { text = (await api("memory?project=" + encodeURIComponent(path))).text; } catch { /* nothing recorded */ }
  if (!location.hash.startsWith("#/project/")) return;
  show(el("h1", {}, name(path)),
    ...(text ? [el("p", {}, "This is what every AI app is told when it opens this project. To go on in a chat on the web, copy it and paste it there."),
      button("Copy for another chat", async () => { await navigator.clipboard.writeText(text); toast("Copied."); }, "main"), el("p"), el("pre", {}, text)]
      : [el("p", { class: "soft" }, "Nothing is remembered about this project yet.")]));
}

// ---- one chat or task ---------------------------------------------------------------------------------

function shown(e, steps) {
  const output = (text) => text && el("details", {}, el("summary", {}, "Output"), el("pre", {}, text));
  switch (e.type) {
    case "Created": case "Said":
      return e.text ? el("div", { class: "bubble me" }, e.text) : null;
    case "Answered":
      return el("div", { class: "bubble" }, el("div", { class: "who" }, e.engine), markdown(e.text));
    case "AgentStopped":
      return el("div", { class: "event" }, `${e.engine} ` + ({ limit: "reached its usage limit", sign_in: "is not signed in" }[e.reason] || "stopped with an error") + ".", output(e.text));
    case "Checked":
      return el("div", { class: "event " + (e.passed ? "good" : "bad") }, `The check "${e.command}" ${e.passed ? "succeeded" : "failed"}.`, output(e.output));
    case "StepDone":
      return el("div", { class: e.checked ? "event good" : "event" }, (steps > 1 ? `Step ${e.step + 1} of ${steps} is done` : "Done") +
        (e.checked ? ", and checked." : ". Nothing checked it: this is the agent's own report."));
    case "ActionFinished":
      return el("div", { class: "event " + (e.action_status === "done" ? "good" : "bad") },
        `Continuum ran "${e.command}": ` + { done: "it succeeded", failed: "it failed", unknown: "the result was lost" }[e.action_status] + ".", output(e.output));
    case "ActionAnswered":
      return el("div", { class: "event" }, "You answered: " + { yes: "allowed once", no: "not allowed", happened: "it happened", not_happened: "it did not happen" }[e.answer] + ".");
    case "Interrupted": return el("div", { class: "event" }, "The app was closed here; the work is taken up again.");
    case "Note": return el("div", { class: "event bad" }, e.text);
    case "Cancelled": return el("div", { class: "event" }, "You stopped this.");
    default: return null;
  }
}

function job(id) {
  const heading = el("h1");
  const info = el("p", { class: "soft" });
  const log = el("div");
  const live = el("div");
  const ask = el("div");
  const text = el("textarea", { "aria-label": "Your message" });
  const reply = el("div", { class: "card" }, text, el("p"), el("div", { class: "row" }, el("span", { class: "right" }, button("Send", send, "main"))));
  const buttons = el("div", { class: "row" });
  show(heading, info, log, live, ask, reply, buttons);
  let after = 0;
  let last = "";
  let timer;
  let ended = false;
  async function send() {
    await api(`jobs/${id}/say`, { text: text.value });
    text.value = "";
    await load();
  }
  sendOnEnter(text, send);
  let loading = null;
  const load = () => (loading ??= fetchOnce().finally(() => { loading = null; }));
  async function fetchOnce() {
    const d = await api(`jobs/${id}?after=${after}`);
    if (ended) return;
    const j = d.job;
    const nearEnd = window.innerHeight + window.scrollY > document.body.scrollHeight - 160;
    if (after === 0 && j.kind === "task") {
      log.append(...j.steps.map((s, i) => el("div", { class: "bubble me" }, (j.steps.length > 1 ? `${i + 1}. ` : "") + s.text,
        s.check && el("div", { class: "soft small" }, "Done when this succeeds: ", el("code", {}, s.check)))));
    }
    for (const e of d.events) {
      after = e.seq;
      const node = shown(e, j.steps.length);
      if (node) log.append(node);
    }
    heading.textContent = j.title;
    document.title = j.title + " · Continuum";
    info.textContent = [name(j.project), STATUS[j.status]].filter(Boolean).join(", ");
    const doing = d.live || (["queued", "running"].includes(j.status) ? { engine: "", doing: "", text: "" } : null);
    live.replaceChildren(...(doing ? [el("div", { class: "bubble" }, el("div", { class: "who" }, `${doing.engine || "Continuum"} is working${doing.doing ? ": " + doing.doing : "…"}`),
      doing.text && markdown(doing.text))] : []));
    const now = JSON.stringify([j.status, j.note, d.actions]);
    if (now !== last) {
      last = now;
      const open = d.actions.filter((a) => ["proposed", "unknown"].includes(a.status));
      ask.replaceChildren(...(j.status === "needs_you" ? [el("div", { class: "card ask" }, open.length ? open.map((a) => question(a, load)) : el("p", {}, j.note || ""))]
        : j.status === "waiting" ? [el("p", {}, `${j.note} Next try: ${clock(j.wait_until)}.`)] : []));
      const can = j.kind === "chat" ? ["open", "waiting"] : ["needs_you", "waiting", "done"];
      reply.hidden = !can.includes(j.status) || open.length > 0;
      text.placeholder = j.kind === "chat" ? "Reply" : "Add something, or answer";
      buttons.replaceChildren(...[
        ["needs_you", "waiting"].includes(j.status) && !open.length && button("Try again now", async () => { await api(`jobs/${id}/retry`, {}); await load(); }),
        !["done", "cancelled", "open"].includes(j.status) && button("Stop", async () => { await api(`jobs/${id}/cancel`, {}); await load(); }),
        ["done", "cancelled", "open"].includes(j.status) && button("Delete", async () => {
          if (!confirm("Delete this for good, with everything in it?")) return;
          await api(`jobs/${id}/delete`, {});
          location.hash = "#/";
        })].filter(Boolean));
    }
    if (d.events.length && nearEnd) window.scrollTo(0, document.body.scrollHeight);
  }
  async function loop() {
    let failed = false;
    try { await load(); } catch (e) {
      failed = true;
      if (after === 0) show(el("p", {}, e.message));
    }
    if (!ended) timer = setTimeout(loop, document.hidden || failed ? 4000 : 1000);
  }
  loop();
  view = { stop() { ended = true; clearTimeout(timer); document.title = "Continuum"; } };
}

// ---- the frame ---------------------------------------------------------------------------------------------

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function frame() {
  const waiting = state.needs.length + state.lost.length;
  $("badge").hidden = !waiting;
  $("badge").textContent = waiting;
  const here = location.hash.split("/")[1] || "";
  for (const a of document.querySelectorAll("[data-nav]")) a.classList.toggle("on", a.dataset.nav === here);
  $("chats").replaceChildren(...state.jobs.filter((j) => j.kind === "chat").slice(0, 25).map((j) =>
    el("a", { href: "#/job/" + j.job_id, class: location.hash === "#/job/" + j.job_id ? "on" : "", title: j.title }, el("span", {}, j.title))));
  const words = { ready: "ready", limit: "at its limit", sign_in: "not signed in", error: "had an error" };
  const present = state.engines.filter((e) => e.state !== "missing");
  $("engines").replaceChildren(...(present.length ? present.map((e) => el("div", { class: "engine", title: e.state === "sign_in" ? e.sign_in : "" }, e.name,
    el("small", {}, words[e.state]))) : [el("div", { class: "engine soft" }, "none found")]));
}

async function refreshState() {
  const fresh = await api("state");
  const changed = !same(fresh, state);
  state = fresh;
  if (changed) frame();
  return changed;
}
async function refreshAll() { await refreshState(); route(); }

function route() {
  view.stop();
  view = { stop() {} };
  const [, page = "", id = ""] = location.hash.split("/");
  frame();
  const pages = { "": start, needs, tasks, workflows, search, workflow: () => workflow(id), job: () => job(id),
    project: () => project(decodeURIComponent(location.hash.slice("#/project/".length))) };
  (pages[page] || start)();
}

window.addEventListener("hashchange", () => { route(); main.focus({ preventScroll: true }); window.scrollTo(0, 0); });
(async function run() {
  try { await refreshState(); route(); } catch (e) { show(el("p", {}, e.message)); }
  for (;;) {
    await new Promise((r) => setTimeout(r, document.hidden ? 10000 : 2500));
    try {
      const page = location.hash.split("/")[1] || "";
      if (state === null) { await refreshAll(); continue; }
      // pages a person types on are never redrawn under them
      if (await refreshState() && ["needs", "tasks", "workflows"].includes(page)) route();
    } catch { /* the next round tries again */ }
  }
})();
