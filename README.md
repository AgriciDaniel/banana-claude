<p align="center">
  <img
    src="screenshots/banana-claude-character-loop.gif"
    alt="Banana Claude character cycling through thirty artistic urban looks while the Banana Claude title and pixel banana remain fixed"
    width="960"
  >
</p>

<h1 align="center">Banana Claude</h1>

<p align="center">
  <strong>Create, edit, compare, and review Gemini images from Claude Code.</strong>
</p>

<p align="center">
  <a href="https://github.com/AgriciDaniel/banana-claude/actions/workflows/validate.yml"><img alt="Validation" src="https://github.com/AgriciDaniel/banana-claude/actions/workflows/validate.yml/badge.svg"></a>
  <a href="https://github.com/AgriciDaniel/banana-claude/releases/latest"><img alt="Version 4.0.0" src="https://img.shields.io/badge/version-4.0.0-ff7b6b"></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/License-MIT-f4c542"></a>
</p>

Banana Claude turns a plain-language creative request into a planned and
reviewable Gemini image workflow. It shows the prompt, model, data settings,
output destination, and nominal estimate before any paid request.

## Start here

Requirements: Claude Code 2.1.295 or newer, Python 3.11 or newer with `python3`
on `PATH`, and a Gemini API key for a billing-enabled Google AI project.
Image generation and editing run on Linux and macOS. Native Windows is not yet
supported because output publication needs an atomic no-replace rename that the
client does not implement there; planning fails with
`output_exclusive_rename_unavailable` before any provider call. Use WSL on
Windows.

```text
/plugin marketplace add AgriciDaniel/banana-claude
/plugin install banana-claude@banana-claude-marketplace
/plugin enable banana-claude@banana-claude-marketplace
/reload-plugins
```

Then ask for the image you want:

```text
/banana-claude:banana generate an urban 16:9 GitHub hero with clean left-side copy space
```

Banana Claude plans offline first and shows the prompt, the model, the price, and
what goes to Google. Then Claude Code asks you. The picture is made only after
your yes in that prompt.

**Coming from 3.x?** Read the [migration note](.github/releases/v4.0.0.md).
`--execute` and `--confirm` are gone, and the default model is now Nano Banana 3.

Update later with:

```text
claude plugin update banana-claude@banana-claude-marketplace
```

## The workflow is simple

1. **Ask:** describe the outcome in normal language.
2. **Plan:** Banana Claude builds the visual brief and chooses a route.
3. **Review:** inspect the prompt, references, privacy settings, and estimate.
4. **Approve:** your yes in Claude Code's prompt pays for one provider attempt.
5. **Create:** the image and a privacy-conscious metadata sidecar are saved.
6. **Check:** review the actual pixels, then fix, regenerate, or ship.

## What you can make

- **Generate:** pictures from 1K to 8K, also as a PNG with a real transparent
  background: campaign visuals, covers, product scenes, diagrams, concepts,
  social assets, and more.
- **Edit:** make one clear change while protecting identity, geometry, and brand
  details.
- **Continue:** iterate with a stored session, or attach the last result as a
  fresh reference.
- **Compare:** test up to three prompts across three model routes in one bounded
  portfolio.
- **Review:** check copy, crop, composition, consistency, artifacts, rights, and
  provenance.
- **Typeset:** add approved copy, fonts, logos, and trusted raster art locally
  when exact text matters.

Banana Claude uses Google's Nano Banana 3 by default. Nano Banana 2.1, Nano
Banana 2 Lite, and Nano Banana Pro are available by name, and the deprecated
Nano Banana 2 only for 512 drafts. See the dated
[Gemini model reference](skills/banana/references/gemini-models.md) for current
capabilities and pricing.

## Built for control

| Promise | How it is kept |
|---|---|
| No paid call without your yes | [`approval_gate.py`](skills/banana/scripts/approval_gate.py) refuses in code. A yes that the model writes itself does not count |
| Nothing of yours is deleted or replaced without your yes | The same gate stands before each such command |
| One yes, one attempt | An approval fits one exact plan, once, for 15 minutes. There are no automatic retries |
| No key in a command, URL, or log | Claude Code stores it and passes it to the plugin. [Limits](SECURITY.md) |
| Costs are recorded | A private ledger on your machine, without your prompts |

The plugin installs disabled, because making pictures costs money.

In bypass mode, with `claude -p`, or with an older Claude Code there is no
prompt, so the paid call is refused. You then get a command that you can run in
your own terminal window to approve that one plan. Do not put `python3` or
`bash` in general on your allow list.

## What it runs and where it connects

| Part | What it is |
|---|---|
| Local server `banana` | Python, standard library only, started by Claude Code. [Why there is a server](docs/why-an-mcp-server.md) |
| Hooks | Six entries before Bash and before the three paid tools. They read only commands and calls that belong to an approval |
| Host | `generativelanguage.googleapis.com`, after your approval |
| Key | One Gemini API key of a Google project with billing |
| Cost | Google bills you per picture and for thinking and Search. This plugin adds nothing |
| Files | Pictures in `~/Documents/banana-claude`, ledger and presets in `~/.banana`, plans and approvals in `~/.local/state/skill-approvals` |

## Tested on

Checked for version 4.0.0 on 2026-12-22:

| System | State |
|---|---|
| Linux (Fedora 45), Python 3.11 and 3.15, Claude Code 2.1.355 | Full offline suite, and the approval prompt in real sessions with a fake provider |
| macOS | Untested. A CI job for it is new and has not run yet |
| Windows | WSL untested for this version. Native Windows cannot make pictures |
| Real Gemini calls | None with this version. The new routes follow Google's documentation |

Gemini output is probabilistic. Banana Claude cannot guarantee consistency,
spelling, geometry, policy acceptance, rights clearance, or a final invoice.
Those remain review conditions, not marketing claims.

Read [Security and privacy](SECURITY.md) before production use.

## Documentation

- [User guide](docs/guide.md): installation, upgrades, workflows, and direct
  scripts
- [Prompt craft](skills/banana/references/prompt-engineering.md): visual briefs,
  consistency, composition, and recovery
- [MCP tools](skills/banana/references/mcp-tools.md): planning and execution
  contracts
- [Why there is a server](docs/why-an-mcp-server.md)
- [Security](SECURITY.md): credentials, approvals, outputs, state, and reporting
- [Changelog](CHANGELOG.md) and [version 4 release notes](.github/releases/v4.0.0.md)

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening
a pull request. For help or a reproducible bug, open an issue without keys,
private media, or full environment dumps.

## License

MIT License, see [LICENSE](LICENSE).

Built by [Agrici Daniel](https://agricidaniel.com/about), AI Workflow Architect.

[Blog](https://agricidaniel.com/blog) ·
[AI Marketing Hub](https://www.skool.com/ai-marketing-hub) ·
[YouTube](https://www.youtube.com/@AgriciDaniel) ·
[More open-source projects](https://github.com/AgriciDaniel)
