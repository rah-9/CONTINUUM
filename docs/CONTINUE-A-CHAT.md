# Continue a chat in another AI app

Finish a chat in Claude. Open ChatGPT. Choose **Continue a chat from Claude**. The whole chat is
there and you go on. The other way round works the same, and so does any other app below.

## Where the option is

| You are in | Choose |
|---|---|
| **chatgpt.com, claude.ai, gemini.google.com** | the button above the message box of a new chat. In an open chat: the extension's icon |
| **ChatGPT desktop app** | "Continue a chat" in the sidebar, or write "continue my chat from Claude" |
| **Claude Desktop** | the + menu, Continuum, "Continue a chat from another app", or ask for it |
| **Claude Code** | `/mcp__continuum__continue_chat`, with words from the title if it is not the newest |
| **Codex, Cursor, VS Code, Gemini CLI, OpenCode ...** | write "continue my chat from ..." |

On the web pages the chat is put into the message box, a long one as an attached file. **Nothing is
sent until you press Enter.** In ChatGPT's desktop app a new conversation starts when you pick one.

## What comes along

- every message, in order
- searches and web pages with their results
- documents, canvases and artifacts, with their text
- code that was run, commands, file changes and every other tool call, with its result
- sub-agents and what each of them did
- the names of attached files and images, and the text of files the chat holds as text

Not included: pictures and files themselves (attach them again), the model's private reasoning, and
versions of a message you edited away. The other app starts a new chat that has read the old one; it
does not get the old app's settings, projects or connected services.

A very long chat may not fit. Then long tool results are shortened, the oldest first, and the text
says so. If that is not enough, the older part is condensed to what you wrote, what was done and what came
out of it. Your own words are the last thing to be shortened.

## Which chats are in the list

- **Claude Code, Claude Cowork, Codex and ChatGPT desktop's local chats, Gemini CLI, OpenCode, Kilo Code,
  Grok Build, Kimi Code, Qwen Code, GitHub Copilot CLI, Factory Droid, Crush, Cline:** all on
  this computer, also from before Continuum was installed.
- **Cursor, VS Code, Antigravity:** chats in git projects since `continuum connect`.
- **claude.ai, chatgpt.com, gemini.google.com:** the chats you have opened in the browser since the
  extension was added. A chat from the phone or from Claude's desktop app appears once you open it
  there. Temporary chats are never kept.
- **All your older web chats at once:** ask Claude or ChatGPT for your data export (Settings, Privacy or
  Data controls), then `continuum chats import FILE.zip`.

`continuum chats` prints the list, `continuum chats show CHAT` one chat, `continuum chats forget CHAT`
deletes a kept web chat.

## Privacy

Web chats are kept as files only you can read, in `~/.continuum/chats`. Secrets Continuum recognises are
removed. Nothing is sent anywhere until you continue a chat; then the new app's provider sees it like
anything else you write there. The extension runs only on the three sites, sends them no requests, and
talks only to Continuum on this computer. A connected AI app can read your other chats through
Continuum's read-only tools when you ask it to continue one.

The extension keeps what the page shows you. The providers' terms restrict automated access; Continuum
makes none, but check them if your account matters to you, or leave the extension out and use the
data export.

## Limits

- **Phones:** the ChatGPT and Claude phone apps cannot reach your computer.
- **Browsers:** Chrome, Edge, Brave, Chromium and Vivaldi. Not Firefox or Safari.
- **The web pages can change.** If the option disappears after a redesign, update Continuum. Loading
  still has a last resort: the chat is copied, and the option tells you to paste it.
- What has been tested, and what has not: [DECISIONS.md](DECISIONS.md), D-059.

---

_Continuum is proprietary and confidential. © 2026 the Continuum copyright holder. All rights reserved. See [LICENSE](../LICENSE)._
