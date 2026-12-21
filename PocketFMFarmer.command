#!/bin/bash
# PocketFMFarmer.command — opens the PocketFM Farmer window on a Mac.
#
# The first start sets up what is missing, inside this folder: adb (from
# Google) and the parts for "Faster control". It also makes "PocketFM
# Farmer.app" here, to open the program with a double-click.
#
#   bash PocketFMFarmer.command             open the program
#   bash PocketFMFarmer.command --remove    remove what it added to this folder
#
# Written for the bash 3.2 that Macs come with.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE" || exit 1
VENV="$HERE/.venv"
APP="$HERE/PocketFM Farmer.app"
ADB_URL="https://dl.google.com/android/repository/platform-tools-latest-darwin.zip"
# Programs opened from the Finder do not get Homebrew's folders by themselves
export PATH="$HERE/platform-tools:/opt/homebrew/bin:/usr/local/bin:$PATH"

stop() {
    printf '\n%s\n' "$*" >&2
    # opened from the Finder: there is no Terminal to read this in
    [ -t 1 ] || osascript -e 'on run a' \
        -e 'display dialog (item 1 of a) with title "PocketFM Farmer" buttons {"OK"} default button 1' \
        -e 'end run' "$*" >/dev/null 2>&1
    exit 1
}

if [ "${1:-}" = "--remove" ]; then
    rm -rf "$VENV" "$APP" "$HERE/platform-tools"
    echo "Removed the app, adb and .venv. To remove the rest, delete this folder:"
    echo "  $HERE"
    exit 0
fi

# ---- Python with a window toolkit. Apple's own python3 is not used: its Tk is
# too old, and calling it can pop up an offer to install developer tools.
good_python() {
    "$1" -c 'import sys, tkinter
sys.exit(sys.version_info < (3, 9) or tkinter.TkVersion < 8.6)' 2>/dev/null
}
find_python() {
    for p in /opt/homebrew/bin/python3 /usr/local/bin/python3 \
             /opt/homebrew/bin/python3.[0-9]* /usr/local/bin/python3.[0-9]* \
             /Library/Frameworks/Python.framework/Versions/*/bin/python3; do
        if [ -x "$p" ] && good_python "$p"; then echo "$p"; return; fi
    done
}
if ! good_python "$VENV/bin/python"; then
    PY="$(find_python)"
    if [ -z "$PY" ] && [ -t 0 ] && command -v brew >/dev/null; then
        echo "Installing Python with a window toolkit from Homebrew (python-tk) ..."
        brew install python-tk
        PY="$(find_python)"
    fi
    if [ -z "$PY" ]; then
        open "https://www.python.org/downloads/macos/"
        stop "This needs Python. Its download page is opening: get the newest version, install it, then start this again."
    fi
    echo "Setting up the program's own folder for Python parts (.venv) ..."
    rm -rf "$VENV"
    "$PY" -m venv "$VENV" || stop "Could not create $VENV"
fi

# ---- adb
if ! command -v adb >/dev/null; then
    echo "Downloading adb from Google ..."
    if curl -fL -o platform-tools.zip "$ADB_URL" && unzip -oq platform-tools.zip; then
        rm -f platform-tools.zip
    else
        rm -f platform-tools.zip
        stop "Could not download adb. Check the internet connection, then start this again."
    fi
fi

# ---- parts for "Faster control"; farming works without them
if ! "$VENV/bin/python" -c 'import uiautomator2, websocket' 2>/dev/null &&
        [ ! -e "$VENV/no-faster-control" ]; then
    echo "Downloading the parts for Faster control ..."
    if ! "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check \
            -r requirements.txt; then
        echo "That did not work. Farming still works, with the slower control."
        echo "To try again: run this with --remove, then start it again."
        touch "$VENV/no-faster-control"
    fi
fi

if [ "${1:-}" = "--setup" ]; then exit 0; fi  # for build-mac.command

# ---- the app. Made on this Mac, so macOS does not block it as a download.
if [ ! -x "$APP/Contents/MacOS/start" ]; then
    mkdir -p "$APP/Contents/MacOS"
    cat > "$APP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>PocketFM Farmer</string>
<key>CFBundleIdentifier</key><string>local.pocketfm-farmer</string>
<key>CFBundleExecutable</key><string>start</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleVersion</key><string>1</string>
</dict></plist>
EOF
    cat > "$APP/Contents/MacOS/start" <<'EOF'
#!/bin/bash
# Runs the starter beside this app; keep the app in the program's folder.
cd "$(dirname "$0")/../../.." || exit 1
if [ ! -f PocketFMFarmer.command ]; then
    osascript -e 'display dialog "Keep PocketFM Farmer.app in the program folder. You can drag it to the Dock." with title "PocketFM Farmer" buttons {"OK"} default button 1'
    exit 1
fi
exec /bin/bash ./PocketFMFarmer.command
EOF
    chmod +x "$APP/Contents/MacOS/start"
    echo "Made \"PocketFM Farmer.app\" in this folder. Next time, double-click it."
fi

if [ ! -t 1 ]; then  # opened from the Finder: keep messages for later
    mkdir -p logs
    exec >> logs/window.log 2>&1
fi
# caffeinate: an idle Mac would go to sleep and stop farming
exec caffeinate -i "$VENV/bin/python" pocketfm_farmer.py
