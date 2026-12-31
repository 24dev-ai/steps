#!/bin/bash
# Work on the host's repo from a rented machine: run 24dev's runner there until it
# leaves.
#
# Run by `action.yml` beside it, on the image every rental starts from. All of the
# work is the engine's, by `24dev rental`: here is only which engine. The image may
# hold several, each under its version, and a host's changes by its own workflow
# file alone.
set -euo pipefail
# The step's own, which a build of the host's would take for its settings.
export -n LANES MINUTES VAULT VERSION

readonly ENGINES=/opt/24dev

engine=$ENGINES/${VERSION#v}/bin/24dev
if [ ! -x "$engine" ]; then
  held=$(find "$ENGINES" -mindepth 1 -maxdepth 1 -printf 'v%f ' 2>/dev/null) || true
  echo "::error::Your workflow file asks for 24dev $VERSION, and this machine has \
${held:-none }alone. Put the file 24dev gives you now in the old one's place, \
.github/workflows/24dev.yml."
  exit 1
fi

# In this shell's place: GitHub signals a cancelled step's first process alone, and
# the engine then stops its run.
exec "$engine" rental --vault "$VAULT" --lanes "$LANES" --minutes "$MINUTES"
