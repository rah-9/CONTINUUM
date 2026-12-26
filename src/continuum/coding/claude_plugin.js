// SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
// Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
// Written by `continuum connect`; removed by `continuum disconnect`. Do not edit.
//
// When the model is changed inside a chat, Claude Code sends the whole history to the new
// model, which has none of it cached. This plugin replaces that history with the chat's state
// (`continuum carry`), so the new model starts at once. The complete chat stays in its file.
// Any failure leaves Claude Code as it is without this plugin.
const COMMAND = "__CONTINUUM_COMMAND__"
const MARK = "Continuum: model changed"
const LONG = 40000          // tokens; a shorter history is simply read again
const WAIT = 500            // milliseconds between looks at whether the chat is idle

let state = ""

// the state of this chat; with a model, only if the chat was last answered by another one
async function carry($, model) {
  const { transcriptPath } = await $.session.info()
  const id = transcriptPath.split(/[\\/]/).pop().replace(/\.jsonl$/, "")
  const { exitCode, stdout } = await $.process.run(
    [COMMAND, "carry", "claude-code", id, transcriptPath, ...(model ? [model] : [])],
    { timeoutMs: 20000 })
  return exitCode === 0 ? stdout : ""
}

async function replaceHistory($, left, ready) {
  try {
    if ((await $.session.info()).state?.status === "busy") {      // changed during an answer
      if (left > 0) $.clock.after(WAIT, () => replaceHistory($, left - 1, ready))
      return
    }
    state = ready || await carry($)
    if (state) await $.command.run({ command: "compact", args: MARK })
  } catch {
    state = ""
  }
}

export const register = (on) => {
  // Claude Code would ask whether reading everything again is wanted: it will not happen
  on("classic.PreModelSwitch", async ($, e, next) => {
    const result = await next(e)
    if (e.context_tokens < LONG || result?.permissionDecision) return result
    return { ...result, permissionDecision: "allow" }
  }).catch(($, e, next) => next(e))

  on("classic.PostModelSwitch", async ($, e, next) => {
    if (e.from_model !== e.to_model && e.source !== "auto" && e.context_tokens >= LONG)
      $.clock.after(1, () => replaceHistory($, 1200))
    return next(e)
  })

  // a chat opened again with another model, for example after a new one came out
  on("session.start", async ($, e, next) => {
    const result = await next(e)
    try {
      const ready = await carry($, await $.session.model())
      if (ready) $.clock.after(1, () => replaceHistory($, 1200, ready))
    } catch {}
    return result
  })

  on("session.compact", async ($, e, next) => {
    if (e.instructions !== MARK) return next(e)
    const text = state
    state = ""
    return text ? { messages: [{ role: "user", text, toolUses: [] }] }
                : { skip: "Continuum could not read this chat; nothing was changed" }
  })
}
