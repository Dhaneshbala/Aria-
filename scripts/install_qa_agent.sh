#!/bin/bash
# Install or remove the every-30-minute ARIA QA launchd job.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.aria.qa"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
STATE="$HOME/.aria_qa"
AGENT="$ROOT/scripts/qa_agent.py"
PYTHON="$ROOT/.venv/bin/python"

if [[ "${1:-install}" == "--uninstall" || "${1:-install}" == "uninstall" ]]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Removed $LABEL. Existing reports remain in $STATE/reports."
  exit 0
fi

if [[ ! -x "$PYTHON" ]]; then
  echo "Missing Python venv: $PYTHON" >&2
  exit 1
fi
if [[ ! -f "$AGENT" ]]; then
  echo "Missing QA agent: $AGENT" >&2
  exit 1
fi

chmod +x "$AGENT"
mkdir -p "$HOME/Library/LaunchAgents" "$STATE/reports" "$STATE/worktrees"
chmod 700 "$STATE"

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$PYTHON</string>
        <string>$AGENT</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$ROOT</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
    <key>StartInterval</key>
    <integer>1800</integer>
    <key>RunAtLoad</key>
    <true/>
    <key>ThrottleInterval</key>
    <integer>60</integer>
    <key>ProcessType</key>
    <string>Background</string>
    <key>StandardOutPath</key>
    <string>$STATE/launchd.out.log</string>
    <key>StandardErrorPath</key>
    <string>$STATE/launchd.err.log</string>
</dict>
</plist>
PLIST

chmod 600 "$PLIST"
plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl enable "gui/$(id -u)/$LABEL"
launchctl kickstart -k "gui/$(id -u)/$LABEL"

echo "Installed $LABEL (first run started now, then every 30 minutes)."
echo "Report: $STATE/reports/latest.md"
echo "Log:    $STATE/qa.log"
echo "Remove: $ROOT/scripts/install_qa_agent.sh --uninstall"
