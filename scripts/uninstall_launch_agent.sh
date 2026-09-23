#!/bin/sh
# Uninstall note124 Discord bot launchd agent. Never deletes data.
set -eu

HOME_DIR="$HOME"
LABEL="com.note124.bot"
PLIST_DST="$HOME_DIR/Library/LaunchAgents/$LABEL.plist"
UID_NUM="$(id -u)"

# shellcheck disable=SC2015
launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
rm -f "$PLIST_DST"

echo "uninstalled: $LABEL"
echo "removed: $PLIST_DST (if it existed)"
echo "NOT deleted (left intact): repo code, .env, database, images, logs"
echo "  logs remain at: $HOME_DIR/Library/Logs/note124/"
