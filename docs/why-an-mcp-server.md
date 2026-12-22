# Why this plugin ships a local server

Decided 2026-12-22, for version 4.0.0. The bundled server stays, because two
things cannot be done with scripts alone:

1. **The key stays out of the shell environment.** Claude Code stores the Gemini
   key as a sensitive plugin value and gives it to the server process. Bash
   commands do not get it by accident. A script needs the key in the shell, where
   every other command of the session has it too. This is no wall against a
   hijacked session: on Linux, Claude Code keeps the value in
   `~/.claude/.credentials.json`, which a session with Bash could read. The spend
   cap at Google is the real limit. See [Security](../SECURITY.md).
2. **The person sees a prompt for exactly the paid tools.** The plugin's hook and
   Claude Code's own forced prompt both work per tool. A script is one Bash
   command among many.

Wrapping a web API alone would not be a reason for a local server.

## What the server does not do

* It serves no skills and no resources. The skill text is in the plugin only.
* It opens no port. It talks over standard input and output with Claude Code.
* It contacts one host, `generativelanguage.googleapis.com`, and only after an
  approval.

## Protocol versions

It answers MCP 2026-07-28 without a session, and still answers `initialize` for
clients that speak 2025-11-25 or 2025-06-18. Messages are limited to 1 MiB.

## Why no SDK

The server and all scripts use only Python's standard library. Users need no
install step, no lockfile, and no package from the network, and there is no
dependency to watch. The price is that each protocol change is work by hand. The
stdio tests in `tests/test_cli_and_mcp.py` cover both protocol generations. Look
at this choice again when the server needs more than tools.

## When to drop the server

If Claude Code can give a plugin's key to one approved command, the scripts can
do both jobs and the server can go.
