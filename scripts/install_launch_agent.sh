#!/bin/sh
# Install note124 Discord bot as a per-user launchd agent.
# - Generates ~/Library/LaunchAgents/com.note124.bot.plist from template
# - Idempotent: removes old job before (re)loading, so no duplicates.
# - Never prints secrets; only paths are written to the plist.
set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
HOME_DIR="$HOME"
LOG_DIR="$HOME_DIR/Library/Logs/note124"
LAUNCH_AGENTS_DIR="$HOME_DIR/Library/LaunchAgents"
LABEL="com.note124.bot"
TEMPLATE="$SCRIPT_DIR/com.note124.bot.plist.template"
PLIST_DST="$LAUNCH_AGENTS_DIR/$LABEL.plist"
RUNNER="$REPO_DIR/scripts/run_bot.sh"
UID_NUM="$(id -u)"

mkdir -p "$LAUNCH_AGENTS_DIR" "$LOG_DIR"

if [ ! -f "$TEMPLATE" ]; then
  echo "error: template not found: $TEMPLATE" >&2
  exit 1
fi
if [ ! -f "$RUNNER" ]; then
  echo "error: runner not found: $RUNNER" >&2
  exit 1
fi

# run_bot.sh hardcodes its own cd; verify it matches this checkout.
# ProgramArguments runs run_bot.sh from the repo; cd inside handles location,
# and WorkingDirectory is set to REPO_DIR for launchd context.
HARDCODED_DIR="$(sed -n 's/^cd "\(.*\)"$/\1/p' "$RUNNER" | head -n 1)"
if [ -n "$HARDCODED_DIR" ] && [ "$HARDCODED_DIR" != "$REPO_DIR" ]; then
  echo "warning: run_bot.sh hardcodes cd \"$HARDCODED_DIR\" but repo is \"$REPO_DIR\"." >&2
  echo "warning: login-start will cd to the hardcoded dir; move repo or update runner manually." >&2
fi

# Escape sed replacement metachars (&, \, |).
esc() {
  printf '%s' "$1" | sed 's/[&|\\]/\\&/g'
}
REPO_ESC="$(esc "$REPO_DIR")"
HOME_ESC="$(esc "$HOME_DIR")"
LOG_ESC="$(esc "$LOG_DIR")"

sed -e "s|__PROJECT_DIR__|$REPO_ESC|g" \
    -e "s|__HOME_DIR__|$HOME_ESC|g" \
    -e "s|__LOG_DIR__|$LOG_ESC|g" \
    "$TEMPLATE" > "$PLIST_DST"

# Fail if any placeholder survived.
if grep -q '__PROJECT_DIR__\|__HOME_DIR__\|__LOG_DIR__' "$PLIST_DST"; then
  echo "error: unreplaced placeholder remains in $PLIST_DST" >&2
  exit 1
fi

# Safety: generated plist must contain only paths, never secrets.
if grep -Ei 'discord|token|secret|password|api[_-]?key' "$PLIST_DST" >/dev/null; then
  echo "error: generated plist looks like it contains secret material; refusing" >&2
  exit 1
fi

# Idempotent reload: remove old job if present, then load.
# shellcheck disable=SC2015
launchctl bootout "gui/$UID_NUM" "$PLIST_DST" 2>/dev/null || true
launchctl bootstrap "gui/$UID_NUM" "$PLIST_DST"

launchctl print "gui/$UID_NUM/$LABEL" | head

echo "installed: $PLIST_DST"
echo "logs: $LOG_DIR/bot.out.log $LOG_DIR/bot.err.log"
echo "next steps:"
echo "  status:    launchctl print gui/\$(id -u)/$LABEL | head"
echo "  logs:      tail -f $LOG_DIR/bot.out.log $LOG_DIR/bot.err.log"
echo "  uninstall: sh $REPO_DIR/scripts/uninstall_launch_agent.sh"
