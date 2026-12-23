#!/usr/bin/env bash
# Runs the eval cases on a copy of this plugin that is switched on. The plugin
# ships with defaultEnabled false, and the eval sandbox would leave it out.
# The Gemini tools are mocked. Extra arguments go to `claude plugin eval`.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
copy=$(mktemp -d)
trap 'rm -rf -- "$copy"' EXIT
cp -R "$root"/{.claude-plugin,.mcp.json,agents,evals,hooks,skills} "$copy/"
python3 -I - "$copy/.claude-plugin/plugin.json" <<'PY'
import json, pathlib, sys
path = pathlib.Path(sys.argv[1])
manifest = json.loads(path.read_text(encoding="utf-8"))
manifest["defaultEnabled"] = True
path.write_text(json.dumps(manifest), encoding="utf-8")
PY
claude plugin eval "$copy" --trust-plugin --scaffold --no-publish \
  --output-dir "$root/evals/results/$(date +%Y%m%dT%H%M%S)" "$@"
