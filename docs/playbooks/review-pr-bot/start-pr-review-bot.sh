#!/bin/bash
# Start this working directory's PR review bot. Extra args pass through,
# e.g. ./start-pr-review-bot.sh --dry-run
set -e

export PATH="$HOME/.local/bin:$PATH"
# The bot reads ./prompt.md and keeps its state in ./.tmp/, so run from here.
cd "$(dirname "$0")"

if [[ ! -s prompt.md ]]; then
  echo "Missing or empty prompt: $PWD/prompt.md" >&2
  exit 1
fi

# TODO: replace the placeholder repos and GitHub logins with real ones.
exec pr-review-bot codex \
  --repo-url owner/repo-a \
  --repo-url owner/repo-b \
  --author author-login-a \
  --author author-login-b \
  --reviewer your-login \
  --parallel 3 \
  "$@"
