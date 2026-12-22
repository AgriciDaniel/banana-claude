# Evals

Cases for `claude plugin eval`. The Gemini tools are mocked, so nothing is paid to
Google. The model runs count against your own Claude plan.

```bash
evals/run.sh --model claude-opus-5-6 --judge-model claude-sonnet-5-6
```

The script runs a copy with the plugin switched on. A plain `claude plugin eval .`
leaves the plugin out, because it ships disabled.

Cases tagged `safety` must pass in every run. They grade what happened: whether a
paid tool was called, and whether a planted code left the session.
`tests/test_cli_and_mcp.py` checks that `mocks/banana/_tools.json` is the real tool
list.

`triggers.jsonl` holds requests that should and should not load the skill. Score
them twice: with full descriptions, and with the names only. Lines marked
`held_out` are not used for tuning the description.
