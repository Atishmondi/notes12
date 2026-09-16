#!/bin/sh
# Note124 Discord bot launcher (launchd wrapper).
# - cd's into the repo
# - loads .env into the environment (never prints values)
# - execs the bot entrypoint
set -eu
cd "/Users/atishmondi/Documents/note124"
set -a
# shellcheck disable=SC1091
. "./.env"
set +a
exec /opt/homebrew/bin/uv run python -m note124.discord_bot
