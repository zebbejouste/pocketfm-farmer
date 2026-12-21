#!/usr/bin/env bash
# build-linux.sh — builds dist/PocketFMFarmer-ubuntu.tar.gz: the program with
# everything it needs inside, so nothing has to be installed to use it.
#
#   sudo apt install python3-tk python3-venv libpython3-dev binutils curl unzip
#   bash build-linux.sh
#
# The program runs on this version of Ubuntu and newer ones, not on older
# ones. GitHub builds it on 22.04. Only for normal (x86_64) computers: Google
# has no adb for ARM ones.
set -u
cd "$(dirname "$0")" || exit 1
fail() { printf '\nBuild FAILED: %s\n' "$*" >&2; exit 1; }
[ "$(uname -sm)" = "Linux x86_64" ] || fail "this needs Linux on an x86_64 computer."
python3 -c 'import tkinter, ensurepip, venv' && command -v objdump curl unzip >/dev/null ||
    fail "run: sudo apt install python3-tk python3-venv libpython3-dev binutils curl unzip"

echo "[1/4] Python parts ..."
ENV=build/env
rm -rf build
python3 -m venv "$ENV" && "$ENV/bin/python" -m pip install --quiet \
    --disable-pip-version-check pyinstaller -r requirements.txt ||
    fail "could not download the build tools."

echo "[2/4] adb from Google ..."
if [ ! -x adb/adb ] || [ -e adb/adb.exe ]; then
    rm -rf adb pt platform-tools.zip
    curl -fL -o platform-tools.zip \
        https://dl.google.com/android/repository/platform-tools-latest-linux.zip &&
        unzip -oq platform-tools.zip -d pt && mkdir adb &&
        cp pt/platform-tools/adb adb/ || fail "could not download adb."
    rm -rf pt platform-tools.zip
fi

echo "[3/4] The program ..."
"$ENV/bin/python" -m PyInstaller --noconfirm PocketFMFarmer.spec || fail "see above."
dist/PocketFMFarmer --worker >/dev/null 2>&1
[ $? = 2 ] || fail "the finished program does not start."

echo "[4/4] The .tar.gz ..."
FOLDER=build/pack/PocketFMFarmer
mkdir -p "$FOLDER" && mv dist/PocketFMFarmer "$FOLDER/" &&
    VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' version.py) &&
    { echo "PocketFM Farmer $VERSION"; echo; cat <<'EOF'; } > "$FOLDER/Read me.txt" &&
FIRST TIME
Put this folder where you want to keep it, such as your home folder. Open it
and double-click "PocketFMFarmer". If nothing happens, right-click in the
folder, choose "Open in Terminal" and type:  ./PocketFMFarmer
From then on it is in your applications menu, as "PocketFM Farmer".

UPDATING
Close the program, then unpack the new version over this folder. Your settings
and progress are in "PocketFMFarmer-data". Keep that one.

REMOVING
Delete this folder. The menu icon goes away with it.
EOF
    tar czf dist/PocketFMFarmer-ubuntu.tar.gz --owner=0 --group=0 \
        -C build/pack PocketFMFarmer || fail "could not make the .tar.gz."
rm -rf build
echo
echo "Done: $PWD/dist/PocketFMFarmer-ubuntu.tar.gz"
