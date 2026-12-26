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
   The program opens a lock screen without a PIN by itself, but with one,
   farming pauses until you unlock the phone.
   You can add the lock back later.

## Step 2 — Start the program

1. Put `PocketFMFarmer.exe` in a folder of its own somewhere easy (e.g. on
   your Desktop) and **double-click it**. It keeps its settings and logs in
   that folder.
2. **If Windows shows a blue "Windows protected your PC" box:** click
   **More info → Run anyway**. (The program isn't paid for with a digital
   signature, so Windows warns the first time. It's safe — it only talks to
   your phone.)
3. A window called **PocketFM Farmer** opens, with its version number in the
   title (for example **PocketFM Farmer 1.12**). That's all — nothing else to
   install.

## Step 3 — Connect the phone

1. **Plug the phone into the computer** with the USB cable.
2. **Look at the phone:** a popup asks **"Allow USB debugging?"** → tick
   **"Always allow from this computer"** → tap **Allow**.
3. In the program window, under **1 · Phone**, press **Connect**.
   It should save the device and say "PocketFM: installed".
   - Phone not appearing? Press **Refresh**, re-check the cable, and make
     sure you tapped **Allow** on the phone.

**Set up USB cable ...** shows these steps in the program itself, tells you
whether the computer sees the phone, and has a **Not working?** page.

### Without a cable (Wi-Fi)

USB is simpler and works the same. For Wi-Fi, the phone has to be set up
first. Put the phone and the computer on the same Wi-Fi, press **Set up
Wi-Fi ...** and pick one of the two ways:

- **With a cable, once (easiest):** plug the phone in, press **Switch the
  plugged-in phone to Wi-Fi**, and unplug the cable when it says **Done**.
- **Without a cable (Android 11 or newer):** turn on **Wireless debugging** on
  the phone, pair it with the code it shows, then connect.

The program remembers the phone. If you restart the computer, just press
**Connect**. If you restart the phone, set up Wi-Fi again.

## Step 4 — Choose the series to farm

Under **2 · Series to farm**:

- **From a link (the usual way, works on every phone):** copy the series'
  link, paste it into **Series link** and press **Use link**. To get the
  link, open the series in the PocketFM app and tap **Share → Copy link**,
  or open it on pocketfm.com in your browser and copy the address.
