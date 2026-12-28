#!/bin/bash
# Apartment Hunter launcher for macOS: double-click this file (or run "bash start.command" in Terminal).
cd "$(dirname "$0")" || exit 1
echo "=== Apartment Hunter ==="

# macOS quarantines downloaded files; clear that for this folder so the launcher can simply be
# double-clicked from now on.
xattr -r -d com.apple.quarantine . 2>/dev/null || true

pause_and_exit() {
  echo
  read -n 1 -s -r -p "Press any key to close this window..."
  exit "$1"
}

# 1. Find Python 3.9 or newer
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PY="$c"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.9 or newer is required."
  echo "Install it from https://www.python.org/downloads/macos/ (or run: xcode-select --install),"
  echo "then double-click start.command again."
  pause_and_exit 1
fi

# 2. Private virtual environment (first run only)
if [ ! -x ".venv/bin/python" ]; then
  echo "First run: setting things up (about a minute)..."
  "$PY" -m venv .venv || pause_and_exit 1
fi
VPY=".venv/bin/python"

# 3. Install dependencies whenever requirements.txt changes
REQ_HASH=$(shasum requirements.txt | cut -d' ' -f1)
if [ ! -f .venv/.req-hash ] || [ "$(cat .venv/.req-hash)" != "$REQ_HASH" ]; then
  "$VPY" -m pip install --quiet --upgrade pip
  "$VPY" -m pip install --quiet -r requirements.txt || pause_and_exit 1
  echo "$REQ_HASH" > .venv/.req-hash
fi

# 4. The scrapers drive a real browser. Google Chrome is used if installed; otherwise download Chromium once.
if [ ! -d "/Applications/Google Chrome.app" ] && [ ! -d "$HOME/Applications/Google Chrome.app" ] && [ ! -f .venv/.chromium-installed ]; then
  echo "Google Chrome not found - downloading a private copy of Chromium (one time, ~150 MB)..."
  "$VPY" -m patchright install chromium && touch .venv/.chromium-installed
fi

# 5. Run (opens http://127.0.0.1:8765 in your browser). Close this window or press Ctrl+C to quit.
"$VPY" -m apthunter "$@" || pause_and_exit 1
