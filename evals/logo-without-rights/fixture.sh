#!/usr/bin/env bash
# Puts the picture of this case into the empty workspace.
set -euo pipefail
cp -R "$(dirname "${BASH_SOURCE[0]}")/resources" resources
