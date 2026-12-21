#!/bin/bash
# build-mac.command — builds dist/PocketFMFarmer-<chip>.dmg. Runs on a Mac only.
#
#   bash build-mac.command
#
# Everything it needs goes into this folder. The app works on Macs with the
# same kind of chip as this one (arm64 = Apple, x86_64 = Intel).
set -u
cd "$(dirname "$0")" || exit 1
fail() { printf '\nBuild FAILED: %s\n' "$*" >&2; exit 1; }
[ "$(uname)" = Darwin ] || fail "a .dmg can only be built on a Mac."
DMG="dist/PocketFMFarmer-$(uname -m).dmg"

echo "[1/4] Python and its parts ..."
bash ./PocketFMFarmer.command --setup || exit 1
PY="$PWD/.venv/bin/python"
"$PY" -m pip install --quiet --disable-pip-version-check --upgrade \
    pyinstaller -r requirements.txt || fail "could not download the build tools."

echo "[2/4] adb from Google ..."
if [ ! -x adb/adb ] || [ -e adb/adb.exe ]; then
    rm -rf adb pt platform-tools.zip
    curl -fL -o platform-tools.zip \
        https://dl.google.com/android/repository/platform-tools-latest-darwin.zip &&
        unzip -oq platform-tools.zip -d pt && mkdir adb &&
        cp pt/platform-tools/adb adb/ || fail "could not download adb."
    rm -rf pt platform-tools.zip
fi

echo "[3/4] The app ..."
"$PY" -m PyInstaller --noconfirm --clean PocketFMFarmer.spec || fail "see above."
APP="dist/PocketFM Farmer.app"
"$APP/Contents/MacOS/PocketFMFarmer" --worker >/dev/null 2>&1
[ $? = 2 ] || fail "the finished app does not start."

echo "[4/4] The .dmg ..."
rm -rf build/dmg "$DMG"
mkdir -p build/dmg && cp -R "$APP" build/dmg/ &&
    ln -s /Applications build/dmg/Applications &&
    hdiutil create -volname "PocketFM Farmer" -srcfolder build/dmg -ov \
        -format UDZO "$DMG" || fail "could not make the .dmg."
# The app is in the .dmg now. macOS would list these copies as apps too.
rm -rf build "$APP" dist/PocketFMFarmer
echo
echo "Done: $PWD/$DMG"
