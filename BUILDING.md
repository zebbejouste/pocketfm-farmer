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

**To publish a release:**

1. Set the number in `version.py` and commit.
2. On an Apple chip Mac, build the Apple chip version from that commit with
   `bash build-mac.command` (see [Mac: the .dmg](#mac-the-dmg)). GitHub rarely
   has an Apple chip machine free, so this version always comes from a Mac.
   If you have an Intel Mac too, build the Intel version on it the same way:
   GitHub sometimes finds no free Intel Mac either, and then the release stops.
3. Push `dist/PocketFMFarmer-arm64.dmg`, and `PocketFMFarmer-x86_64.dmg` if you
   built it, as the only files, to a branch named `apple-dmg`. Put a line for
   each in `.github/apple-dmg.sha256`, in the form
   `<checksum>  PocketFMFarmer-arm64.dmg` (from `shasum -a 256`), and commit.
4. Push a tag that matches `version.py`, such as `v1.13` (the release stops if
   they differ). The workflow **Release** builds the Windows and Ubuntu versions
   (and the Intel Mac one, if you didn't add it), checks that they start, adds
   the files from the Macs once their checksums match, and publishes all four
   with the text in `.github/release-notes.md`. Once they are published, the
   `apple-dmg` branch can be deleted.

The download links in the guides point to the latest release.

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
kind of chip. On GitHub, the workflow **Build Mac app** makes the Intel one.

For the Apple chip version, use python.org's Python 3.13, not Homebrew's: the
app then runs on macOS 11 and newer, instead of only the Mac's own version.

The app isn't signed by a paid Apple developer account, so macOS blocks it on
other Macs until the user presses **Open Anyway** in Privacy & Security.

## Ubuntu: the .tar.gz

On Ubuntu, run `bash build-linux.sh`. It tells you which packages it needs, and
makes `dist/PocketFMFarmer-ubuntu.tar.gz`: one program with Python, the window
toolkit, adb and uiautomator2 inside. The program runs on the version of Ubuntu
it was built on and newer ones, so GitHub's workflow **Build Ubuntu app** builds
it on 22.04, then opens it on several systems where nothing else is installed.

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
- Linux/mac users can also skip all of this — `PocketFMFarmer.sh`
  and `PocketFMFarmer.command` open the window straight from the source, and
  the CLI runs directly (README.md / START-HERE.md).