# Start Here — Setup in Plain English

This guide walks you through everything, step by step, no technical knowledge
needed. Follow the steps in order. If a step says "you should see something",
check that it appears before moving on — if not, stop and re-read that step.

**This guide is for the command-line version on Mac and Linux computers.
Commands are written as `python3 farmer.py ...` — type them exactly like
that.**

> **There's an easier way with a window** on Ubuntu with a desktop and on a
> Mac, with nothing to install: see
> [Ubuntu: get started](README.md#ubuntu-get-started) or
> [Mac: get started](README.md#mac-get-started).

> **Windows users: skip this guide.** There's a no-install version for
> Windows — see the note at the bottom.

---

## Before you start — what you need

- [ ] An **Android phone** with the **PocketFM app installed and signed in**
- [ ] A **USB cable** that can transfer data (the one your phone came with, or a decent replacement — some cheap cables only charge)
- [ ] A **computer**: Mac or Linux
- [ ] Internet on the computer
- [ ] About 30 minutes

---

## Step 1 — Install Python

Python is the program that runs the farmer.

### Mac

1. Open **Terminal** (press Cmd+Space, type `Terminal`, press Enter)
2. Type `python3 --version` and press Enter
3. If a box pops up offering to install developer tools, click **Install** and wait
4. If you see a version number like `Python 3.9.6`, you're done

### Linux

Python is almost certainly already installed. Check by opening a terminal and
typing `python3 --version`. If it says "command not found", install it with
`sudo apt install python3` (Ubuntu) or `sudo dnf install python3` (Fedora).

### Check it worked

Close the terminal/window completely, open a **new** one, and type:

```
python3 --version
```

You should see a version number. If you do, continue.

---

## Step 2 — Install ADB

ADB is a small program that lets your computer talk to your phone.

### Mac

1. Install **Homebrew**, a free installer for tools like this one: open
   **https://brew.sh**, copy the one line shown there, paste it into
   **Terminal** and press Enter. It asks for your Mac password.
2. When it finishes, paste this line and press Enter. It installs ADB and two
   small tools the farmer needs that Macs don't come with:

   ```
   brew install android-platform-tools flock coreutils
   ```

3. **Close Terminal and open it again**
4. Type `adb version` and press Enter — you should see a version number

> If something doesn't work, please open an issue — or use the
> [Mac app](README.md#mac-get-started) instead.

### Linux

Open a terminal and run one of these:

- Ubuntu/Debian: `sudo apt install adb`
- Fedora: `sudo dnf install android-tools`

Then check with `adb version`.

---

## Step 3 — Prepare your phone

1. **Install PocketFM** from the Play Store and sign in like you normally would.
2. **Turn on USB debugging:**
   - Open the phone's **Settings**
   - Go to **About phone** (on Samsung: **About phone → Software information**)
   - Find **"Build number"** and **tap it 7 times** — you'll see a message
     saying "You are now a developer"
   - Go **back** to the main Settings list, find **Developer options**
     (often under **System**; or just use the Settings search bar and type
     "developer")
   - Turn on **"USB debugging"**
3. **Screen lock:** if your phone asks for a PIN, pattern, or password to wake
   up, it's best to remove it while farming
   (Settings → Security / Lock screen → None). The farmer opens a
   lock screen without a PIN by itself, but with one, it pauses until you
   unlock the phone. You can add the lock back later.

---

## Step 4 — Open a terminal in the farmer folder

The farmer lives in a folder named `pocketfm-farmer`. To get it, press the
green **Code** button on the project's GitHub page, choose **Download ZIP**, and
unzip it (the folder may be called `pocketfm-farmer-main`).
You need to open a terminal **inside that folder**:

- **Mac:** open Terminal, type `cd ` (with a space after it), then **drag the
  pocketfm-farmer folder onto the Terminal window** — the folder path appears
  automatically — press Enter
- **Linux:** right-click inside the folder and choose **"Open in Terminal"**
  (on many systems), or open a terminal, type `cd `, drag the folder in, Enter

---

## Step 5 — Connect the phone

1. **Plug the phone into the computer** with the USB cable
2. In the terminal, type `python3 farmer.py connect` and press Enter
3. **Look at your phone:** a popup will appear asking **"Allow USB debugging?"**
   — tick the box that says **"Always allow from this computer"**, then tap
   **Allow**
4. You should see **`device saved: ...`** and **`PocketFM: installed`**. If it
   says PocketFM is not installed, install it on the phone and sign in, then
   run `connect` again

> Tip: if the phone's battery is low, plug it into a wall charger too — but
> the USB cable to the computer must stay connected. Some desktop USB ports
> are weak; a rear port or a powered hub is more reliable.

---

## Step 6 — Choose the series to farm

1. In the same terminal, type `python3 farmer.py series` and press Enter
2. Get the series' link onto your computer: open the series on pocketfm.com
   in your browser and copy the address, or in the PocketFM app tap **Share →
   Copy link** and send it to yourself (for example, by email). Then press
   Enter to choose **1** and paste it. The other two choices only work on rooted phones
   with the root option on (`python3 farmer.py options --root on`)
3. The program opens the series on the phone and shows the title it found —
   **check that it's the right series**. Press Enter to keep it, or type the
   exact title if it got it wrong
4. The title matters: the farmer uses it to recognize the series page, so it
   must match what the app shows
5. You should see **`series saved: ...`**. On a phone without root, the next
   line says **`wall: unknown yet`**. That's normal: the farmer finds your last
   unlocked episode by itself during the first unlock

To switch to another series later, stop farming and run `series` again. The
program remembers how far each series got.

---

## Step 7 — Start farming

> **Tip, to start faster:** in the PocketFM app, open your series and scroll
> to the blue **"Unlock … episodes"** banner just below your last unlocked
> episode. Leave it on screen and start farming: the farmer taps it right
> away. Otherwise it scrolls to find the banner, which can take a long time
> when many episodes are unlocked.

1. Type `python3 farmer.py run` and press Enter
2. The phone will start working by itself: it opens PocketFM, finds the
   "Unlock episodes with ads" banner, and taps through the ads
3. **Leave everything alone:**
   - Phone stays plugged in and connected to the computer
   - Computer stays on (don't let it go to sleep if it can avoid it)
   - **Don't use the phone for anything else** while farming — the farmer is
     driving the screen
4. To **stop**, press **Ctrl+C** in the terminal window, or run
   `python3 farmer.py stop` in another terminal

### Checking on it later

- `python3 farmer.py status` — shows whether it's running and the latest log
  lines
- `python3 farmer.py --version` — shows which version you have
- PocketFM allows a limited number of ads per day. When the limit is reached
  the farmer waits, and resumes farming shortly after midnight, or sooner if
  ads come back (it checks every 15 minutes). This is normal — no action
  needed. It can play your series meanwhile: see **Keep playing** below
- When every episode that's out is unlocked, the log says `ALL UNLOCKED`. Leave
  it running: it looks for new episodes every 30 minutes and unlocks them

---

## Optional features (all off unless you turn them on)

Change **Faster control** and **Use root** while farming is stopped; most
people don't need them. The [README](README.md#optional-features) explains
each in full.

- **Keep playing** plays your series once the ads run out, until the farmer
  can watch ads again. The reason is to unlock the free chapters: listening on
  while you wait unlocks them. You can switch it at any time:

  ```
  python3 farmer.py options --keep-playing on
  ```

  To turn it off: `python3 farmer.py options --keep-playing off`

- **Faster control** reads and taps the screen much faster, and finds more ad
  close buttons. It works on every phone and doesn't need root. It copies one
  small script (about 4 MB, not an app) to the phone:

  ```
  pip install uiautomator2 websocket-client
  python3 farmer.py options --install-uiautomator2
  ```

  To remove it again: `python3 farmer.py options --remove-uiautomator2`

- **Use root** is for **rooted phones only**. It lets the program read
  PocketFM's saved episode lists, so `series` can list your series (choices
  2 and 3) and the farmer knows right away where your unlocked episodes end:

  ```
  python3 farmer.py options --root on
  ```

  The first time, allow **Shell** in the phone's root app (such as Magisk).
  To turn it off: `python3 farmer.py options --root off`

`python3 farmer.py options` on its own shows what's on.

---

## If something goes wrong

1. Run `python3 farmer.py doctor` — it checks everything and tells you what's
   wrong in plain lines (`[ok]`, `[WARN]`, `[FAIL]`)
2. Common fixes:
   - **"adb" not recognized / no devices** → re-do Step 2, and re-open the
     terminal afterwards; accept the USB debugging popup on the phone
   - **farmer keeps recovering, nothing happens** → the screen may be locked
     or asleep: wake/unlock the phone and re-run `connect`
   - **it scrolls for a long time looking for the banner** → stop it with
     Ctrl+C, scroll to the blue banner in the PocketFM app yourself, then run
     `python3 farmer.py run` again
   - **"that does not look like a PocketFM show URL or hash"** → copy the
     link again: open the series on pocketfm.com and copy the address, or use
     **Share → Copy link** in the app, then run `series` again
   - **choices 2 or 3 of `series` find nothing** → they need a rooted phone
     with `options --root on`. Open the series in the PocketFM app once and
     try again — or choose **1** and paste the link

**Rules of thumb:** one phone = one farmer. Keep the phone charged and
connected. Don't share the phone while it's farming.

---

## Note for Windows users

Windows users don't need any of the steps above. Download
**`PocketFMFarmer.exe`** from the [latest release](../../releases/latest) — a
single file with everything built in (the program itself, plus adb). Nothing
gets installed on the computer. Its point-and-click guide is
[WINDOWS.md](WINDOWS.md).

(Only the person who *builds* the exe needs a technical setup — see
BUILDING.md.)