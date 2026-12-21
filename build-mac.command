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
# The app comes in a folder, because it keeps its data beside itself.
FOLDER="build/dmg/PocketFM Farmer"
rm -rf build/dmg "$DMG"
mkdir -p "$FOLDER" && cp -R "$APP" "$FOLDER/" &&
    cat > "build/dmg/Read me.txt" <<'EOF' &&
FIRST TIME
Drag the folder "PocketFM Farmer" onto Applications, then open the app in it.

UPDATING
Quit the app. Open the folder "PocketFM Farmer" here and the one in
Applications. Drag only the app from here to there, and choose Replace.

Don't replace the whole folder: your settings and progress are in it, in
"PocketFMFarmer-data".
EOF
    ln -s /Applications build/dmg/Applications || fail "could not fill the .dmg."
# macOS may still be scanning the new app: "Resource busy". Then try again.
try=1
until hdiutil create -volname "PocketFM Farmer" -srcfolder build/dmg -ov \
        -format UDZO "$DMG"; do
    [ $try -lt 6 ] || fail "could not make the .dmg."
    echo "Trying again in $((try * 5)) seconds ..."
    sleep $((try * 5))
    try=$((try + 1))
done
# The app is in the .dmg now. macOS would list these copies as apps too.
rm -rf build "$APP" dist/PocketFMFarmer
echo
echo "Done: $PWD/$DMG"
