# Windows — PocketFMFarmer.exe guide

This is the no-install version for Windows. **One file: `PocketFMFarmer.exe`**
— everything (Python, the farmer, and adb) is built into it. Nothing else
needs to be installed on the computer.

> Get it from the [latest release](../../releases/latest). To build it
> yourself instead, see [BUILDING.md](BUILDING.md).

---

## What you need

- A **Windows 10 or 11 computer**
- An **Android phone** with the **PocketFM app installed and signed in**
- A **USB cable** that transfers data (the phone's own cable, or a decent
  replacement — some cheap cables only charge)
- About 20 minutes, once

---

## Step 1 — Prepare the phone (one time)

1. **Install PocketFM** from the Play Store and sign in like normal.
2. **Turn on USB debugging:**
   - Phone **Settings → About phone** (Samsung: *About phone → Software
     information*)
   - Find **Build number** and **tap it 7 times** — you'll see "You are now
     a developer"
   - Go back, open **Developer options** (often under *System*, or search
     "developer" in Settings)
   - Turn on **USB debugging**
3. **Screen lock:** if the phone needs a PIN/pattern to wake up, it's best
   to remove it while farming (Settings → Security → Screen lock → None).
   The program keeps the screen awake, but a locked screen pauses farming.
   You can add the lock back later.

## Step 2 — Start the program

1. Put `PocketFMFarmer.exe` in a folder of its own somewhere easy (e.g. on
   your Desktop) and **double-click it**. It keeps its settings and logs in
   that folder.
2. **If Windows shows a blue "Windows protected your PC" box:** click
   **More info → Run anyway**. (The program isn't paid for with a digital
   signature, so Windows warns the first time. It's safe — it only talks to
   your phone.)
3. A window called **PocketFM Farmer** opens. That's all — nothing else to
   install.

## Step 3 — Connect the phone

1. **Plug the phone into the computer** with the USB cable.
2. **Look at the phone:** a popup asks **"Allow USB debugging?"** → tick
   **"Always allow from this computer"** → tap **Allow**.
3. In the program window, under **1 · Phone**, press **Connect**.
   It should save the device and say "PocketFM: installed".
   - Phone not appearing? Press **Refresh**, re-check the cable, and make
     sure you tapped **Allow** on the phone.
   - Prefer no cable? Press **How to connect ...** and open the **Wi-Fi**
     tab. It walks you through it and has the buttons you need. USB is
     simpler and works the same.

**How to connect ...** explains every step in the program itself, shows
whether the computer sees the phone, and has a **Not working?** page.

## Step 4 — Choose the series to farm

Under **2 · Series to farm**:

- **From a link (the usual way, works on every phone):** copy the series'
  link, paste it into **Series link** and press **Use link**. To get the
  link, open the series in the PocketFM app and tap **Share → Copy link**,
  or open it on pocketfm.com in your browser and copy the address.
- **From the phone list (rooted phones only):** tick **Use root** under
  **Options**, open your series once in the PocketFM app, then press **Read
  phone list**, pick your series from the dropdown, press **Use selected**.

For a new series the program opens its page on the phone and asks you to
**confirm the title** — check it's the right series (you can correct it).
The series then stays in the dropdown. To switch back to it later, press
**Stop**, pick it and press **Use selected**: there are no more questions, and
the program remembers how far it was. Then press the big **▶ Start farming** button.

Rest the mouse on **phone**, **series**, **wall**, **chains** or **last
unlock** at the top of the window to see what it means.

## Step 5 — Let it farm

- **Leave the program window open** and the phone plugged in. The phone
  starts tapping through the ad unlocks by itself.
- **Don't use the phone** while farming — the program is driving the screen.
- PocketFM allows a limited number of ads per day. When the limit is reached
  the program automatically switches to just playing your series, and
  resumes farming after midnight. Nothing for you to do.
- The top bar shows the state, the wall (last unlocked episode), and the
  chain count. The **Activity** box shows what's happening.
- **To stop:** press **■ Stop**, or just close the window.

## Options (both off by default)

- **Faster control (uiautomator2)** — taps and reads the screen much faster.
  It needs the uiautomator2 script on the phone. **Install uiautomator2
  script** explains what that is and copies it only if you press Yes; no app
  is installed. Without the script, farming still works, with the slower
  normal control. **Remove uiautomator2 from phone** switches it off and
  deletes the script.
- **Use root** — only for **rooted** phones. Lets the program read PocketFM's
  saved episode list, so **Read phone list** works and it knows exactly where
  your unlocked episodes end. It only reads. The phone may ask you to allow
  root for "Shell" the first time.

If farming is already running, press Stop, then Start, after changing
"Faster control".

## If something goes wrong

1. Press **Check health** — it lists `[ok]`, `[WARN]`, `[FAIL]` lines.
2. Common fixes:
   - **No phone visible** → re-plug the cable, accept the USB debugging
     popup, press Refresh
   - **PocketFM missing** → install and sign in on the phone first
   - **Phone list empty** → open a series in the app once (the list reads
     the app's cache, which needs a rooted phone with **Use root** on) — or use the
     Share → Copy link method
   - **Nothing happens when farming** → the phone screen may be locked or
     asleep; wake it and press Connect again
3. **Open logs folder** shows the detailed logs (`adwatch.log`,
   `keeper.log`) if you need to investigate.

## Where things are stored

Your settings, progress and logs live in the folder `PocketFMFarmer-data`,
which the program makes next to `PocketFMFarmer.exe` (press **Open logs
folder** to see the logs).

- **Moving the program:** close it, then move the exe and that folder together.
- **Updating:** replace the exe and leave the folder where it is.
- If the exe is in a place Windows does not let it write to, such as
  `Program Files`, the files go to `%LOCALAPPDATA%\PocketFMFarmer` instead.

Files from an earlier version are moved out of `%LOCALAPPDATA%` by themselves
the first time you open this one.

## Using another PocketFM account

Sign in to the other account in the PocketFM app, then press **Reset ...** at
the bottom right of the window. It clears the series list and all progress, so
you can add your series again. Your phone connection and options stay.

## Privacy

The program never touches your PocketFM account and stores no credentials —
it only drives the app already signed in on your phone, over the USB/Wi-Fi
connection you set up. Nothing is sent anywhere.