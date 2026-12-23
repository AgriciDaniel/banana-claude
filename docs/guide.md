# Banana Claude guide

Use this guide when you need more than the quick start in the
[README](../README.md). It covers installation, upgrades, everyday workflows,
and direct script use. The deeper provider and security contracts stay in the
focused references linked at the end.

## Requirements

- Claude Code 2.1.336 or newer. In older versions the approval prompt can be
  missing or overridden, so update before you pay for a picture
- Python 3.11 or newer, available as `python3`
- A Gemini API key for a billing-enabled Google AI project
- Linux or macOS for image generation and editing; on Windows, use WSL

Current Gemini image routes do not have a free API inference tier. Review the
plan and nominal estimate before every paid request. A nominal estimate is not
an invoice cap.

### Why this Claude Code version

Banana asks you through a hook that shows the plan and adds a one-time ticket to
the approved call. Each of these versions repaired a part of that. The quotes are
from [Claude Code's changelog](https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md),
read on 2026-12-23.

| Version | Changelog | Why Banana needs it |
|---|---|---|
| 2.1.211 | "Fixed auto mode overriding a PreToolUse hook's `ask` decision for unsandboxed Bash" | The scripts ask through such a hook |
| 2.1.314 | "Fixed hooks matching Bash not running on shell commands started by the Monitor tool" | The hook also refuses an approval by the agent |
| 2.1.321 | "Fixed a PreToolUse hook's `ask` being lost when another hook's `defer` finished first and could not be honored" | You may have hooks of other plugins |
| 2.1.326 | "Improved how a PreToolUse hook's `updatedInput` is kept when more than one hook answers a tool call" | The ticket travels in `updatedInput` |
| 2.1.336 | "Fixed a plugin's hooks sometimes being dropped after `/reload-plugins`" | The install steps below end with that command |

### If your Claude Code is older

`plugin.json` states the same version in `engines`. Claude Code 2.1.323 to 2.1.335
does not install, update, or load Banana ("it needs Claude Code >=2.1.336", in the
words of 2.1.357), and 2.0.15 to 2.1.75 reject the plugin with `Unrecognized key`.
Run `claude update`, then the install steps below.

Versions 2.1.76 to 2.1.322 do not check the field and load Banana without a
warning. A copy in a local folder, for example with `--plugin-dir`, loads outside
the range too. In both cases compare `claude --version` with the version above
yourself.

Sources, read on 2026-12-23: the
[manifest reference](https://code.claude.com/docs/en/plugins/manifest-reference#fields)
for the field and the versions that reject it, and the changelog of 2.1.323 for the
check. The local folder is what 2.1.357 did in our test.

## Install the Claude Code plugin

Add the marketplace, install the plugin, then enable it when you are ready to
connect a paid Google service:

```text
/plugin marketplace add AgriciDaniel/banana-claude
/plugin install banana-claude@banana-claude-marketplace
/plugin enable banana-claude@banana-claude-marketplace
/reload-plugins
```

Claude Code asks for `google_ai_api_key`. The plugin marks this value as
sensitive, so Claude Code keeps it in its credential store and out of the shell
environment. On Linux that store is a file that you, and so a session with Bash,
can read. Do not paste the key into chat, an issue, or a command.

Start with a plain-language request:

```text
/banana-claude:banana generate a restrained 16:9 hero image for a ceramics studio
```

Banana Claude first returns a plan with the exact prompt, model, reference
files, data settings, output folder, and price. When you agree, Claude Code
asks once more in its own prompt. That answer is the approval, for this plan
only, once, within 15 minutes.

Before production use, configure the experimental monthly spend cap for the
Google project in [AI Studio](https://aistudio.google.com/docs/billing.md#spend-caps).
Google documents enforcement latency and possible overages, so this complements
the per-request approval instead of replacing it.

## Local plugin development

```bash
git clone https://github.com/AgriciDaniel/banana-claude.git
cd banana-claude
claude --plugin-dir .
```

Use `/reload-plugins` after changing plugin files.

## Standalone compatibility skill

The standalone install provides `/banana` and the direct planning scripts. It
does not provide the plugin-managed MCP server, specialist agents, or sensitive
key configuration.

```bash
git clone https://github.com/AgriciDaniel/banana-claude.git
cd banana-claude
./install.sh
```

Inspect the installer before running it. It refuses to overwrite an unowned
skill. A previous managed install and an uninstalled one move to
`~/.claude/banana-backups`, outside the skills folder, so Claude Code no longer
loads them. Earlier installers left such copies inside `~/.claude/skills`. The
installer and `doctor.py` name them, and `doctor.py --move-old-copies` moves them
after you type `move` in your own terminal window.

Standalone paid execution reads only `GEMINI_API_KEY`. Configure it through your
normal secret manager. Banana Claude deliberately ignores generic Google key
aliases so an ambient credential cannot silently select another project or
billing account.

## Upgrade from 3.x

Read the [version 4 release notes](../.github/releases/v4.0.0.md). In short:

```text
claude plugin update banana-claude@banana-claude-marketplace
```

Then start a new session. Pictures, ledger, and presets stay as they are. Plans
made before the update have to be made again. Scripts of your own that pass
`--execute` or `--confirm` need the new steps below.

### Going back to 3.1.0

Plugin:

```text
claude plugin marketplace remove banana-claude-marketplace
claude plugin marketplace add AgriciDaniel/banana-claude#v3.1.0
claude plugin install banana-claude@banana-claude-marketplace
claude plugin enable banana-claude@banana-claude-marketplace
```

The first command also removes the plugin and its stored key, so enter the key
again. Standalone, in your checkout:

```bash
./install.sh --uninstall
git checkout v3.1.0
./install.sh
```

What to know first:

- In 3.1.0 the model can approve its own paid call again.
- Your ledger works in both versions.
- Presets made with 4.0.0 name Nano Banana 3 when you did not pass a model, and
  3.1.0 refuses them. Make them again with `--model gemini-nano-banana-2.1`.

## Upgrade from 1.4.1 or 2.1.0

Public 1.4.1 and 2.1.0 installs may have left an unpinned third-party MCP entry,
a raw Google key in Claude settings, an obsolete skill directory, or a
key-bearing shell command. Installing a newer version does not remove that
residue.

Use a checkout of the current version to review the old footprint before enabling the new
plugin.

1. Run the redacted, read-only scan:

   ```bash
   python3 -I skills/banana/scripts/legacy_cleanup.py scan --json
   ```

2. If cleanup is needed, preview the proposal, then start it. It prints a plan and
   an `approve` command and exits 3. Run the two printed commands:

   ```bash
   python3 -I skills/banana/scripts/legacy_cleanup.py remediate --dry-run --json
   python3 -I skills/banana/scripts/legacy_cleanup.py remediate --json
   ```

3. If the scan reports a stored credential, revoke or rotate it in
   [Google AI Studio](https://aistudio.google.com/apikey). Deleting a settings
   entry cannot retract a key that was previously stored, logged, or copied to
   a backup. Keep private backups private.

4. Install the plugin, then run the read-only doctor from the checkout or the
   installed skill directory:

   ```bash
   python3 -I skills/banana/scripts/doctor.py --json
   ```

5. If an old cost ledger is present, preview its migration, start it, and approve
   it in the same way:

   ```bash
   python3 -I skills/banana/scripts/cost_tracker.py migrate-v1 --dry-run
   python3 -I skills/banana/scripts/cost_tracker.py migrate-v1
   ```

6. Repeat this for each old preset:

   ```bash
   python3 -I skills/banana/scripts/presets.py migrate-v1 quiet-precision --dry-run
   python3 -I skills/banana/scripts/presets.py migrate-v1 quiet-precision
   ```

These scans, cleanup steps, and migrations are local. They do not call Google.
Retain the reported backups until the doctor, migrated state, and one normal
offline planning flow have been reviewed.

## Everyday workflows

### Generate

```text
/banana-claude:banana generate a product launch visual with exact left-side copy space
```

Banana Claude turns the request into a compact visual brief, then compiles only
the fields needed for the approved provider prompt.

### Edit while preserving the source

```text
/banana-claude:banana edit /path/to/source.png change only the jacket to rust orange
```

The edit plan names the exact change and what must stay untouched. If identity
or geometry drifts, restart from the original instead of editing the failed
output again.

### Compare model routes

```text
/banana-claude:banana portfolio compare a direct direction and one justified risk on Nano Banana 3 and Pro
```

A portfolio can compare up to three prompts across three routes. It is capped at
nine provider requests, three at a time. One approval covers the whole set, and
the plan shows the total price first.

### Continue an image

A stored session can be continued on most routes, after you accept that Google
keeps the data. All other requests send `store: false`. Lite iterates by attaching
the accepted output as a new reference.

Read the current retention details in
[cost planning](../skills/banana/references/cost-tracking.md#storage-and-retention-disclosure).

### Review the pixels

Every result should be checked for required content, copy, composition, crop,
identity, product geometry, brand locks, artifacts, rights, and provenance. The
workflow returns one of four honest outcomes: Pass, Targeted fix, Regenerate, or
Blocked.

Use the full [visual review and recovery checklist](../skills/banana/references/review-and-recovery.md)
for production work.

### Add exact copy locally

For legal copy, logos, approved fonts, or dense layouts, generate the visual
field first and add exact text or trusted raster assets with the deterministic
SVG compositor. This guarantees the characters in the vector layer, not the
pixels produced by an unknown renderer.

See [post-processing](../skills/banana/references/post-processing.md#exact-copy-composition)
for the complete typesetting and delivery workflow.

## Direct script workflow

The scripts plan first. A simple picture needs no separate brief file:

```bash
python3 -I skills/banana/scripts/generate.py \
  --prompt "A quiet editorial still life" \
  --aspect-ratio 16:9 \
  --resolution 1K
```

This prints the plan with its price and two commands, sends nothing, and exits 3,
which means "needs approval".

1. Run the printed `approval_gate.py approve <id>` in your own terminal window. It
   shows the whole plan and asks you.
2. Run the printed `approval_gate.py run <id>`. It makes exactly that one call.

A plan lasts 15 minutes. A second picture needs a second plan.

Editing, references, Search, video, stored continuation, and portfolios require
an accepted `banana.visual-brief.v1` JSON file. Read the
[visual brief contract](../skills/banana/references/prompt-engineering.md#versioned-contract)
and [MCP tool reference](../skills/banana/references/mcp-tools.md) before using
those surfaces directly.

No script accepts an API key argument. The key is sent in a request header,
never in the request URL.

## Pick a route

| Route | Use it for |
|---|---|
| Nano Banana 3 (default) | General work, 1K to 8K, transparent PNG, Search, video-derived images |
| Nano Banana 2.1 | The former default, by name |
| Nano Banana 2 Lite | Fast 1K drafts and volume work without Search |
| Nano Banana Pro | Dense text, localization, brand precision, style references |
| Nano Banana 2 (deprecated) | Only 512 drafts |

Model status, features, pricing, and provider behavior can change. Check the dated
[Gemini model reference](../skills/banana/references/gemini-models.md) before a
release, procurement decision, or durable budget commitment.

## Know the limits

- Gemini output is probabilistic. Consistency, spelling, geometry, policy
  acceptance, rights, and production fitness still need human review.
- A Banana Claude estimate covers the named image-output assumption. It is not
  a complete invoice or a hard provider spending cap.
- Stored continuation and Search grounding have provider retention conditions.
  Read the disclosed plan before approval.
- Paid provider calls and pixel acceptance never run in public CI.

## Go deeper

- [Security and privacy](../SECURITY.md)
- [Current Gemini models](../skills/banana/references/gemini-models.md)
- [Visual brief and prompt craft](../skills/banana/references/prompt-engineering.md)
- [MCP tools](../skills/banana/references/mcp-tools.md)
- [Cost planning](../skills/banana/references/cost-tracking.md)
- [Visual review and recovery](../skills/banana/references/review-and-recovery.md)
- [Contributing](../CONTRIBUTING.md)
