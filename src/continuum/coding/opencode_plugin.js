// SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
// Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
// Written by `continuum connect`; removed by `continuum disconnect`. Do not edit.
//
// Connects OpenCode and Kilo Code to Continuum: starts the MCP server, puts the brief into new chats and
// reports prompts, tool calls and answers through `continuum hook`, in the payload
// shape of Claude Code's hooks. It never breaks the app: every failure is swallowed, except
// a refusal of an external call while an earlier one has an unknown outcome.
import { spawn } from "node:child_process"

const COMMAND = "__CONTINUUM_COMMAND__"
const APP = "__CONTINUUM_APP__"          // opencode, or kilo: Kilo Code runs the same plugins
const LONG = 160000                      // characters; a shorter history is read again

const hook = (payload) => run(["hook", APP, "--user"], JSON.stringify(payload))

function run(args, input) {
  return new Promise((resolve) => {
    let out = "", err = ""
    const done = (code) => resolve({ code, out, err })
    try {
      const child = spawn(COMMAND, args, { windowsHide: true })
      const timer = setTimeout(() => { child.kill(); done(0) }, 20000)
      child.stdout.on("data", (d) => { out += d })
      child.stderr.on("data", (d) => { err += d })
      child.on("error", () => { clearTimeout(timer); done(0) })
      child.on("close", (code) => { clearTimeout(timer); done(code) })
      child.stdin.on("error", () => {})
      child.stdin.end(input)
    } catch { done(0) }
  })
}

