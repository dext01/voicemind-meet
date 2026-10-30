#!/usr/bin/env bash
# Install only VoiceMind's two per-user services. No sudo and no unrelated jobs.
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/python deploy/mac-launchagent.py
.venv/bin/python scripts/pilot.py stop
launch_dir="$HOME/Library/LaunchAgents"
mkdir -p "$launch_dir"
for label in ru.voicemind.meet ru.voicemind.meet.backup; do
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  install -m 600 ".runtime/$label.plist" "$launch_dir/$label.plist"
  launchctl bootstrap "gui/$(id -u)" "$launch_dir/$label.plist"
done
printf 'VoiceMind installed for this user. Status: .venv/bin/python scripts/pilot.py status\n'
