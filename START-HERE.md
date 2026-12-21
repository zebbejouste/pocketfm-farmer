# Start Here — Setup in Plain English

This guide walks you through everything, step by step, no technical knowledge
needed. Follow the steps in order. If a step says "you should see something",
check that it appears before moving on — if not, stop and re-read that step.

**This guide is for Mac and Linux computers. Commands are written as
`python3 farmer.py ...` — type them exactly like that.**

> **On Ubuntu with a desktop,** there is an easier way with a window: see
> [Ubuntu: get started](README.md#ubuntu-get-started). On a Mac, see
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

1. Go to: **https://developer.android.com/tools/releases/platform-tools**
2. Find the **Mac** download link and download the zip file
3. In your Downloads folder, **double-click** the zip — it creates a
   `platform-tools` folder
4. Open a Finder window, click **Go → Home** in the top menu, and drag the
   `platform-tools` folder into your Home folder
5. Open **Terminal** and paste this one line, then press Enter:

   ```
   echo 'export PATH="$HOME/platform-tools:$PATH"' >> ~/.zshrc
   ```

6. **Close Terminal and open it again**
7. Type `adb version` and press Enter — you should see a version number
8. The farmer also needs two small tools that Macs don't come with. Install
   [Homebrew](https://brew.sh), then run `brew install flock coreutils`

> Mac support hasn't been tested. If something doesn't work, please open an
> issue.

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
   (Settings → Security / Lock screen → None). The farmer keeps the screen
   awake, but a locked screen will pause it. You can add the lock back later.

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
4. The program will print a list of checks. When it finishes saying the phone
   is connected (and warns if PocketFM is missing), you're good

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
3. The program will show you the title it found — **check that it's the right
   series** and confirm (you can also type the exact title if it got it wrong)
4. The title matters: the farmer uses it to recognize the series page, so it
   must match what the app shows

---

## Step 7 — Start farming

1. Type `python3 farmer.py run` and press Enter
2. The phone will start working by itself: it opens PocketFM, finds the
   "Unlock episodes with ads" banner, and taps through the ads
3. **Leave everything alone:**
   - Phone stays plugged in and connected to the computer
   - Computer stays on (don't let it go to sleep if it can avoid it)
   - **Don't use the phone for anything else** while farming — the farmer is
     driving the screen
4. To **stop**, press **Ctrl+C** in the terminal window (or just close the
   window)

### Checking on it later

- `python3 farmer.py status` — shows whether it's running and the latest log
  lines
- PocketFM allows a limited number of ads per day. When the limit is reached
  the farmer automatically switches to just playing your series, and resumes
  farming after midnight. This is normal — no action needed

---

## If something goes wrong

1. Run `python3 farmer.py doctor` — it checks everything and tells you what's
   wrong in plain lines (`[ok]`, `[WARN]`, `[FAIL]`)
2. Common fixes:
   - **"adb" not recognized / no devices** → re-do Step 2, and re-open the
     terminal afterwards; accept the USB debugging popup on the phone
   - **farmer keeps recovering, nothing happens** → the screen may be locked
     or asleep: wake/unlock the phone and re-run `connect`
   - **series not found** → open the series in the PocketFM app once, then
     run `series` again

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