- **From the phone list (rooted phones only):** tick **Use root** under
  **Options**, open your series once in the PocketFM app, then press **Read
  phone list**, pick the series from **Your series**, and press **Use
  selected**. See [Use root](#use-root) below.

For a new series the program opens its page on the phone and asks you to
**confirm the title** — check it's the right series (you can correct it).
The series then stays in the **Your series** list. To switch back to it
later, press **Stop**, pick it and press **Use selected**: there are no more
questions, and the program remembers how far it was. Then press the big
**▶ Start farming** button.

> **Tip, to start faster:** in the PocketFM app, open your series and scroll
> to the blue **"Unlock … episodes"** banner just below your last unlocked
> episode. Leave it on screen and start farming: the farmer taps it right
> away. Otherwise it scrolls to find the banner, which can take a long time
> when many episodes are unlocked.

Rest the mouse on **phone**, **series**, **wall**, **chains**, **unlocked** or
**last unlock** at the top of the window to see what it means.

## Step 5 — Let it farm

- **Leave the program window open** and the phone plugged in. The phone
  starts tapping through the ad unlocks by itself.
- **Don't use the phone** while farming — the program is driving the screen.
- PocketFM allows a limited number of ads per day. When the limit is reached
  the program waits, and resumes farming shortly after midnight, or sooner if
  ads come back (it checks every 15 minutes). The top bar then shows
  **WAITING**. Nothing for you to do. To unlock the free chapters meanwhile,
  tick **Keep playing** (below); the top bar then shows **PLAYING**.
- **ALL UNLOCKED** in the top bar means you've caught up: every episode that's
  out is unlocked. Leave the program open and it looks for new ones every 30
  minutes, then unlocks them by itself.
- The top bar shows the state, the wall (last unlocked episode, such as
  **E678**, counted through all seasons), the chain count, and how many
  episodes have been unlocked while farming. The **Activity** box shows
  what's happening.
- **To stop:** press **■ Stop**, or close the window. While farming, closing
  asks first whether to stop the farmer.

## Options (all off by default)

Most people don't need **Faster control** or **Use root**. Rest the mouse on an option to see
everything it turns on. The [README](README.md#optional-features) has the
full details.

If farming is already running, press **Stop**, then **Start**, after
changing one of those two. **Keep playing** works right away.

### Keep playing episodes when the ads run out

PocketFM only gives out a limited number of ads a day. With this ticked, the
farmer plays your series once the ads run out, until it can watch ads again.
**The reason is to unlock the free chapters:** listening on while you wait
unlocks them. Your place in the series moves on while it plays.

Without it, the farmer waits without playing. You can tick or untick it at
any time, also while farming.

### Faster control (uiautomator2)

Works on every phone, and doesn't need root. It uses the uiautomator2
script: one file of about 4 MB on the phone, not an app, so no icon appears.
It turns on:

- **Quicker screen reads and taps:** a fraction of a second instead of
  several seconds for each look at the screen
- **More ad close buttons:** it also looks inside an ad's web page
- **The "Last unlocked" shortcut** on phones of every screen size (without
  it, only on 1080-pixel-wide screens)

Without it, farming still works, with the slower normal control. If the
script stops working while farming, the program tries it again every 10
minutes.

- **Turn it on:** press **Install uiautomator2 script ...** or tick
  **Faster control**. A message explains what gets installed; press **Yes**.
  **Faster control** is ticked once it works.
- **The note beside the buttons** says what's on the phone, such as
  **installed** or **not installed — using the slower normal control**. A
  button is gray when there is nothing for it to do.
- **Stop using it:** untick **Faster control**. The script stays on the
  phone, unused.
- **Remove it:** press **Remove uiautomator2 from phone**. This deletes the
  script and switches **Faster control** off.

Install and remove only work while farming is stopped.

### Use root

For **rooted** phones only, for example phones rooted with Magisk. It lets
the program read the episode lists PocketFM saves on the phone. It only
reads, and never changes anything in PocketFM. It turns on:

- **Read phone list:** adds the series you've opened in the PocketFM app to
  **Your series**
- **Choosing a series:** finds right away where your unlocked episodes end
- **While farming:** checks that again every 15 minutes, so the farmer
  looks for the next episode in the right place

Without root, farming still works: you paste the series' link, and the
farmer finds your last unlocked episode on screen.

- **Turn it on:** tick **Use root**. When the phone's root app asks, allow
  **Shell**. A message then says whether root works and lists what it turns
  on.
- **Turn it off:** untick **Use root**. Nothing in PocketFM needs undoing.

## If something goes wrong

1. Press **Check health** — it lists `[ok]`, `[WARN]`, `[FAIL]` lines.
2. Common fixes:
   - **No phone visible** → re-plug the cable, accept the USB debugging
     popup, press Refresh
   - **PocketFM missing** → install and sign in on the phone first
   - **Nothing happens when farming** → the phone screen may be locked or
     asleep; wake it and press Connect again
   - **It scrolls for a long time looking for the banner** → press **Stop**,
     scroll to the blue banner in the PocketFM app yourself, then press
     **Start farming** again
   - **"Bad link / hash"** → copy the link again: in the PocketFM app use
     **Share → Copy link**, or copy the series' address from pocketfm.com
   - **Faster control won't install** → check the phone is connected and
     unlocked, press **Stop** if farming, and try again. Farming still works
     without it.
   - **"No root access"** → the phone must be rooted, and its root app must
     allow **Shell** (`com.android.shell`). Then tick **Use root** again.
   - **NO PHONE at the top, "PHONE DISCONNECTED" in the log** → the phone
     went off or left the Wi-Fi, or the cable came out. Bring it back and
     leave the program open: it reconnects and goes on by itself. If you
     restarted a Wi-Fi phone, set up Wi-Fi again.
   - **LOCKED at the top, "PHONE LOCKED" in the log** → the phone wants its
     PIN, pattern or password. Unlock it, and farming goes on by itself.
   - **Read phone list is greyed out** → it only works on rooted phones, with
     **Use root** ticked under **Options**. Otherwise paste the series' link.
   - **Read phone list finds nothing** → open the series in the PocketFM app
     once, then press **Read phone list** again — or paste the series' link
     instead.
   - **The last unlocked episode looks out of date** (with **Use root** on) →
     open the series' episode list in the PocketFM app and scroll to your last
     unlocked episode once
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