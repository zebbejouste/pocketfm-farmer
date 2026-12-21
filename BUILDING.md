# Building PocketFMFarmer.exe

The Windows version is a single file, `PocketFMFarmer.exe`, built from this
folder with [PyInstaller](https://pyinstaller.org). PyInstaller can only
build a Windows exe **on Windows**, so pick one of these routes:

## Route A — GitHub Actions (no Windows computer needed)

1. Fork this repository, or create your own on github.com (it can be
   private — the build doesn't need it public).
2. Upload the contents of this `pocketfm-farmer` folder to it (the web
   interface's "Upload files" is enough, or `git push`).
   Make sure `.github/workflows/build-windows.yml`,
   `PocketFMFarmer.spec` and the `.py` files are all included.
   With "Upload files", leave out `build/`, `dist/`, `logs/`, `config.json` and
   `state.json` if you have them: they can contain your Windows username or
   phone details. `git push` leaves them out for you.
3. Open the repo's **Actions** tab → select **Build Windows exe** →
   **Run workflow** (branch: main).
4. When it finishes (~3–5 minutes), open the run → **Artifacts** →
   download `PocketFMFarmer-windows` → unzip → inside is `PocketFMFarmer.exe`.
5. To publish it: open the repo's **Releases** → **Draft a new release**,
   create a tag such as `v1.0`, attach `PocketFMFarmer.exe` and press
   **Publish release**. The download links in the guides point to the latest
   release.

The workflow also fires automatically on any `v*` git tag.

## Route B — Build on any Windows computer

1. Install Python from https://www.python.org/downloads/ — **tick "Add
   python.exe to PATH"** in the installer.
2. Double-click **`build-windows.bat`** in this folder.
   It installs PyInstaller and uiautomator2, downloads Google's Android platform-tools
   (fresh, unmodified — only `adb.exe` + its DLLs are bundled), builds, and
   prints the path: `dist\PocketFMFarmer.exe`.
3. Rerun the script any time you change the code.

## What goes into the exe

- `pocketfm_farmer.py` (entry) + `gui.py` (the interface) + `config.py` /
  `devui.py` (frozen as modules)
- `adwatch.py`, `keeper.py`, `edge_scan.py` bundled as data — the GUI runs
  them as hidden workers (`PocketFMFarmer.exe --worker <name>`)
- `adb/` — Google's `adb.exe` (+ DLLs), downloaded at build time
- **Nothing personal**: user settings (`config.json`), progress
  (`state.json`) and logs are created on the user's machine in
  `PocketFMFarmer-data` next to the exe or Mac app, never baked into it.

## Mac: the .dmg

On a Mac, run `bash build-mac.command`. It makes `dist/PocketFMFarmer-arm64.dmg`
(Apple chip) or `dist/PocketFMFarmer-x86_64.dmg` (Intel), for Macs with the same
kind of chip. On GitHub, the workflow **Build Mac app** makes both.

The app isn't signed by a paid Apple developer account, so macOS blocks it on
other Macs until the user presses **Open Anyway** in Privacy & Security.

## Notes

- The exe is **not code-signed**, so Windows SmartScreen shows "Windows
  protected your PC" on first run (More info → Run anyway). WINDOWS.md
  tells users this. A paid code-signing certificate removes the warning.
- `uiautomator2`/`websocket-client` **are** bundled (installed from
  `requirements.txt` at build time) so the "Faster control" option works.
  It is off until the user ticks it; otherwise the exe uses plain adb.
- For **public** distribution, check Google's Android SDK license terms for
  redistributing unmodified platform-tools; the build script always fetches
  them fresh from Google rather than committing binaries.
- Linux/mac users don't need any of this — `PocketFMFarmer.sh`
  and `PocketFMFarmer.command` open the window straight from the source, and
  the CLI runs directly (README.md / START-HERE.md).