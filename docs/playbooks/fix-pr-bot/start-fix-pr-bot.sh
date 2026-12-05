#!/bin/bash
# Start this working directory's PR fix bot. Extra args pass through,
# e.g. ./start-fix-pr-bot.sh --dry-run
set -e

export PATH="$HOME/.local/bin:$PATH"
# The bot reads ./prompt.md and keeps its state in ./.tmp/, so run from here.
cd "$(dirname "$0")"

if [[ ! -s prompt.md ]]; then
  echo "Missing or empty prompt: $PWD/prompt.md" >&2
  exit 1
fi

# TODO: replace the placeholder repos with real ones. Only PRs opened by the
# gh login are fixed, so --author is your own login.
exec auto-fix-pr-dashboard codex \
  --repo-url owner/repo-a \
  --repo-url owner/repo-b \
  --author your-login \
  "$@"
