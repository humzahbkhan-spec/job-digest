#!/usr/bin/env bash
# ============================================================
# setup_schedule.sh — install a macOS launchd job (or cron job
# as fallback) to run job_digest.py daily at 9:00 AM.
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON="$(command -v python3)"
PLIST_LABEL="com.jobdigest.daily"
PLIST_PATH="$HOME/Library/LaunchAgents/${PLIST_LABEL}.plist"

echo "=== Job Digest — Schedule Setup ==="
echo ""
echo "  Script dir : $SCRIPT_DIR"
echo "  Python     : $PYTHON"
echo ""

# ----- Helper: install launchd plist (preferred on macOS) -----
install_launchd() {
    # Unload existing, if any
    launchctl list "$PLIST_LABEL" &>/dev/null && launchctl unload "$PLIST_PATH" 2>/dev/null || true

    mkdir -p "$HOME/Library/LaunchAgents"

    cat > "$PLIST_PATH" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${PLIST_LABEL}</string>

    <key>ProgramArguments</key>
    <array>
        <string>${PYTHON}</string>
        <string>${SCRIPT_DIR}/job_digest.py</string>
        <string>--config</string>
        <string>${SCRIPT_DIR}/config.yaml</string>
    </array>

    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>9</integer>
        <key>Minute</key>
        <integer>0</integer>
    </dict>

    <key>StandardOutPath</key>
    <string>${SCRIPT_DIR}/logs/launchd_stdout.log</string>
    <key>StandardErrorPath</key>
    <string>${SCRIPT_DIR}/logs/launchd_stderr.log</string>

    <key>WorkingDirectory</key>
    <string>${SCRIPT_DIR}</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/usr/local/bin:/usr/bin:/bin</string>
    </dict>
</dict>
</plist>
PLIST

    launchctl load "$PLIST_PATH"
    echo "✓ launchd plist installed at:"
    echo "  $PLIST_PATH"
    echo ""
    echo "  It will run daily at 09:00."
    echo "  If your Mac is asleep at 9 AM, the job runs when it next wakes."
    echo ""
    echo "Useful commands:"
    echo "  launchctl list | grep jobdigest   # check status"
    echo "  launchctl unload $PLIST_PATH      # disable"
    echo "  launchctl load   $PLIST_PATH      # re-enable"
}

# ----- Helper: install crontab entry (Linux fallback) -----
install_cron() {
    CRON_LINE="0 9 * * * ${PYTHON} ${SCRIPT_DIR}/job_digest.py --config ${SCRIPT_DIR}/config.yaml >> ${SCRIPT_DIR}/logs/cron.log 2>&1"

    # Avoid duplicate entries
    ( crontab -l 2>/dev/null | grep -v "job_digest.py" ; echo "$CRON_LINE" ) | crontab -

    echo "✓ Cron job installed:"
    echo "  $CRON_LINE"
    echo ""
    echo "  Verify with: crontab -l"
}

# ----- Main -----
mkdir -p "$SCRIPT_DIR/logs" "$SCRIPT_DIR/data"

if [[ "$(uname)" == "Darwin" ]]; then
    echo "Detected macOS — using launchd."
    echo ""
    install_launchd
else
    echo "Detected Linux — using cron."
    echo ""
    install_cron
fi

echo ""
echo "To test manually:"
echo "  ${PYTHON} ${SCRIPT_DIR}/job_digest.py --dry-run"
echo ""
echo "Done."
