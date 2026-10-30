#!/usr/bin/env bash
# Keep all data, configuration, backups and model files.
set -euo pipefail
for label in ru.voicemind.meet.backup ru.voicemind.meet; do
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  rm -f "$HOME/Library/LaunchAgents/$label.plist"
done
