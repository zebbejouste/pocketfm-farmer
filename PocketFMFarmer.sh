#!/usr/bin/env bash
# PocketFMFarmer.sh — opens the PocketFM Farmer window on Ubuntu (and Debian).
#
# The first start installs what is missing: a few system packages (it shows
# them and asks for your password) and, inside this folder only, the parts for
# "Faster control". It also adds an icon to your applications menu.
#
#   ./PocketFMFarmer.sh             open the program
#   ./PocketFMFarmer.sh --remove    remove the menu icon and .venv again
set -u
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
cd "$HERE" || exit 1
VENV="$HERE/.venv"
ICON="${XDG_DATA_HOME:-$HOME/.local/share}/applications/pocketfm-farmer.desktop"

stop() { printf '\n%s\n' "$*" >&2; exit 1; }

if [ "${1:-}" = "--remove" ]; then
    rm -f "$ICON"
    rm -rf "$VENV"
    echo "Removed the menu icon and .venv. To remove the rest, delete this folder:"
    echo "  $HERE"
    exit 0
fi

# ---- system packages
missing() {
    command -v python3 >/dev/null || echo python3
    python3 -c 'import tkinter' 2>/dev/null || echo python3-tk
    python3 -c 'import ensurepip, venv' 2>/dev/null || echo python3-venv
    # the second one lets you use the phone over USB without being root
    command -v adb >/dev/null || echo adb android-sdk-platform-tools-common
}
need="$(missing | tr '\n' ' ')"
if [ -n "$need" ]; then
    command -v apt-get >/dev/null ||
        stop "This needs: $need. Install them with your system's package manager, then start again."
    [ -t 0 ] || stop "Some packages are missing. Start this once from a terminal: $HERE/PocketFMFarmer.sh"
    echo "PocketFM Farmer needs these packages from Ubuntu: $need"
    echo "Installing them now. You may be asked for your password."
    # shellcheck disable=SC2086  # a list of package names
    if [ "$(id -u)" = 0 ]; then
        apt-get update && apt-get install -y $need
    elif command -v sudo >/dev/null && sudo -v; then
        sudo apt-get update && sudo apt-get install -y $need
    else
        echo "You cannot use sudo here, so this asks for the root password."
        su -c "apt-get update && apt-get install -y $need"
    fi
    need="$(missing | tr '\n' ' ')"
    [ -z "$need" ] || stop "Still missing: $need. See the messages above, then start again."
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' ||
    stop "This needs Python 3.9 or newer."

# ---- parts for "Faster control", kept in this folder; farming works without
if ! "$VENV/bin/python" -c 'import tkinter' 2>/dev/null; then
    echo "Setting up the program's own folder for Python parts (.venv) ..."
    rm -rf "$VENV"
    python3 -m venv "$VENV" || stop "Could not create $VENV"
fi
if ! "$VENV/bin/python" -c 'import uiautomator2, websocket' 2>/dev/null &&
        [ ! -e "$VENV/no-faster-control" ]; then
    echo "Downloading the parts for Faster control ..."
    if ! "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check \
            -r requirements.txt; then
        echo "That did not work. Farming still works, with the slower control."
        echo "To try again: delete the folder .venv, then start again."
        touch "$VENV/no-faster-control"
    fi
fi

# ---- menu icon (written again if this folder was moved)
if ! grep -qsF "Exec=\"$HERE/PocketFMFarmer.sh\"" "$ICON"; then
    mkdir -p "$(dirname "$ICON")"
    cat > "$ICON" <<EOF
[Desktop Entry]
Type=Application
Name=PocketFM Farmer
Comment=Unlock PocketFM episodes by watching the ads on your phone
Exec="$HERE/PocketFMFarmer.sh"
Icon=phone
Terminal=false
Categories=Utility;
EOF
    echo "Added \"PocketFM Farmer\" to your applications menu."
fi

[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] ||
    stop "There is no desktop here to open a window on. Without one, use: python3 farmer.py"
if [ ! -t 1 ]; then  # started from the menu: keep messages for later
    mkdir -p logs
    exec >> logs/window.log 2>&1
fi
exec "$VENV/bin/python" pocketfm_farmer.py
