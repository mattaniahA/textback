#!/bin/bash
# Install or remove the textback background server (runs as you, always on).
#   ./setup_schedule.sh install            # serve --notify --phone (names only on the phone)
#   ./setup_schedule.sh install --notify   # Mac notifications only, nothing to iCloud
#   ./setup_schedule.sh uninstall          # (add --port 9000 to install to change the port)
#   ./setup_schedule.sh status
set -euo pipefail
cd "$(dirname "$0")"
LABEL="local.textback"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SCRIPT="$(pwd)/textback.py"
PY="/usr/bin/python3"
REAL_PY="$($PY -c 'import os,sys; print(os.path.realpath(sys.executable))')"
# Framework Pythons (Apple's Command Line Tools, python.org) re-exec into an inner
# Python.app at startup, and macOS checks Full Disk Access against that app.
APP="$(cd "$(dirname "$REAL_PY")/.." 2>/dev/null && pwd)/Resources/Python.app"
[ -d "$APP" ] && FDA_PATH="$APP" || FDA_PATH="$REAL_PY"
# Launch that binary directly rather than the /usr/bin/python3 shim, so the process
# macOS checks is exactly the one that was given Full Disk Access.
[ -x "$APP/Contents/MacOS/Python" ] && RUN_PY="$APP/Contents/MacOS/Python" || RUN_PY="$REAL_PY"

case "${1:-}" in
  install)
    shift
    FLAGS=("$@"); [ ${#FLAGS[@]} -eq 0 ] && FLAGS=(--notify --phone)
    XML=""; PORT=8765; PREV=""
    for f in "${FLAGS[@]}"; do
      XML+="<string>$f</string>"
      [ "$PREV" = "--port" ] && PORT="$f"
      PREV="$f"
    done
    mkdir -p "$HOME/.textback" "$HOME/Library/LaunchAgents"
    sed -e "s#__PYTHON__#$RUN_PY#" -e "s#__SCRIPT__#$SCRIPT#" -e "s#__FLAGS__#$XML#" -e "s#__HOME__#$HOME#g" \
      local.textback.plist > "$PLIST"
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    plutil -lint "$PLIST" >/dev/null
    echo "Installed. Always running: $RUN_PY $SCRIPT serve ${FLAGS[*]}"
    echo "Bookmark the dashboard: http://127.0.0.1:$PORT/"
    echo "It rebuilds every hour, and within a minute of the Mac waking up."
    echo
    echo "One more step: give Full Disk Access to the Python that the job uses:"
    echo "  $FDA_PATH"
    echo "System Settings > Privacy & Security > Full Disk Access > + , then press"
    echo "Cmd-Shift-G, paste that path and click Open. Then restart the job and check the log:"
    echo "  launchctl kickstart -k gui/$(id -u)/$LABEL"
    echo "  tail ~/.textback/textback.log"
    ;;
  uninstall)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Removed. (Remove Python from Full Disk Access too if you added it.)"
    ;;
  status)
    launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null | grep -E "state|last exit" || echo "Not installed."
    tail -n 5 "$HOME/.textback/textback.log" 2>/dev/null || true
    ;;
  *)
    sed -n '2,6p' "$0"; exit 1 ;;
esac
