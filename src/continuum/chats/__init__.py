# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Continue a complete chat in another AI app (D-059).

``library`` lists the person's chats from every app and loads one completely; ``local``
reads the coding agents' own files, ``web`` the chats of claude.ai, chatgpt.com and
gemini.google.com, ``journal`` the apps only Continuum's hooks see; ``render`` writes the
chat as the text the next AI reads. The option to pick a chat appears inside the other app:
``interfaces/mcp_facade`` (ChatGPT's desktop app, Claude Desktop, coding agents) and
``extension`` through ``browser_host`` (the web pages)."""