export const Continuum = async ({ client, directory }) => {
  const briefs = new Map()     // session -> promise of the brief
  const parents = new Map()    // session -> parent session or null
  const roles = new Map()      // message -> role
  const answers = new Map()    // session -> { message, parts }
  const reminders = new Map()  // session -> what earlier chats hold on the last message
  const states = new Map()     // first message for a new model -> the chat's state before it
  let servers = ["continuum"]
  let queue = Promise.resolve()

  // one at a time, so the journal keeps the order in which things happened
  const send = (sessionID, event, fields = {}) => {
    const payload = { hook_event_name: event, session_id: sessionID, cwd: directory, ...fields }
    queue = queue.then(() => hook(payload)).catch(() => ({ code: 0, out: "", err: "" }))
    return queue
  }
  const brief = (sessionID) => {
    if (!briefs.has(sessionID))
      briefs.set(sessionID, send(sessionID, "SessionStart").then((r) => r.out || ""))
    return briefs.get(sessionID)
  }
  const parentOf = async (sessionID) => {
    if (!parents.has(sessionID)) {
      let parent = null
      try {
        const found = await client.session.get({ path: { id: sessionID } })
        parent = found?.data?.parentID ?? null
      } catch {}
      parents.set(sessionID, parent)
    }
    return parents.get(sessionID)
  }
  // a subagent runs in a child session: record its calls under the parent chat, as its own
  const owner = async (sessionID) => {
    const parent = await parentOf(sessionID)
    return parent ? [parent, { agent_id: sessionID, agent_type: "subagent" }] : [sessionID, {}]
  }
  const toolName = (tool) => {   // OpenCode names MCP tools <server>_<tool>
    const server = servers.find((s) => tool.startsWith(s + "_"))
    return server ? `mcp__${server}__${tool.slice(server.length + 1)}` : tool
  }

  return {
    config: async (config) => {
      config.mcp ??= {}
      config.mcp.continuum ??= { type: "local", command: [COMMAND, "mcp"], enabled: true }
      const safe = (s) => s.replace(/[^a-zA-Z0-9_-]/g, "_")
      servers = Object.keys(config.mcp).map(safe).sort((a, b) => b.length - a.length)
    },
    "chat.message": async (input, output) => {
      if (await parentOf(input.sessionID)) return      // written by an agent, not the user
      await brief(input.sessionID)
      const prompt = output.parts.filter((p) => p.type === "text" && !p.synthetic)
        .map((p) => p.text).join("\n")
      reminders.delete(input.sessionID)
      if (!prompt) return
      const { out } = await send(input.sessionID, "UserPromptSubmit", { prompt })
      if (out) reminders.set(input.sessionID, out)
    },
    "experimental.chat.system.transform": async (input, output) => {
      if (!input.sessionID || (await parentOf(input.sessionID))) return
      const text = await brief(input.sessionID)
      if (text) output.system.push(text)
      const more = reminders.get(input.sessionID)
      if (more) output.system.push(more)
    },
    // The model was changed inside the chat: the new one has nothing cached, so it gets the
    // chat's state in place of everything before the change (`continuum carry`). The state
    // is the same on every request, so it is cached from then on. The chat itself stays.
    "experimental.chat.messages.transform": async (_, output) => {
      const list = output.messages
      const current = list.findLast((m) => m.info.role === "user")?.info
      if (!current?.model) return
      const other = list.findLastIndex((m) => m.info.role === "assistant" && !m.info.summary
        && (m.info.modelID !== current.model.modelID
          || m.info.providerID !== current.model.providerID))
      const start = list.findIndex((m, i) => i > other && m.info.role === "user")
      if (other < 0 || start < 1) return
      const before = list.slice(0, start)
      if (JSON.stringify(before.map((m) => m.parts)).length < LONG) return
      const first = list[start]
      if (!states.has(first.info.id))
        states.set(first.info.id, run(["carry", APP, first.info.sessionID, "--before",
          first.info.id], "").then((r) => (r.code === 0 ? r.out : "")))
      const text = await states.get(first.info.id)
      if (!text) return
      list.splice(0, start + 1, { ...first, parts: [
        { id: "prt_continuum", sessionID: first.info.sessionID, messageID: first.info.id,
          type: "text", text, synthetic: true }, ...first.parts] })
    },
    "tool.execute.before": async (input, output) => {
      const [session, agent] = await owner(input.sessionID)
      const result = await send(session, "PreToolUse", {
        tool_name: toolName(input.tool), tool_input: output.args,
        tool_use_id: input.callID, ...agent })
      if (result.code === 2) throw new Error(result.err || "refused by Continuum")
    },
    "tool.execute.after": async (input, output) => {
      const [session, agent] = await owner(input.sessionID)
      await send(session, "PostToolUse", {
        tool_name: toolName(input.tool), tool_input: input.args, tool_use_id: input.callID,
        tool_response: { output: output?.output ?? output?.content,
                         exit_code: output?.metadata?.exit }, ...agent })
    },
    event: async ({ event }) => {
      const p = event.properties ?? {}
      if (event.type === "session.created" && p.info) {
        parents.set(p.info.id, p.info.parentID ?? null)
      } else if (event.type === "message.updated" && p.info) {
        roles.set(p.info.id, p.info.role)
      } else if (event.type === "message.part.updated" && p.part) {
        const part = p.part
        if (part.type === "text" && roles.get(part.messageID) === "assistant") {
          let answer = answers.get(part.sessionID)
          if (answer?.message !== part.messageID)
            answers.set(part.sessionID, (answer = { message: part.messageID, parts: new Map() }))
          answer.parts.set(part.id, part.text)
        } else if (part.type === "tool" && part.state?.status === "error") {
          const [session, agent] = await owner(part.sessionID)   // no `after` hook on errors
          await send(session, "PostToolUseFailure", {
            tool_name: toolName(part.tool), tool_input: part.state.input,
            tool_use_id: part.callID, error: String(part.state.error ?? "error"), ...agent })
        }
      } else if (event.type === "session.idle" && !(await parentOf(p.sessionID))) {
        const answer = answers.get(p.sessionID)
        answers.delete(p.sessionID)
        await send(p.sessionID, "Stop", answer
          ? { last_assistant_message: [...answer.parts.values()].join("\n") } : {})
      } else if (event.type === "session.compacted") {
        await send(p.sessionID, "PostCompact")
      }
    },
  }
}
